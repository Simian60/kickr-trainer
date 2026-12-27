"""Bluetooth LE GATT definitions, parsers and command encoders.

Pure functions only (no I/O) so they can be unit-tested without hardware.

Standards used:
  * Heart Rate Service (0x180D)            - Polar H10 (and any BLE HR strap)
  * Cycling Power Service (0x1818)          - KICKR power / crank data
  * Cycling Speed & Cadence Service (0x1816) - optional external cadence sensor
  * Fitness Machine Service (0x1826, FTMS)  - trainer control (ERG / simulation)
  * Wahoo legacy trainer control characteristic (reverse engineered, not
    officially documented) - fallback for firmware without FTMS.
"""
from __future__ import annotations

import struct
from dataclasses import dataclass


def uuid16(short: int) -> str:
    return f"0000{short:04x}-0000-1000-8000-00805f9b34fb"


HR_SERVICE = uuid16(0x180D)
HR_MEASUREMENT = uuid16(0x2A37)
BATTERY_SERVICE = uuid16(0x180F)
BATTERY_LEVEL = uuid16(0x2A19)

CPS_SERVICE = uuid16(0x1818)
CPS_MEASUREMENT = uuid16(0x2A63)

CSC_SERVICE = uuid16(0x1816)
CSC_MEASUREMENT = uuid16(0x2A5B)

FTMS_SERVICE = uuid16(0x1826)
FTMS_FEATURE = uuid16(0x2ACC)
FTMS_INDOOR_BIKE_DATA = uuid16(0x2AD2)
FTMS_TRAINING_STATUS = uuid16(0x2AD3)
FTMS_SUPPORTED_POWER_RANGE = uuid16(0x2AD8)
FTMS_CONTROL_POINT = uuid16(0x2AD9)
FTMS_STATUS = uuid16(0x2ADA)

WAHOO_CONTROL = "a026e005-0a7d-4ab3-97fa-f1500f9feb8b"

USER_DATA_SERVICE = uuid16(0x181C)
UDS_WEIGHT = uuid16(0x2A98)        # uint16, 0.005 kg; KICKR uses it for simulation physics


def encode_weight(kg: float) -> bytes:
    return struct.pack("<H", int(_clamp(round(kg / 0.005), 0, 65535)))


def decode_weight(data: bytes) -> float:
    return struct.unpack_from("<H", data, 0)[0] * 0.005


# --------------------------------------------------------------------------
# Parsers
# --------------------------------------------------------------------------

@dataclass
class HrReading:
    bpm: int
    rr_s: list[float]          # RR intervals in seconds
    contact: bool | None       # None = sensor does not report contact


def parse_heart_rate(data: bytes) -> HrReading:
    flags = data[0]
    i = 1
    if flags & 0x01:
        bpm = struct.unpack_from("<H", data, i)[0]
        i += 2
    else:
        bpm = data[i]
        i += 1
    contact = None
    if flags & 0x04:                      # contact feature supported
        contact = bool(flags & 0x02)
    if flags & 0x08:                      # energy expended present
        i += 2
    rr = []
    if flags & 0x10:
        while i + 1 < len(data):
            rr.append(struct.unpack_from("<H", data, i)[0] / 1024.0)
            i += 2
    return HrReading(bpm, rr, contact)


def parse_indoor_bike_data(data: bytes) -> dict:
    """FTMS Indoor Bike Data (0x2AD2). Returns only the fields present."""
    out: dict = {}
    try:
        flags = struct.unpack_from("<H", data, 0)[0]
        i = 2
        if not flags & 0x0001:            # bit 0 is "More Data": 0 => speed present
            out["speed_kmh"] = struct.unpack_from("<H", data, i)[0] / 100.0
            i += 2
        if flags & 0x0002:
            i += 2                        # average speed
        if flags & 0x0004:
            out["cadence"] = struct.unpack_from("<H", data, i)[0] / 2.0
            i += 2
        if flags & 0x0008:
            i += 2                        # average cadence
        if flags & 0x0010:
            b = data[i:i + 3]
            out["distance_m"] = b[0] | (b[1] << 8) | (b[2] << 16)
            i += 3
        if flags & 0x0020:
            out["resistance"] = struct.unpack_from("<h", data, i)[0]
            i += 2
        if flags & 0x0040:
            out["power"] = struct.unpack_from("<h", data, i)[0]
            i += 2
        if flags & 0x0080:
            i += 2                        # average power
        if flags & 0x0100:
            out["energy_kcal"] = struct.unpack_from("<H", data, i)[0]
            i += 5                        # total(2) + per hour(2) + per minute(1)
        if flags & 0x0200:
            out["hr"] = data[i]
            i += 1
        if flags & 0x0400:
            i += 1                        # MET
        if flags & 0x0800:
            out["elapsed_s"] = struct.unpack_from("<H", data, i)[0]
            i += 2
    except (struct.error, IndexError):
        pass                              # truncated packet: return what we have
    return out


def parse_cycling_power(data: bytes) -> dict:
    """Cycling Power Measurement (0x2A63): power and crank revolution data."""
    out: dict = {}
    try:
        flags = struct.unpack_from("<H", data, 0)[0]
        out["power"] = struct.unpack_from("<h", data, 2)[0]
        i = 4
        if flags & 0x0001:
            i += 1                        # pedal power balance
        if flags & 0x0004:
            i += 2                        # accumulated torque
        if flags & 0x0010:
            i += 6                        # wheel revs (u32) + last wheel event (u16)
        if flags & 0x0020:
            revs, t = struct.unpack_from("<HH", data, i)
            out["crank_revs"] = revs
            out["crank_time"] = t         # 1/1024 s
            i += 4
    except (struct.error, IndexError):
        pass
    return out


def parse_csc(data: bytes) -> dict:
    """CSC Measurement (0x2A5B)."""
    out: dict = {}
    try:
        flags = data[0]
        i = 1
        if flags & 0x01:
            i += 6
        if flags & 0x02:
            revs, t = struct.unpack_from("<HH", data, i)
            out["crank_revs"] = revs
            out["crank_time"] = t
    except (struct.error, IndexError):
        pass
    return out


class CrankCadence:
    """Turns cumulative crank revolutions + event times into rpm."""

    def __init__(self, stale_after_s: float = 3.0):
        self._revs = None
        self._time = None
        self._rpm = 0.0
        self._since_change = 0.0
        self.stale_after_s = stale_after_s

    def update(self, revs: int, event_time: int, now: float) -> float:
        if self._revs is None:
            self._revs, self._time, self._last_now = revs, event_time, now
            return self._rpm
        d_revs = (revs - self._revs) & 0xFFFF
        d_time = (event_time - self._time) & 0xFFFF
        if d_revs > 0 and d_time > 0:
            rpm = d_revs * 60.0 * 1024.0 / d_time
            if rpm < 250:                 # reject garbage
                self._rpm = rpm
            self._last_now = now
        elif now - self._last_now > self.stale_after_s:
            self._rpm = 0.0
        self._revs, self._time = revs, event_time
        return self._rpm


# --------------------------------------------------------------------------
# FTMS control point
# --------------------------------------------------------------------------

FTMS_OP_REQUEST_CONTROL = 0x00
FTMS_OP_RESET = 0x01
FTMS_OP_SET_TARGET_POWER = 0x05
FTMS_OP_START = 0x07
FTMS_OP_STOP = 0x08
FTMS_OP_SET_SIM = 0x11
FTMS_OP_RESPONSE = 0x80

FTMS_RESULTS = {
    0x01: "success",
    0x02: "op code not supported",
    0x03: "invalid parameter",
    0x04: "operation failed",
    0x05: "control not permitted",
}


def _clamp(v, lo, hi):
    return max(lo, min(hi, v))


def ftms_request_control() -> bytes:
    return bytes([FTMS_OP_REQUEST_CONTROL])


def ftms_start() -> bytes:
    return bytes([FTMS_OP_START])


def ftms_stop(pause: bool = False) -> bytes:
    return bytes([FTMS_OP_STOP, 0x02 if pause else 0x01])


def ftms_set_target_power(watts: float) -> bytes:
    return struct.pack("<Bh", FTMS_OP_SET_TARGET_POWER, int(_clamp(round(watts), 0, 4000)))


def ftms_set_simulation(grade_pct: float, wind_mps: float = 0.0,
                        crr: float = 0.004, cw_kg_m: float = 0.51) -> bytes:
    """Indoor Bike Simulation Parameters.

    wind: sint16 0.001 m/s, grade: sint16 0.01 %, crr: uint8 0.0001,
    cw (wind resistance coefficient, kg/m): uint8 0.01.
    """
    return struct.pack(
        "<BhhBB",
        FTMS_OP_SET_SIM,
        int(_clamp(round(wind_mps * 1000), -32768, 32767)),
        int(_clamp(round(grade_pct * 100), -32768, 32767)),
        int(_clamp(round(crr * 10000), 0, 255)),
        int(_clamp(round(cw_kg_m * 100), 0, 255)),
    )


# Fitness Machine Feature (0x2ACC), second uint32: target setting features
FTMS_TARGET_POWER = 1 << 3
FTMS_TARGET_SIMULATION = 1 << 13


def parse_ftms_features(data: bytes) -> tuple[int, int]:
    """Returns (machine features, target setting features)."""
    data = bytes(data) + bytes(8)
    return struct.unpack_from("<II", data, 0)


def parse_ftms_response(data: bytes) -> tuple[int, int] | None:
    """Returns (request op code, result code) for a control point response."""
    if len(data) >= 3 and data[0] == FTMS_OP_RESPONSE:
        return data[1], data[2]
    return None


# --------------------------------------------------------------------------
# Wahoo legacy control (reverse engineered; used by several open source apps)
# --------------------------------------------------------------------------

def wahoo_unlock() -> bytes:
    return bytes([0x20, 0xEE, 0xFC])


def wahoo_set_erg(watts: float) -> bytes:
    return struct.pack("<BH", 0x42, int(_clamp(round(watts), 0, 4000)))


def wahoo_init_sim(total_mass_kg: float, crr: float, cw_kg_m: float) -> bytes:
    return struct.pack(
        "<BHHH", 0x43,
        int(_clamp(round(total_mass_kg * 100), 0, 65535)),
        int(_clamp(round(crr * 10000), 0, 65535)),
        int(_clamp(round(cw_kg_m * 1000), 0, 65535)),
    )


def wahoo_set_grade(grade_pct: float) -> bytes:
    g = _clamp(grade_pct / 100.0, -1.0, 1.0)
    return struct.pack("<BH", 0x46, int(_clamp(round((g + 1.0) * 32768), 0, 65535)))
