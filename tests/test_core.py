"""Headless tests: protocol encoders/parsers, and full simulated sessions."""
import struct

import numpy as np

from kickr_trainer import protocol as P
from kickr_trainer.config import Settings
from kickr_trainer.course import parse_gpx, step_test
from kickr_trainer.devices import SimHub
from kickr_trainer.model import RiderProfile, analyse_ride, analyse_step_test, plan_session
from kickr_trainer.session import SessionEngine


def test_hr_parse():
    assert P.parse_heart_rate(bytes([0x00, 72])).bpm == 72
    r = P.parse_heart_rate(bytes([0x16, 150, 0x00, 0x04]))   # contact + RR 1024/1024
    assert r.bpm == 150 and r.contact is True and r.rr_s == [1.0]
    assert P.parse_heart_rate(bytes([0x01, 0x2C, 0x01])).bpm == 300


def test_indoor_bike_data():
    # flags: speed present (bit0=0), cadence (bit2), power (bit6)
    data = struct.pack("<HHHh", 0x0044, 3000, 180, 210)
    d = P.parse_indoor_bike_data(data)
    assert d == {"speed_kmh": 30.0, "cadence": 90.0, "power": 210}


def test_ftms_encoders():
    assert P.ftms_set_target_power(150) == bytes([0x05, 150, 0])
    b = P.ftms_set_simulation(-2.5, 0, 0.004, 0.24)
    assert b[0] == 0x11 and struct.unpack("<hhBB", b[1:]) == (0, -250, 40, 24)
    assert P.wahoo_set_grade(0) == struct.pack("<BH", 0x46, 32768)


def test_weight_encoding():
    assert P.encode_weight(83.0) == bytes.fromhex("d840")      # value read from the KICKR
    assert P.decode_weight(bytes.fromhex("d840")) == 83.0


def test_crank_cadence():
    c = P.CrankCadence()
    c.update(10, 0, 0.0)
    assert round(c.update(11, 768, 0.75)) == 80        # 1 rev in 0.75 s


def test_gpx():
    pts = "".join(f'<trkpt lat="{51 + i * 0.0009}" lon="0"><ele>{100 + (i * 3 if i < 20 else 60 - (i - 20) * 2)}</ele></trkpt>'
                  for i in range(50))
    gpx = f'<gpx xmlns="http://www.topografix.com/GPX/1/1"><trk><name>T</name><trkseg>{pts}</trkseg></trk></gpx>'
    c = parse_gpx(gpx.encode(), "t.gpx", Settings())
    assert c.basis == "distance" and 4900 < c.total < 5100
    assert max(s.grade for s in c.segments) > 2 and min(s.grade for s in c.segments) < -1


def _run(engine, hub, dt=1.0, limit=4 * 3600):
    engine.start()
    t = 0.0
    while engine.state == engine.RUNNING and t < limit:
        hub.tick(dt)
        engine.tick(dt)
        t += dt


def test_step_test_and_adaptive_rides():
    s = Settings()
    prof = RiderProfile()
    hub = SimHub(s, seed=1)
    eng = SessionEngine(hub, s, step_test(s))
    _run(eng, hub)
    res = analyse_step_test(prof, eng.samples, s, eng.finish_reason)
    print("step test:", eng.finish_reason, res)
    m = prof.model
    # simulated rider: a=58, b=0.52
    assert abs(m.b - 0.52) < 0.1, m
    assert prof.step_test_done

    for n in range(4):
        hub = SimHub(s, seed=10 + n)
        hub.hr_a -= n * 2                     # rider getting fitter
        course = plan_session(prof, s, seed=n)
        assert all(s.min_grade <= g.grade <= s.max_grade for g in course.segments)
        assert abs(course.total - s.session_minutes * 60) < 1
        eng = SessionEngine(hub, s, course, recovery_watts=prof.flat_power * 0.5)
        _run(eng, hub)
        summ = eng.summary()
        res = analyse_ride(prof, eng.samples, course, s)
        print(f"ride {n}: max_hr={summ['max_hr']} avg={summ['avg_hr']} "
              f"zone={res.get('in_zone_pct')}% above={res.get('above_zone_pct')}% "
              f"flat_p={prof.flat_power:.0f} wpg={prof.watts_per_grade:.1f} "
              f"grades={[g.grade for g in course.segments]}")
        assert summ["max_hr"] < s.hr_max
        assert eng.finish_reason == "completed"


def test_governor_protects_hr_limit():
    """A rider far less fit than the model expects must still stay under 170."""
    s = Settings()
    prof = RiderProfile()
    hub = SimHub(s, seed=3)
    hub.hr_a, hub.flat_power, hub.watts_per_grade = 80.0, 180.0, 30.0
    course = plan_session(prof, s, seed=5)
    eng = SessionEngine(hub, s, course)
    _run(eng, hub)
    hrs = np.array([x["hr"] for x in eng.samples if x["hr"]])
    print("unfit rider: max", hrs.max(), "overrides", eng.summary()["hr_overrides"])
    assert hrs.max() < s.hr_max


# --------------------------------------------------------------------------
# Trainers that can't do slopes (ERG only) or can't be controlled (manual)
# --------------------------------------------------------------------------

def test_resolve_control():
    from kickr_trainer.devices import resolve_control
    assert resolve_control("auto", None) == "sim"
    assert resolve_control("auto", "erg") == "erg"
    assert resolve_control("slope", "erg") == "erg"          # can't do more than the trainer
    assert resolve_control("erg", "sim") == "erg"
    assert resolve_control("manual", "sim") == "manual"
    assert resolve_control("erg", "manual") == "manual"
    machine, target = P.parse_ftms_features(struct.pack("<II", 0x4003, 0x600C))  # KICKR Core
    assert target & P.FTMS_TARGET_SIMULATION and target & P.FTMS_TARGET_POWER


def _profiled(s):
    prof = RiderProfile()
    hub = SimHub(s, seed=1)
    eng = SessionEngine(hub, s, step_test(s))
    _run(eng, hub)
    analyse_step_test(prof, eng.samples, s, eng.finish_reason)
    return prof


def test_erg_and_manual_rides():
    s = Settings()
    for cap in ("erg", "manual"):
        prof = _profiled(s)
        wpg = prof.watts_per_grade
        hub = SimHub(s, seed=7)
        hub.capability = cap
        hub.start()
        course = plan_session(prof, s, seed=2)
        eng = SessionEngine(hub, s, course, recovery_watts=prof.flat_power * 0.5, profile=prof)
        cues = 0
        eng.start()
        while eng.state == eng.RUNNING:
            hub.tick(1.0)
            eng.tick(1.0)
            cues += eng.resistance_cue is not None
        assert eng.finish_reason == "completed"
        assert {x["ctrl"] for x in eng.samples} == {cap}
        assert hub.mode == "erg"                  # never sent a slope
        summ = eng.summary()
        print(cap, "max_hr", summ["max_hr"], "on target", summ["on_target_pct"], "cues", cues)
        assert summ["max_hr"] < s.hr_max
        assert summ["on_target_pct"] > 60
        if cap == "manual":
            assert cues > 0                       # the rider gets told to adjust
        analyse_ride(prof, eng.samples, course, s)
        assert prof.watts_per_grade == wpg        # dictated power teaches nothing about slopes


def test_unfit_rider_erg_and_manual():
    s = Settings()
    for cap in ("erg", "manual"):
        hub = SimHub(s, seed=3)
        hub.hr_a = 80.0
        hub.capability = cap
        hub.start()
        eng = SessionEngine(hub, s, plan_session(RiderProfile(), s, seed=5))
        _run(eng, hub)
        hrs = [x["hr"] for x in eng.samples if x["hr"]]
        print(cap, "unfit max", max(hrs))
        assert max(hrs) < s.hr_max


class _FakeServices:
    def __init__(self, uuids):
        self.uuids = set(uuids)

    def get_characteristic(self, u):
        return u if u in self.uuids else None


class _FakeClient:
    """Pretends to be an FTMS trainer that rejects simulation parameters."""

    def __init__(self, uuids, target_features=0, reject_sim=False):
        self.services = _FakeServices(uuids)
        self.is_connected = True
        self.notify = {}
        self.target_features = target_features
        self.reject_sim = reject_sim
        self.writes = []

    async def start_notify(self, u, cb):
        self.notify[u] = cb

    async def read_gatt_char(self, u):
        if u == P.FTMS_FEATURE:
            return struct.pack("<II", 0x4003, self.target_features)
        if u == P.UDS_WEIGHT:
            return P.encode_weight(89.0)
        raise KeyError(u)

    async def write_gatt_char(self, u, data, response=True):
        self.writes.append((u, bytes(data)))
        if u == P.FTMS_CONTROL_POINT:
            ok = not (self.reject_sim and data[0] == 0x11)
            self.notify[u](None, bytes([0x80, data[0], 0x01 if ok else 0x02]))


def _connect(client):
    import asyncio
    from kickr_trainer.devices import BleHub, TrainerConnection
    s = Settings()
    hub = BleHub(s)

    async def go():
        hub._resend = asyncio.Event()
        t = TrainerConnection(hub, "00:00")
        t.client = client
        await t.setup()
        await t.send(("sim", 3.0))
        return t
    return hub, asyncio.run(go())


def test_trainer_capability_detection():
    ftms = [P.FTMS_CONTROL_POINT, P.FTMS_INDOOR_BIKE_DATA, P.FTMS_FEATURE]
    # KICKR-like: slopes supported
    hub, _ = _connect(_FakeClient(ftms, 0x600C))
    assert hub.control_mode() == "sim"
    # advertises slopes but rejects them during a ride -> falls back to ERG
    hub, _ = _connect(_FakeClient(ftms, 0x600C, reject_sim=True))
    assert hub.control_mode() == "erg"
    # feature bits say power only
    hub, _ = _connect(_FakeClient(ftms, 0x0008))
    assert hub.control_mode() == "erg"
    # power meter / spin bike with no control point: manual, nothing written
    c = _FakeClient([P.CPS_MEASUREMENT])
    hub, _ = _connect(c)
    assert hub.control_mode() == "manual" and c.writes == []
    # read-only FTMS bike (Indoor Bike Data, no control point)
    c = _FakeClient([P.FTMS_INDOOR_BIKE_DATA])
    hub, _ = _connect(c)
    assert hub.control_mode() == "manual" and c.writes == []


# --------------------------------------------------------------------------
# Windows specifics (exercised on any OS by faking the platform)
# --------------------------------------------------------------------------

def test_windows_paths(monkeypatch, tmp_path):
    from kickr_trainer import config
    monkeypatch.delenv("XDG_CONFIG_HOME", raising=False)
    monkeypatch.delenv("XDG_DATA_HOME", raising=False)
    monkeypatch.setattr(config.sys, "platform", "win32")
    monkeypatch.setenv("APPDATA", str(tmp_path / "Roaming"))
    assert config.config_dir() == tmp_path / "Roaming" / "kickr-trainer"
    assert config.data_dir() == tmp_path / "Roaming" / "kickr-trainer"
    # XDG overrides still win (the tests and screenshots rely on that)
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "x"))
    assert config.data_dir() == tmp_path / "x" / "kickr-trainer"


def test_windows_sleep_inhibit(monkeypatch):
    from kickr_trainer import inhibit
    calls = []
    monkeypatch.setattr(inhibit.SleepInhibitor, "_win_set_state",
                        staticmethod(lambda f: calls.append(f) or 1))
    i = inhibit.SleepInhibitor(platform="win32")
    i.set(True)
    i.set(True)                                   # no second request
    assert i.active
    i.set(False)
    assert not i.active
    assert calls == [inhibit.ES_CONTINUOUS | inhibit.ES_SYSTEM_REQUIRED
                     | inhibit.ES_DISPLAY_REQUIRED, inhibit.ES_CONTINUOUS]
