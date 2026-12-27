"""Road-cycling physics for the virtual bike (speed, distance) and energy."""
from __future__ import annotations

import math

G = 9.81


def resistive_force(mass: float, grade_pct: float, v: float,
                    crr: float, cda: float, rho: float) -> float:
    theta = math.atan(grade_pct / 100.0)
    return mass * G * (math.sin(theta) + crr * math.cos(theta)) + 0.5 * rho * cda * v * v


def steady_speed(power: float, mass: float, grade_pct: float,
                 crr: float = 0.004, cda: float = 0.4, rho: float = 1.2) -> float:
    """Speed (m/s) at which `power` balances the resistive forces."""
    power = max(0.0, power)
    lo, hi = 0.0, 40.0
    for _ in range(60):
        mid = 0.5 * (lo + hi)
        if mid * resistive_force(mass, grade_pct, mid, crr, cda, rho) < power:
            lo = mid
        else:
            hi = mid
    return 0.5 * (lo + hi)


def kcal_from_work(joules: float, efficiency: float = 0.24) -> float:
    """Metabolic energy from mechanical work (1 kJ of work ~ 1 kcal at 24%)."""
    return joules / max(efficiency, 0.05) / 4184.0


class VirtualBike:
    """Integrates speed from rider power and course grade."""

    def __init__(self, mass: float, crr: float, cda: float, rho: float):
        self.mass, self.crr, self.cda, self.rho = mass, crr, cda, rho
        self.v = 0.0
        self.distance = 0.0
        self.climbed = 0.0

    def step(self, power: float, grade_pct: float, dt: float) -> None:
        m_eff = self.mass + 1.5                       # wheel / drivetrain inertia
        n = max(1, int(math.ceil(dt / 0.25)))
        h = dt / n
        for _ in range(n):
            drive = max(0.0, power) / max(self.v, 1.0)
            f = resistive_force(self.mass, grade_pct, self.v, self.crr, self.cda, self.rho)
            self.v = max(0.0, self.v + (drive - f) / m_eff * h)
            d = self.v * h
            self.distance += d
            if grade_pct > 0:
                self.climbed += d * grade_pct / 100.0
