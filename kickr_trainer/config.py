"""User settings, persisted as JSON in settings.json.

Linux: ~/.config/kickr-trainer (settings) and ~/.local/share/kickr-trainer (data).
Windows: %APPDATA%\\kickr-trainer for both. XDG_CONFIG_HOME / XDG_DATA_HOME
override the location on any platform.
"""
from __future__ import annotations

import json
import os
import sys
from dataclasses import asdict, dataclass, field, fields
from pathlib import Path

APP_NAME = "kickr-trainer"


def _base(env: str, linux_default: Path) -> Path:
    if os.environ.get(env):
        return Path(os.environ[env])
    if sys.platform == "win32":
        return Path(os.environ.get("APPDATA") or Path.home() / "AppData" / "Roaming")
    return linux_default


def config_dir() -> Path:
    d = _base("XDG_CONFIG_HOME", Path.home() / ".config") / APP_NAME
    d.mkdir(parents=True, exist_ok=True)
    return d


def data_dir() -> Path:
    d = _base("XDG_DATA_HOME", Path.home() / ".local" / "share") / APP_NAME
    d.mkdir(parents=True, exist_ok=True)
    return d


def _f(default, label, group, lo=None, hi=None, step=None, unit="", choices=None, hidden=False):
    return field(default=default, metadata=dict(
        label=label, group=group, lo=lo, hi=hi, step=step, unit=unit,
        choices=choices, hidden=hidden))


@dataclass
class Settings:
    # Rider & bike
    rider_mass_kg: float = _f(80.0, "Rider weight", "Rider & bike", 30, 200, 0.5, "kg")
    bike_mass_kg: float = _f(9.0, "Bike weight", "Rider & bike", 3, 30, 0.5, "kg")
    cda: float = _f(0.40, "Drag area (CdA)", "Rider & bike", 0.15, 0.8, 0.01, "m²")
    crr: float = _f(0.004, "Rolling resistance (Crr)", "Rider & bike", 0.001, 0.02, 0.0005)
    air_density: float = _f(1.20, "Air density", "Rider & bike", 0.9, 1.4, 0.01, "kg/m³")
    metabolic_efficiency: float = _f(0.24, "Metabolic efficiency (for kcal)", "Rider & bike",
                                     0.15, 0.30, 0.01)

    # Heart rate
    hr_low: int = _f(140, "Target zone low", "Heart rate", 80, 200, 1, "bpm")
    hr_high: int = _f(160, "Target zone high", "Heart rate", 80, 210, 1, "bpm")
    hr_max: int = _f(170, "Never exceed", "Heart rate", 90, 220, 1, "bpm")

    # Cadence
    cadence_low: int = _f(65, "Comfortable low", "Cadence", 30, 150, 1, "rpm")
    cadence_high: int = _f(95, "Comfortable high", "Cadence", 30, 150, 1, "rpm")
    cadence_excursion_low: int = _f(50, "Brief excursion low", "Cadence", 20, 150, 1, "rpm")
    cadence_excursion_high: int = _f(120, "Brief excursion high", "Cadence", 30, 200, 1, "rpm")
    cadence_excursion_max_s: int = _f(20, "Max excursion time", "Cadence", 1, 120, 1, "s")

    # Session
    session_minutes: int = _f(45, "Session length", "Session", 10, 180, 1, "min")
    warmup_minutes: int = _f(5, "Warm-up", "Session", 0, 30, 1, "min")
    cooldown_minutes: int = _f(5, "Cool-down", "Session", 0, 30, 1, "min")
    max_grade: float = _f(15.0, "Steepest climb", "Session", 0, 25, 0.5, "%")
    min_grade: float = _f(-10.0, "Steepest descent", "Session", -25, 0, 0.5, "%")
    gpx_grade_scale: float = _f(1.0, "GPX course grade scale", "Session", 0.1, 1.5, 0.05)
    auto_pause: bool = _f(True, "Auto-pause when you stop pedalling", "Session")

    # Step test
    step_warmup_s: int = _f(300, "Warm-up length", "Step test", 0, 1200, 30, "s")
    step_start_watts: int = _f(75, "Warm-up / start power", "Step test", 30, 400, 5, "W")
    step_end_watts: int = _f(200, "Final power", "Step test", 50, 600, 5, "W")
    step_start_rpm: int = _f(80, "Start cadence", "Step test", 40, 120, 1, "rpm")
    step_end_rpm: int = _f(90, "Final cadence", "Step test", 40, 120, 1, "rpm")
    step_ramp_minutes: int = _f(40, "Ramp length", "Step test", 5, 90, 1, "min")
    step_length_s: int = _f(120, "Step length", "Step test", 30, 600, 30, "s")

    # Trainer
    control_protocol: str = _f("auto", "Control protocol", "Trainer",
                               choices=["auto", "ftms", "wahoo"])
    resistance_control: str = _f(
        "auto", "Resistance control (auto, slope, erg = power only, manual = you set it)",
        "Trainer", choices=["auto", "slope", "erg", "manual"])
    trainer_assumed_mass_kg: float = _f(
        0.0, "FTMS weight compensation, only if trainer has no weight setting (0 = off)", "Trainer",
        0, 200, 1, "kg")
    use_simulator: bool = _f(False, "Use simulated devices (no hardware)", "Trainer")

    # Remembered devices (set from the Devices dialog)
    hr_device: str = _f("", "", "Devices", hidden=True)
    hr_device_name: str = _f("", "", "Devices", hidden=True)
    trainer_device: str = _f("", "", "Devices", hidden=True)
    trainer_device_name: str = _f("", "", "Devices", hidden=True)
    cadence_device: str = _f("", "", "Devices", hidden=True)
    cadence_device_name: str = _f("", "", "Devices", hidden=True)

    @property
    def total_mass_kg(self) -> float:
        return self.rider_mass_kg + self.bike_mass_kg

    @property
    def cw_kg_m(self) -> float:
        """Wind resistance coefficient as used by FTMS: 0.5 * rho * CdA."""
        return 0.5 * self.air_density * self.cda

    # -- persistence -------------------------------------------------------
    @classmethod
    def path(cls) -> Path:
        return config_dir() / "settings.json"

    @classmethod
    def load(cls) -> "Settings":
        s = cls()
        try:
            raw = json.loads(cls.path().read_text())
        except (OSError, ValueError):
            return s
        for f in fields(cls):
            if f.name in raw:
                try:
                    setattr(s, f.name, type(getattr(s, f.name))(raw[f.name]))
                except (TypeError, ValueError):
                    pass
        return s

    def save(self) -> None:
        tmp = self.path().with_suffix(".tmp")
        tmp.write_text(json.dumps(asdict(self), indent=2))
        tmp.replace(self.path())

    def copy(self) -> "Settings":
        return Settings(**asdict(self))
