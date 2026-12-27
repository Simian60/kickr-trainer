"""Courses: sequences of segments (time- or distance-based), GPX import."""
from __future__ import annotations

import math
import urllib.request
import xml.etree.ElementTree as ET
from dataclasses import asdict, dataclass, field

from .config import Settings


@dataclass
class Segment:
    grade: float = 0.0                 # % (simulation mode)
    duration_s: float = 0.0            # used when course.basis == "time"
    distance_m: float = 0.0            # used when course.basis == "distance"
    label: str = ""
    erg_watts: float | None = None     # set => ERG segment (step test)
    target_cadence: float | None = None
    target_hr: float | None = None
    expected_power: float | None = None
    est_speed: float | None = None     # m/s, for drawing time-based profiles

    @property
    def is_erg(self) -> bool:
        return self.erg_watts is not None


@dataclass
class Course:
    name: str
    kind: str                          # "steptest" | "adaptive" | "gpx"
    basis: str                         # "time" | "distance"
    segments: list[Segment] = field(default_factory=list)
    source: str = ""
    predicted_hr: list[float] = field(default_factory=list)   # 1 Hz, adaptive only

    def seg_len(self, s: Segment) -> float:
        return s.duration_s if self.basis == "time" else s.distance_m

    @property
    def total(self) -> float:
        return sum(self.seg_len(s) for s in self.segments)

    def locate(self, pos: float) -> tuple[int, float]:
        """(segment index, remaining length in that segment) at position pos."""
        acc = 0.0
        for i, s in enumerate(self.segments):
            acc += self.seg_len(s)
            if pos < acc:
                return i, acc - pos
        return len(self.segments) - 1, 0.0

    def profile(self) -> tuple[list[float], list[float], list[float]]:
        """Points for the course chart: x (minutes or km), y (elevation m or
        target watts for ERG courses), and segment boundary x values."""
        erg = self.kind == "steptest"
        xs, ys, bounds = ([], [], [0.0]) if erg else ([0.0], [0.0], [0.0])
        x, y = 0.0, 0.0
        for s in self.segments:
            if self.basis == "time":
                dx = s.duration_s / 60.0
                dist = s.duration_s * (s.est_speed or 6.0)
            else:
                dx = s.distance_m / 1000.0
                dist = s.distance_m
            x += dx
            if erg:
                y = s.erg_watts or 0.0
                xs += [x - dx, x]
                ys += [y, y]
            else:
                y += dist * s.grade / 100.0
                xs.append(x)
                ys.append(y)
            bounds.append(x)
        return xs, ys, bounds

    def x_of(self, pos: float) -> float:
        return pos / 60.0 if self.basis == "time" else pos / 1000.0

    def to_dict(self) -> dict:
        d = asdict(self)
        d.pop("predicted_hr", None)
        return d

    @classmethod
    def from_dict(cls, d: dict) -> "Course":
        segs = [Segment(**s) for s in d.get("segments", [])]
        return cls(d["name"], d["kind"], d["basis"], segs, d.get("source", ""))


# --------------------------------------------------------------------------
# Step test
# --------------------------------------------------------------------------

def step_test(settings: Settings) -> Course:
    s = settings
    segs = []
    if s.step_warmup_s > 0:
        segs.append(Segment(duration_s=s.step_warmup_s, label="Warm-up",
                            erg_watts=s.step_start_watts, target_cadence=s.step_start_rpm))
    n = max(1, round(s.step_ramp_minutes * 60 / s.step_length_s))
    for i in range(1, n + 1):
        f = i / n
        segs.append(Segment(
            duration_s=s.step_length_s, label=f"Step {i}/{n}",
            erg_watts=round(s.step_start_watts + (s.step_end_watts - s.step_start_watts) * f),
            target_cadence=round(s.step_start_rpm + (s.step_end_rpm - s.step_start_rpm) * f)))
    return Course("Step test", "steptest", "time", segs, "built-in")


# --------------------------------------------------------------------------
# GPX
# --------------------------------------------------------------------------

def _haversine(lat1, lon1, lat2, lon2) -> float:
    r = 6371000.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = p2 - p1, math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.asin(math.sqrt(min(1.0, a)))


def parse_gpx(data: bytes, name: str, settings: Settings,
              sample_m: float = 50.0) -> Course:
    root = ET.fromstring(data)
    gpx_name = None
    pts = []
    for el in root.iter():
        tag = el.tag.rsplit("}", 1)[-1]
        if tag == "name" and gpx_name is None and el.text:
            gpx_name = el.text.strip()
        if tag in ("trkpt", "rtept"):
            ele = None
            for c in el:
                if c.tag.rsplit("}", 1)[-1] == "ele" and c.text:
                    ele = float(c.text)
            if ele is not None:
                pts.append((float(el.get("lat")), float(el.get("lon")), ele))
    if len(pts) < 2:
        raise ValueError("GPX file has no track/route points with elevation (<ele>) data")

    # cumulative distance, dropping duplicate points
    dist, elev = [0.0], [pts[0][2]]
    for (la1, lo1, _), (la2, lo2, e2) in zip(pts, pts[1:]):
        d = _haversine(la1, lo1, la2, lo2)
        if d < 0.5:
            continue
        dist.append(dist[-1] + d)
        elev.append(e2)
    total = dist[-1]
    if total < 200:
        raise ValueError("GPX course is too short")

    # resample elevation on a regular grid, then smooth (GPS elevation is noisy)
    n = max(2, int(total // sample_m) + 1)
    grid = [min(total, i * sample_m) for i in range(n)]
    if grid[-1] < total:
        grid.append(total)
    res, j = [], 0
    for x in grid:
        while j < len(dist) - 2 and dist[j + 1] < x:
            j += 1
        x0, x1 = dist[j], dist[j + 1]
        f = 0.0 if x1 == x0 else (x - x0) / (x1 - x0)
        res.append(elev[j] + f * (elev[j + 1] - elev[j]))
    w = 3
    smooth = [sum(res[max(0, i - w):i + w + 1]) / len(res[max(0, i - w):i + w + 1])
              for i in range(len(res))]

    raw = []
    for i in range(1, len(grid)):
        d = grid[i] - grid[i - 1]
        g = (smooth[i] - smooth[i - 1]) / d * 100 * settings.gpx_grade_scale
        g = max(settings.min_grade, min(settings.max_grade, g))
        raw.append(Segment(grade=g, distance_m=d))

    # merge neighbours with similar grade so slope changes are meaningful
    merged: list[Segment] = []
    for s in raw:
        if merged:
            m = merged[-1]
            if abs(m.grade - s.grade) < 0.75 and m.distance_m < 1500:
                tot = m.distance_m + s.distance_m
                m.grade = (m.grade * m.distance_m + s.grade * s.distance_m) / tot
                m.distance_m = tot
                continue
        merged.append(Segment(grade=s.grade, distance_m=s.distance_m))
    for s in merged:
        s.grade = round(s.grade, 1)
        s.label = grade_label(s.grade)
    return Course(gpx_name or name, "gpx", "distance", merged, name)


def fetch_url(url: str, max_bytes: int = 20 * 1024 * 1024) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": "kickr-trainer/0.1"})
    with urllib.request.urlopen(req, timeout=30) as r:
        data = r.read(max_bytes + 1)
    if len(data) > max_bytes:
        raise ValueError("file too large")
    return data


def grade_label(g: float) -> str:
    if g <= -4:
        return "Descent"
    if g <= -1:
        return "Gentle descent"
    if g < 1.5:
        return "Flat"
    if g < 4:
        return "Gentle climb"
    if g < 8:
        return "Climb"
    return "Steep climb"
