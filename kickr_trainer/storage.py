"""Session files: one CSV of 1 Hz samples + one JSON summary per session."""
from __future__ import annotations

import csv
import json
import time
from pathlib import Path

from .config import data_dir

FIELDS = ["t", "hr", "power", "cadence", "speed", "distance", "seg", "phase",
          "grade_plan", "grade_cmd", "target_w", "erg", "gov_adj", "override", "manual", "ctrl"]


def sessions_dir() -> Path:
    d = data_dir() / "sessions"
    d.mkdir(parents=True, exist_ok=True)
    return d


def save_session(summary: dict, samples: list[dict], course_dict: dict,
                 analysis: dict) -> Path:
    stem = time.strftime("%Y%m%d-%H%M%S") + "-" + summary.get("kind", "ride")
    d = sessions_dir()
    with open(d / f"{stem}.csv", "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=FIELDS, extrasaction="ignore")
        w.writeheader()
        w.writerows(samples)
    (d / f"{stem}.json").write_text(json.dumps(
        dict(summary=summary, analysis=analysis, course=course_dict), indent=2, default=str))
    return d / f"{stem}.json"


def list_sessions() -> list[dict]:
    out = []
    for p in sorted(sessions_dir().glob("*.json"), reverse=True):
        try:
            d = json.loads(p.read_text())
            d["path"] = str(p)
            out.append(d)
        except (OSError, ValueError):
            pass
    return out
