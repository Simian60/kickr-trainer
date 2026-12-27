"""The learning part: a heart-rate response model, the rider profile that is
updated after every session, and the planner for the next adaptive session.

Heart-rate model (fitted to each session's 1 Hz data):

    HR_steady(P, t) = a + b * P + c * t_minutes          (c = cardiac drift)
    dHR/dt          = (HR_steady - HR) / tau             (first-order lag)

Power the rider produces in simulation mode depends on the slope (they work
harder on hills); this is learned as  P = flat_power + watts_per_grade * grade.

Planning a session = pick target heart rates for flats / hills / descents
inside the zone, invert the HR model to get target power, invert the
grade->power relationship to get slopes, then simulate the predicted heart
rate and nudge slopes until the prediction stays inside the zone.
"""
from __future__ import annotations

import datetime as dt
import json
import random
from dataclasses import asdict, dataclass, field

import numpy as np

from .config import Settings, data_dir
from .course import Course, Segment
from .physics import steady_speed


@dataclass
class HrModel:
    a: float = 60.0
    b: float = 0.50
    c: float = 0.10
    tau: float = 45.0
    rmse: float = 0.0

    def steady(self, power: float, t_min: float) -> float:
        return self.a + self.b * power + self.c * t_min

    def power_for(self, hr: float, t_min: float) -> float:
        return (hr - self.a - self.c * t_min) / self.b

    def simulate(self, power: np.ndarray, dt_s: float = 1.0, hr0: float | None = None,
                 t0_min: float = 0.0) -> np.ndarray:
        out = np.empty(len(power))
        hr = self.steady(power[0], t0_min) if hr0 is None else hr0
        k = min(1.0, dt_s / self.tau)
        for i, p in enumerate(power):
            hr += (self.steady(p, t0_min + i * dt_s / 60.0) - hr) * k
            out[i] = hr
        return out


def _lag(x: np.ndarray, tau: float, dt_s: float = 1.0) -> np.ndarray:
    k = min(1.0, dt_s / tau)
    y = np.empty_like(x)
    acc = x[0]
    for i, v in enumerate(x):
        acc += (v - acc) * k
        y[i] = acc
    return y


DEFAULT_DRIFT = 0.12   # bpm per minute; typical cardiac drift


def fit_hr_model(t: np.ndarray, power: np.ndarray, hr: np.ndarray,
                 skip_s: float = 60.0, fixed_c: float | None = None) -> HrModel | None:
    """Least-squares fit of a, b, c for each tau on a grid; best tau wins.

    In a monotonic ramp, power and time are collinear, so drift (c) cannot be
    separated from the power coefficient (b): pass fixed_c for those."""
    ok = ~(np.isnan(power) | np.isnan(hr))
    if ok.sum() < 300:
        return None
    t, power, hr = t[ok], power[ok], hr[ok]
    use = t >= t[0] + skip_s
    if np.ptp(power[use]) < 30:          # not enough variation to separate a and b
        return None
    best = None
    for tau in range(10, 181, 5):
        pf = _lag(power, float(tau))
        tm = (t[use] - t[0]) / 60.0
        if fixed_c is None:
            X = np.column_stack([np.ones(use.sum()), pf[use], tm])
            coef, *_ = np.linalg.lstsq(X, hr[use], rcond=None)
            resid = X @ coef - hr[use]
        else:
            y = hr[use] - fixed_c * tm
            X = np.column_stack([np.ones(use.sum()), pf[use]])
            ab, *_ = np.linalg.lstsq(X, y, rcond=None)
            coef = np.array([ab[0], ab[1], fixed_c])
            resid = X @ ab - y
        rmse = float(np.sqrt(np.mean(resid ** 2)))
        if best is None or rmse < best[0]:
            best = (rmse, tau, coef)
    rmse, tau, (a, b, c) = best
    if not (0.05 < b < 2.0):
        return None
    c = float(np.clip(c, 0.0, 0.6))      # drift is never negative; cap outliers
    return HrModel(float(a), float(b), c, float(tau), rmse)


# --------------------------------------------------------------------------
# Rider profile
# --------------------------------------------------------------------------

@dataclass
class RiderProfile:
    hr_model: dict | None = None
    flat_power: float | None = None          # W the rider tends to ride on the flat
    watts_per_grade: float | None = None     # extra W per % of slope
    max_grade_ok: float = 6.0                # steepest slope ridden at comfortable cadence
    step_test_done: bool = False
    sessions: int = 0
    history: list[dict] = field(default_factory=list)

    @property
    def model(self) -> HrModel:
        return HrModel(**self.hr_model) if self.hr_model else HrModel()

    @classmethod
    def path(cls):
        return data_dir() / "profile.json"

    @classmethod
    def load(cls) -> "RiderProfile":
        try:
            return cls(**json.loads(cls.path().read_text()))
        except (OSError, ValueError, TypeError):
            return cls()

    def save(self) -> None:
        tmp = self.path().with_suffix(".tmp")
        tmp.write_text(json.dumps(asdict(self), indent=2))
        tmp.replace(self.path())

    def power_at(self, hr: float, t_min: float = 20.0) -> float:
        return self.model.power_for(hr, t_min)


def _arrays(samples: list[dict], key: str) -> np.ndarray:
    return np.array([np.nan if s.get(key) is None else float(s[key]) for s in samples])


def _blend(old: float | None, new: float, w_new: float = 0.5) -> float:
    return new if old is None else (1 - w_new) * old + w_new * new


def analyse_step_test(profile: RiderProfile, samples: list[dict], settings: Settings,
                      reason: str) -> dict:
    t, p, hr = _arrays(samples, "t"), _arrays(samples, "power"), _arrays(samples, "hr")
    summary = dict(reason=reason, max_hr=float(np.nanmax(hr)) if len(hr) else None,
                   max_power=float(np.nanmax(p)) if len(p) else None)
    m = fit_hr_model(t, p, hr, fixed_c=DEFAULT_DRIFT)
    if m is None:
        summary["note"] = "Not enough data to fit a heart-rate model (need ~5+ minutes with varying power)."
        return summary
    profile.hr_model = asdict(m)
    profile.step_test_done = True
    flat_hr = settings.hr_low + 0.3 * (settings.hr_high - settings.hr_low)
    profile.flat_power = max(40.0, m.power_for(flat_hr, 20))
    if profile.watts_per_grade is None:
        # Starting guess: extra power for the slope at a modest climbing speed
        profile.watts_per_grade = settings.total_mass_kg * 9.81 * 2.5 / 100.0
    summary.update(_power_levels(m, settings))
    summary["model"] = asdict(m)
    profile.history.append(dict(date=dt.datetime.now().isoformat(timespec="minutes"),
                                type="steptest", **_power_levels(m, settings)))
    return summary


def _power_levels(m: HrModel, s: Settings) -> dict:
    return {f"p{hr}": round(m.power_for(hr, 20), 1) for hr in (s.hr_low, s.hr_high, s.hr_max)}


def analyse_ride(profile: RiderProfile, samples: list[dict], course: Course,
                 settings: Settings) -> dict:
    s = settings
    t, p, hr = _arrays(samples, "t"), _arrays(samples, "power"), _arrays(samples, "hr")
    cad, grade = _arrays(samples, "cadence"), _arrays(samples, "grade_cmd")
    adj = _arrays(samples, "gov_adj")
    seg = np.array([x.get("seg", -1) for x in samples])
    phase = np.array([x.get("phase", "") for x in samples])
    # in ERG or manual mode power was dictated, so it says nothing about how the
    # rider responds to slope or gearing: those samples only train the HR model
    sim = np.array([x.get("ctrl", "sim") == "sim" for x in samples])
    valid = ~np.isnan(hr) & (phase == "main")
    summary: dict = {}
    if valid.sum():
        h = hr[valid]
        summary.update(
            avg_hr=round(float(np.mean(h)), 1), max_hr=float(np.max(h)),
            in_zone_pct=round(100 * float(np.mean((h >= s.hr_low) & (h <= s.hr_high))), 1),
            above_zone_pct=round(100 * float(np.mean(h > s.hr_high)), 1),
            below_zone_pct=round(100 * float(np.mean(h < s.hr_low)), 1))

    # 1) heart-rate model
    m = fit_hr_model(t, p, hr)
    if m is not None:
        old = profile.model if profile.hr_model else None
        if old is not None:
            m = HrModel(_blend(old.a, m.a), _blend(old.b, m.b), _blend(old.c, m.c),
                        _blend(old.tau, m.tau), m.rmse)
        profile.hr_model = asdict(m)
        summary["model"] = asdict(m)

    # 2) how the rider's power responds to slope (only segments the governor left alone)
    seg = np.where(sim, seg, -1)
    gx, py = [], []
    for i in sorted(set(seg.tolist())):
        if i < 0:
            continue
        idx = np.where(seg == i)[0]
        if len(idx) < 40:
            continue
        idx = idx[int(len(idx) * 0.3):]          # ignore the transition at the start
        if np.nanmax(np.abs(adj[idx])) > 0.3:
            continue
        gx.append(float(np.nanmean(grade[idx])))
        py.append(float(np.nanmean(p[idx])))
    if len(gx) >= 3 and np.ptp(gx) >= 2.0:
        slope, icpt = np.polyfit(gx, py, 1)
        slope = float(np.clip(slope, 4.0, 80.0))
        profile.watts_per_grade = _blend(profile.watts_per_grade, slope)
        profile.flat_power = _blend(profile.flat_power, float(icpt))
        summary["watts_per_grade"] = round(profile.watts_per_grade, 1)
        summary["flat_power"] = round(profile.flat_power, 1)

    # 3) cadence on climbs -> how steep we can go before you run out of gears
    hills = []
    for i, sg in enumerate(course.segments):
        idx = np.where(seg == i)[0]
        if sg.grade >= 3 and len(idx) >= 30:
            c = cad[idx]
            c = c[~np.isnan(c)]
            if len(c):
                hills.append((sg.grade, float(np.mean(c < s.cadence_low))))
    if hills:
        bad = [g for g, frac in hills if frac > 0.3]
        if bad:
            profile.max_grade_ok = max(3.0, min(bad) - 1.0)
        elif max(g for g, _ in hills) >= profile.max_grade_ok - 1.0:
            profile.max_grade_ok = min(s.max_grade, profile.max_grade_ok + 1.0)
        summary["max_grade_ok"] = profile.max_grade_ok

    profile.sessions += 1
    entry = dict(date=dt.datetime.now().isoformat(timespec="minutes"), type=course.kind,
                 in_zone_pct=summary.get("in_zone_pct"))
    if profile.hr_model:
        entry.update(_power_levels(profile.model, s))
    profile.history.append(entry)
    return summary


# --------------------------------------------------------------------------
# Planner
# --------------------------------------------------------------------------

KINDS = {
    #             zone fraction, duration range (s)
    "Flat":       (0.30, (120, 300)),
    "Gentle climb": (0.55, (120, 240)),
    "Climb":      (0.85, (60, 240)),
    "Descent":    (-0.10, (45, 120)),
}
NEXT = {
    "Flat": ["Gentle climb", "Climb", "Climb", "Descent"],
    "Gentle climb": ["Flat", "Climb", "Descent"],
    "Climb": ["Descent", "Flat", "Descent"],
    "Descent": ["Flat", "Gentle climb", "Climb"],
}


def plan_session(profile: RiderProfile, s: Settings, seed: int | None = None) -> Course:
    rng = random.Random(seed)
    m = profile.model
    flat_p = profile.flat_power or m.power_for(s.hr_low + 6, 20)
    wpg = profile.watts_per_grade or s.total_mass_kg * 9.81 * 2.5 / 100
    max_g = min(s.max_grade, profile.max_grade_ok)
    band = s.hr_high - s.hr_low
    total = s.session_minutes * 60
    warm, cool = s.warmup_minutes * 60, s.cooldown_minutes * 60
    main = max(0, total - warm - cool)

    # Longer, steeper hills as sessions accumulate
    hill_max = min(300, 120 + 20 * profile.sessions)

    segs: list[Segment] = []
    # warm-up: three easy steps
    for i, frac in enumerate((0.55, 0.7, 0.85)):
        if warm:
            segs.append(Segment(duration_s=warm / 3, label="Warm-up",
                                target_hr=s.hr_low - 25 + 8 * i))
    t, kind = 0.0, "Flat"
    while t < main - 1:
        lo, hi = KINDS[kind][1]
        if kind == "Climb":
            hi = hill_max
        d = rng.randrange(lo, hi + 1, 15)
        if main - (t + d) < 45:                      # avoid a tiny final segment
            d = main - t
        segs.append(Segment(duration_s=d, label=kind,
                            target_hr=s.hr_low + KINDS[kind][0] * band))
        t += d
        kind = rng.choice(NEXT[kind])
    if cool:
        segs.append(Segment(duration_s=cool, label="Cool-down", target_hr=s.hr_low - 20))

    # target HR -> power -> grade
    t0 = 0.0
    for sg in segs:
        tm = (t0 + sg.duration_s / 2) / 60
        p_target = m.power_for(sg.target_hr, tm)
        g = (p_target - flat_p) / wpg
        if sg.label == "Descent":
            g = min(g, -2.0)
        elif sg.label in ("Climb", "Gentle climb"):
            g = max(g, 1.0 if sg.label == "Gentle climb" else 2.0)
        elif sg.label in ("Warm-up", "Cool-down"):
            g = max(-2.0, min(2.0, g))
        sg.grade = _round_grade(g, s.min_grade, max_g)
        t0 += sg.duration_s

    # simulate predicted HR and adjust slopes so peaks stay in the zone
    for _ in range(40):
        pred, idx = _predict(segs, m, flat_p, wpg)
        changed = False
        for i, sg in enumerate(segs):
            seg_hr = pred[idx == i]
            if not len(seg_hr):
                continue
            peak = float(seg_hr.max())
            if peak > s.hr_high - 1 and sg.grade > s.min_grade:
                sg.grade = _round_grade(sg.grade - 0.5, s.min_grade, max_g)
                changed = True
            elif (sg.label == "Climb" and peak < sg.target_hr - 2
                  and sg.grade < max_g):
                sg.grade = _round_grade(sg.grade + 0.5, s.min_grade, max_g)
                changed = True
        if not changed:
            break
    pred, _ = _predict(segs, m, flat_p, wpg)

    for sg in segs:
        sg.expected_power = round(max(0.0, flat_p + wpg * sg.grade))
        sg.est_speed = steady_speed(sg.expected_power, s.total_mass_kg, sg.grade,
                                    s.crr, s.cda, s.air_density)
    n = profile.sessions + 1
    c = Course(f"Adaptive session {n}", "adaptive", "time", segs, "planner")
    c.predicted_hr = [round(float(x), 1) for x in pred]
    return c


def _round_grade(g: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, round(g * 2) / 2))


def _predict(segs: list[Segment], m: HrModel, flat_p: float, wpg: float):
    power, idx = [], []
    for i, sg in enumerate(segs):
        n = int(round(sg.duration_s))
        power += [max(0.0, flat_p + wpg * sg.grade)] * n
        idx += [i] * n
    power = np.array(power)
    return m.simulate(power, hr0=m.steady(power[0] * 0.5, 0)), np.array(idx)
