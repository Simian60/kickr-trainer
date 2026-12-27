"""The session engine: runs a course against a DeviceHub, keeps heart rate
under control, watches cadence and records everything at 1 Hz."""
from __future__ import annotations

import collections
import time

import numpy as np

from .config import Settings
from .course import Course
from .devices import DeviceHub
from .physics import VirtualBike, kcal_from_work, steady_speed


class HrGovernor:
    """Real-time safety net on top of the plan.

    * Predicts HR ~15 s ahead from the recent trend.
    * Above the zone: progressively eases the slope.
    * Near the never-exceed limit: switches to an easy ERG spin until HR is
      back inside the zone.
    * Well below the zone in the main part of a ride: adds a little slope.
    """

    def __init__(self, s: Settings):
        self.s = s
        self.adj = 0.0
        self.override = False
        self._hist: collections.deque = collections.deque(maxlen=40)

    def predicted(self, hr: float, t: float) -> float:
        self._hist.append((t, hr))
        pts = [(a, b) for a, b in self._hist if t - a <= 20]
        if len(pts) >= 5:
            x = np.array([a for a, _ in pts]); y = np.array([b for _, b in pts])
            slope = float(np.polyfit(x - x[0], y, 1)[0]) if np.ptp(x) > 0 else 0.0
        else:
            slope = 0.0
        return hr + max(-1.0, min(1.0, slope)) * 15.0

    def update(self, hr: float | None, t: float, dt: float, allow_boost: bool) -> None:
        s = self.s
        if hr is None:
            return
        pred = self.predicted(hr, t)
        if hr >= s.hr_max - 3 or pred >= s.hr_max:
            self.override = True
        if self.override:
            if hr <= s.hr_high - 2:
                self.override = False
                self.adj = min(self.adj, -2.0)
            return
        if pred > s.hr_high:
            self.adj -= 0.04 * (pred - s.hr_high) * dt
        elif self.adj < 0 and hr < s.hr_high - 4:
            self.adj = min(0.0, self.adj + 0.02 * dt)
        elif allow_boost and hr < s.hr_low and pred < s.hr_low:
            self.adj += 0.005 * (s.hr_low - hr) * dt
        elif self.adj > 0 and hr > s.hr_low + 3:
            self.adj = max(0.0, self.adj - 0.02 * dt)
        if not allow_boost:
            self.adj = min(self.adj, 0.0)
        self.adj = max(-15.0, min(2.0, self.adj))


class CadenceMonitor:
    def __init__(self, s: Settings):
        self.s = s
        self.state = "none"
        self.excursion_s = 0.0
        self.alerts = 0
        self.message = ""

    def update(self, cad: float | None, dt: float) -> None:
        s = self.s
        prev = self.state
        if cad is None:
            self.state, self.message = "none", ""
            return
        if cad < 5:
            self.state, self.message, self.excursion_s = "coast", "", 0.0
            return
        if s.cadence_low <= cad <= s.cadence_high:
            self.state, self.message, self.excursion_s = "ok", "", 0.0
            return
        self.excursion_s += dt
        brief = s.cadence_excursion_low <= cad <= s.cadence_excursion_high
        if brief and self.excursion_s <= s.cadence_excursion_max_s:
            self.state = "excursion"
        else:
            self.state = "alert"
        low = cad < s.cadence_low
        self.message = ("Cadence low: shift to an easier gear" if low
                        else "Cadence high: shift to a harder gear")
        if self.state == "alert" and prev != "alert":
            self.alerts += 1


class SessionEngine:
    IDLE, RUNNING, PAUSED, FINISHED = "idle", "running", "paused", "finished"

    def __init__(self, hub: DeviceHub, settings: Settings, course: Course,
                 recovery_watts: float = 80.0, profile=None):
        self.hub, self.s, self.course = hub, settings, course
        self.profile = profile      # RiderProfile, for target power on GPX courses
        self.state = self.IDLE
        self.auto_paused = False
        self.elapsed = 0.0          # moving time
        self.pos = 0.0              # seconds or metres along the course
        self.bike = VirtualBike(settings.total_mass_kg, settings.crr, settings.cda,
                                settings.air_density)
        self.work_j = 0.0
        self.gov = HrGovernor(settings)
        self.cad = CadenceMonitor(settings)
        self.manual = 0.0           # +/- keys
        self.samples: list[dict] = []
        self.finish_reason = ""
        self.recovery_watts = recovery_watts
        self._next_sample = 0.0
        self._stopped_s = 0.0
        self.grade_cmd = 0.0
        self.erg_cmd: float | None = None
        self.started_at: float | None = None
        self.max_hr = 0
        self.target_w: float | None = None
        self._target_s = 0.0        # time with a target (after settling)
        self._on_target_s = 0.0     # ... of which within +/-10 % of it
        self._seg_idx = -1
        self._seg_t = 0.0
        self.ctrl = hub.control_mode()   # "sim" | "erg" | "manual"
        self.p_smooth: float | None = None

    # -- controls ---------------------------------------------------------
    def start(self):
        if self.state == self.IDLE:
            self.state = self.RUNNING
            self.started_at = time.time()
        elif self.state == self.PAUSED:
            self.state = self.RUNNING

    def pause(self):
        if self.state == self.RUNNING:
            self.state = self.PAUSED

    def toggle(self):
        self.pause() if self.state == self.RUNNING else self.start()

    def stop(self, reason: str = "stopped by rider"):
        if self.state in (self.RUNNING, self.PAUSED):
            self._finish(reason)

    def nudge(self, delta: float):
        self.manual = max(-10.0, min(10.0, self.manual + delta))

    @property
    def is_test(self) -> bool:
        return self.course.kind == "steptest"

    # -- main loop --------------------------------------------------------
    def tick(self, dt: float) -> None:
        if self.state != self.RUNNING or dt <= 0:
            return
        snap = self.hub.snapshot()
        hr, power, cad = snap.get("hr"), snap.get("power"), snap.get("cadence")
        p = float(power or 0.0)

        if self.s.auto_pause and not self.is_test:
            if p < 5 and (cad or 0) < 5:
                self._stopped_s += dt
            else:
                self._stopped_s = 0.0
            self.auto_paused = self._stopped_s > 3.0 and self.elapsed > 5
            if self.auto_paused:
                return

        self.elapsed += dt
        idx, _ = self.course.locate(self.pos)
        seg = self.course.segments[idx]
        phase = self._phase(seg)
        self.ctrl = self.hub.control_mode()
        if idx != self._seg_idx:
            self._seg_idx, self._seg_t = idx, 0.0
        self._seg_t += dt
        self.p_smooth = p if self.p_smooth is None else self.p_smooth + (p - self.p_smooth) * min(1.0, dt / 4.0)

        if hr is not None:
            self.max_hr = max(self.max_hr, hr)
        if self.is_test:
            self.erg_cmd = seg.erg_watts
            self.hub.set_erg(seg.erg_watts)
            self.hub.hint_cadence(seg.target_cadence)
            if hr is not None and hr >= self.s.hr_max:
                self._record(snap, idx, phase, force=True)
                self._finish(f"heart rate reached {self.s.hr_max} bpm")
                return
            grade_for_bike = 0.0
        else:
            boost = (phase == "main" and self.course.kind == "adaptive" and seg.grade >= 0)
            self.gov.update(hr, self.elapsed, dt, allow_boost=boost)
            if self.gov.override:
                self.erg_cmd = self.recovery_watts
                self.hub.set_erg(self.recovery_watts)
                self.grade_cmd = min(seg.grade, 0.0)
            else:
                g = seg.grade + self.gov.adj + self.manual
                self.grade_cmd = max(self.s.min_grade, min(self.s.max_grade, g))
                if self.ctrl == "sim":
                    self.erg_cmd = None
                    self.hub.set_grade(self.grade_cmd)
                else:
                    # trainer can't simulate slopes (or the rider sets the resistance):
                    # ask for the power the slope would call for instead
                    self.erg_cmd = self.power_for_slope(seg)
                    self.hub.set_erg(self.erg_cmd)
            grade_for_bike = seg.grade

        self.target_w = self.target_power(seg)
        if self.target_w and self._seg_t > 20 and not self.gov.override:
            self._target_s += dt
            if abs(p - self.target_w) <= 0.10 * self.target_w:
                self._on_target_s += dt

        self.bike.step(p, grade_for_bike, dt)
        self.work_j += p * dt
        self.cad.update(cad, dt)
        self.pos += dt if self.course.basis == "time" else self.bike.v * dt
        self._record(snap, idx, phase)

        if self.pos >= self.course.total:
            self._finish("completed")

    def target_power(self, seg) -> float | None:
        """What you should be pushing right now to stay on plan."""
        if self.is_test:
            return seg.erg_watts
        if self.gov.override:
            return self.recovery_watts
        prof = self.profile
        wpg = (prof.watts_per_grade if prof and prof.watts_per_grade
               else self.s.total_mass_kg * 9.81 * 2.5 / 100)
        if seg.expected_power is not None:
            base = seg.expected_power
        elif prof and prof.hr_model and prof.flat_power:
            # GPX: your usual effort for this slope, kept inside the HR-zone power range
            m, t = prof.model, self.elapsed / 60
            base = prof.flat_power + wpg * seg.grade
            base = max(m.power_for(self.s.hr_low, t), min(m.power_for(self.s.hr_high, t), base))
            adjusted = base + (self.gov.adj + self.manual) * wpg
            return max(m.power_for(self.s.hr_low - 10, t), adjusted, 0.0)
        else:
            return None
        return max(0.0, base + (self.gov.adj + self.manual) * wpg)

    def power_for_slope(self, seg) -> float:
        """ERG / manual stand-in for a slope: the session's target power, or if
        there is no profile yet, a rough guess from the default watts per %."""
        tw = self.target_power(seg)
        if tw is not None:
            return tw
        wpg = self.s.total_mass_kg * 9.81 * 2.5 / 100
        return max(self.recovery_watts * 0.8, self.recovery_watts + wpg * self.grade_cmd)

    @property
    def resistance_cue(self) -> tuple[str, float] | None:
        """Manual bikes: ("up" | "down", watts off target), once settled into a segment."""
        tw = self.target_w
        if (self.ctrl != "manual" or tw is None or self.p_smooth is None
                or self.state != self.RUNNING or self._seg_t < 8):
            return None
        diff = self.p_smooth - tw
        if abs(diff) <= max(8.0, 0.08 * tw):
            return None
        return ("down" if diff > 0 else "up", diff)

    @property
    def on_target_pct(self) -> float | None:
        return 100 * self._on_target_s / self._target_s if self._target_s > 30 else None

    def _phase(self, seg) -> str:
        if self.is_test:
            return "test"
        if seg.label == "Warm-up":
            return "warmup"
        if seg.label == "Cool-down":
            return "cooldown"
        return "main"

    def _record(self, snap, idx, phase, force=False):
        if self.elapsed < self._next_sample and not force:
            return
        self._next_sample = int(self.elapsed) + 1
        self.samples.append(dict(
            t=round(self.elapsed, 1), hr=snap.get("hr"), power=snap.get("power"),
            cadence=snap.get("cadence"), seg=idx, phase=phase,
            grade_plan=self.course.segments[idx].grade,
            grade_cmd=None if self.is_test else round(self.grade_cmd, 2),
            target_w=None if self.target_w is None else round(self.target_w),
            erg=self.erg_cmd, gov_adj=round(self.gov.adj, 2),
            override=int(self.gov.override), manual=self.manual, ctrl=self.ctrl,
            speed=round(self.bike.v, 2), distance=round(self.bike.distance, 1)))

    def _finish(self, reason: str):
        self.state = self.FINISHED
        self.finish_reason = reason
        # leave the trainer easy to pedal
        if self.is_test or self.ctrl != "sim":
            self.hub.set_erg(min(self.recovery_watts, self.s.step_start_watts))
        else:
            self.hub.set_grade(0.0)

    # -- for the UI -------------------------------------------------------
    @property
    def kcal(self) -> float:
        return kcal_from_work(self.work_j, self.s.metabolic_efficiency)

    def view(self) -> dict:
        c = self.course
        idx, seg_rem = c.locate(self.pos)
        seg = c.segments[idx]
        nxt = c.segments[idx + 1] if idx + 1 < len(c.segments) else None
        v = max(self.bike.v, 0.5)
        tw = self.target_w if self.state != self.IDLE else self.target_power(seg)
        if c.basis == "time":
            seg_rem_s = seg_rem
            remaining_s = max(0.0, c.total - self.pos)
        else:
            seg_rem_s = seg_rem / v
            avg = self.bike.distance / self.elapsed if self.elapsed > 30 else v
            remaining_s = max(0.0, c.total - self.pos) / max(avg, 0.5)
        return dict(
            seg=seg, seg_index=idx, next=nxt, seg_remaining_s=seg_rem_s,
            seg_remaining_m=seg_rem if c.basis == "distance" else None,
            remaining_s=remaining_s, elapsed_s=self.elapsed, kcal=self.kcal,
            target_w=tw, target_kmh=None if tw is None else 3.6 * steady_speed(
                tw, self.s.total_mass_kg, 0.0 if self.is_test else seg.grade,
                self.s.crr, self.s.cda, self.s.air_density),
            on_target_pct=self.on_target_pct,
            kj=self.work_j / 1000, speed_kmh=self.bike.v * 3.6,
            distance_km=self.bike.distance / 1000, x=c.x_of(self.pos),
            grade=self.grade_cmd if not self.is_test else None,
            erg=self.erg_cmd, gov_adj=self.gov.adj, override=self.gov.override,
            manual=self.manual, cadence_state=self.cad.state,
            cadence_msg=self.cad.message, state=self.state,
            auto_paused=self.auto_paused, climbed=self.bike.climbed,
            ctrl=self.ctrl, cue=self.resistance_cue)

    def summary(self) -> dict:
        hrs = [x["hr"] for x in self.samples if x["hr"] is not None]
        pw = [x["power"] for x in self.samples if x["power"] is not None]
        return dict(
            name=self.course.name, kind=self.course.kind, reason=self.finish_reason,
            started=time.strftime("%Y-%m-%d %H:%M", time.localtime(self.started_at or time.time())),
            duration_s=round(self.elapsed), distance_km=round(self.bike.distance / 1000, 2),
            avg_hr=round(sum(hrs) / len(hrs), 1) if hrs else None,
            max_hr=max(hrs) if hrs else None,
            avg_power=round(sum(pw) / len(pw), 1) if pw else None,
            max_power=max(pw) if pw else None,
            kj=round(self.work_j / 1000, 1), kcal=round(self.kcal), control=self.ctrl,
            cadence_alerts=self.cad.alerts,
            on_target_pct=None if self.on_target_pct is None else round(self.on_target_pct, 1),
            hr_overrides=sum(1 for a, b in zip(self.samples, self.samples[1:])
                             if b["override"] and not a["override"]))
