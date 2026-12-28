"""Device layer: live telemetry, a simulator, and the real Bluetooth LE hub.

The rest of the app only talks to a DeviceHub:
    hub.telemetry.snapshot()  -> latest hr / power / cadence (None if stale)
    hub.set_erg(watts)        -> ERG mode (trainer holds power)
    hub.set_grade(percent)    -> simulation mode (trainer simulates a slope)
    hub.control_mode()        -> "sim" (slope), "erg" (power only) or "manual"
                                 (no control: the rider sets the resistance)
    hub.tick(dt)              -> advance the simulator (no-op for real devices)
"""
from __future__ import annotations

import asyncio
import collections
import logging
import math
import random
import threading
import time
from concurrent.futures import Future

from . import protocol as P
from .config import Settings

log = logging.getLogger(__name__)

STALE_S = 5.0
CADENCE_PRIORITY = {"csc": 3, "ftms": 2, "cps": 1, "sim": 2}


class Telemetry:
    """Thread-safe store of the latest values from all devices."""

    def __init__(self):
        self._lock = threading.Lock()
        self._v: dict = {}
        self._t: dict = {}
        self.status = {"hr": "not configured", "trainer": "not configured",
                       "cadence": "not configured"}
        self.control = "-"
        self.capability: str | None = None   # what the trainer can do; None = not known yet
        self.messages: collections.deque[str] = collections.deque(maxlen=50)

    def update(self, now: float | None = None, **values) -> None:
        now = time.monotonic() if now is None else now
        with self._lock:
            for k, v in values.items():
                self._v[k] = v
                self._t[k] = now

    def update_cadence(self, rpm: float, source: str, now: float | None = None) -> None:
        now = time.monotonic() if now is None else now
        with self._lock:
            cur = self._v.get("cadence_source")
            fresh = cur and now - self._t.get("cadence", 0) < 3.0
            if fresh and CADENCE_PRIORITY.get(cur, 0) > CADENCE_PRIORITY.get(source, 0):
                return
            self._v["cadence"] = rpm
            self._v["cadence_source"] = source
            self._t["cadence"] = self._t["cadence_source"] = now

    def snapshot(self, now: float | None = None) -> dict:
        now = time.monotonic() if now is None else now
        with self._lock:
            out = {}
            for k, v in self._v.items():
                out[k] = v if now - self._t.get(k, 0) < STALE_S else None
            return out

    def set_status(self, device: str, text: str) -> None:
        self.status[device] = text

    def message(self, text: str) -> None:
        log.info(text)
        self.messages.append(time.strftime("%H:%M:%S ") + text)


class DeviceHub:
    simulated = False

    def __init__(self, settings: Settings):
        self.settings = settings
        self.telemetry = Telemetry()

    def start(self) -> None: ...
    def stop(self) -> None: ...
    def tick(self, dt: float) -> None: ...
    def set_erg(self, watts: float) -> None: ...
    def set_grade(self, grade_pct: float) -> None: ...
    def hint_cadence(self, rpm: float | None) -> None: ...

    def now(self) -> float:
        return time.monotonic()

    def snapshot(self) -> dict:
        return self.telemetry.snapshot()

    def control_mode(self) -> str:
        """The user's choice, limited to what the trainer can do (sim > erg > manual)."""
        return resolve_control(self.settings.resistance_control, self.telemetry.capability)


CONTROL_ORDER = ("manual", "erg", "sim")


def resolve_control(pref: str, capability: str | None) -> str:
    want = {"slope": "sim", "erg": "erg", "manual": "manual"}.get(pref)
    if capability is None:
        return want or "sim"
    if want is None:
        return capability
    return want if CONTROL_ORDER.index(want) <= CONTROL_ORDER.index(capability) else capability


# --------------------------------------------------------------------------
# Simulator
# --------------------------------------------------------------------------

class SimHub(DeviceHub):
    """A simulated rider + trainer + HR strap, for testing without hardware.

    The rider's heart rate follows a first-order response to power with
    cardiac drift; in simulation mode the rider's power rises with the grade.
    """
    simulated = True

    def __init__(self, settings: Settings, seed: int | None = None):
        super().__init__(settings)
        self.rng = random.Random(seed)
        self.clock = 0.0
        self.mode = "sim"
        self.erg_watts = 0.0
        self.grade = 0.0
        self.cadence_hint = None
        # Rider physiology (deliberately not equal to the app's defaults)
        self.hr_a, self.hr_b, self.hr_drift, self.hr_tau = 58.0, 0.52, 0.15, 40.0
        self.flat_power, self.watts_per_grade = 125.0, 16.0
        self.hr = 72.0
        self.power = 0.0
        self.cadence = 0.0
        self._excursion = 0.0
        self.pedalling = True
        self.capability = "sim"     # set to "erg" or "manual" to test those paths

    def now(self) -> float:
        return self.clock

    def start(self) -> None:
        for d in ("hr", "trainer"):
            self.telemetry.set_status(d, "simulated")
        self.telemetry.capability = self.capability
        self.telemetry.control = f"sim, {self.control_mode()}"

    def set_erg(self, watts: float) -> None:
        self.mode, self.erg_watts = "erg", watts

    def set_grade(self, grade_pct: float) -> None:
        self.mode, self.grade = "sim", grade_pct

    def hint_cadence(self, rpm):
        self.cadence_hint = rpm

    def tick(self, dt: float) -> None:
        if dt <= 0:
            return
        self.clock += dt
        r = self.rng
        if not self.pedalling:
            target_p, cad = 0.0, 0.0
        elif self.mode == "erg":
            target_p = self.erg_watts
            if self.control_mode() == "manual":
                # a person turning a knob: slower, and never quite on the number
                target_p = self.power + (target_p + 6 * math.sin(self.clock / 90)
                                         - self.power) * min(1.0, dt / 6.0)
            cad = (self.cadence_hint or 85) + r.gauss(0, 2)
        else:
            target_p = max(0.0, self.flat_power + self.watts_per_grade * self.grade)
            if self.grade < -6 and r.random() < 0.3:
                target_p = 0.0
            cad = 86 - 1.6 * self.grade + r.gauss(0, 2)
        # Occasional brief cadence excursions
        if self._excursion <= 0 and r.random() < dt / 300:
            self._excursion = r.uniform(5, 15)
        if self._excursion > 0:
            self._excursion -= dt
            cad += 25
        self.power += (target_p - self.power) * min(1.0, dt / 2.0)
        p = max(0.0, self.power + r.gauss(0, 4))
        self.cadence = max(0.0, cad) if p > 0 else 0.0
        n = max(1, int(math.ceil(dt / 1.0)))
        for _ in range(n):
            ss = self.hr_a + self.hr_b * self.power + self.hr_drift * self.clock / 60.0
            self.hr += (ss - self.hr) * (dt / n) / self.hr_tau
        hr = int(round(self.hr + r.gauss(0, 0.8)))
        now = self.clock
        self.telemetry.update(now=now, hr=hr, power=round(p))
        self.telemetry.update_cadence(round(self.cadence), "sim", now=now)

    def snapshot(self) -> dict:
        return self.telemetry.snapshot(now=self.clock)


# --------------------------------------------------------------------------
# Real Bluetooth LE
# --------------------------------------------------------------------------

def _kinds(name: str, uuids: list[str]) -> list[str]:
    u = {x.lower() for x in uuids}
    kinds = []
    if P.HR_SERVICE in u:
        kinds.append("hr")
    if P.FTMS_SERVICE in u or P.CPS_SERVICE in u or name.upper().startswith("KICKR"):
        kinds.append("trainer")
    if P.CSC_SERVICE in u:
        kinds.append("cadence")
    return kinds


async def scan_devices(timeout: float = 8.0) -> list[dict]:
    from bleak import BleakScanner
    found = await BleakScanner.discover(timeout=timeout, return_adv=True)
    out = []
    for addr, (dev, adv) in found.items():
        name = adv.local_name or dev.name or ""
        kinds = _kinds(name, adv.service_uuids or [])
        if kinds:
            out.append(dict(address=addr, name=name or addr, kinds=kinds, rssi=adv.rssi))
    out.sort(key=lambda d: -(d["rssi"] or -999))
    return out


class _Connection:
    """Keeps one BLE device connected, reconnecting forever."""

    role = "device"

    def __init__(self, hub: "BleHub", address: str):
        self.hub = hub
        self.address = address
        self.client = None
        self._disconnected = asyncio.Event()

    @property
    def tel(self) -> Telemetry:
        return self.hub.telemetry

    async def run(self) -> None:
        from bleak import BleakClient
        delay = 2.0
        while True:
            self.tel.set_status(self.role, "connecting")
            self._disconnected.clear()
            try:
                self.client = BleakClient(
                    self.address, timeout=20.0,
                    disconnected_callback=lambda _c: self._disconnected.set())
                await self.client.connect()
                await self.setup()
                self.tel.set_status(self.role, "connected")
                self.tel.message(f"{self.role} connected ({self.address})")
                delay = 2.0
                await self._disconnected.wait()
                self.tel.message(f"{self.role} disconnected")
            except asyncio.CancelledError:
                await self._safe_disconnect()
                raise
            except Exception as e:                       # noqa: BLE001
                self.tel.message(f"{self.role}: {type(e).__name__}: {e}")
            await self._safe_disconnect()
            self.tel.set_status(self.role, "reconnecting")
            await asyncio.sleep(delay)
            delay = min(delay * 1.5, 15.0)

    async def _safe_disconnect(self):
        try:
            if self.client and self.client.is_connected:
                await self.client.disconnect()
        except Exception:                                # noqa: BLE001
            pass

    async def setup(self) -> None:
        raise NotImplementedError


class HrConnection(_Connection):
    role = "hr"

    async def setup(self):
        await self.client.start_notify(P.HR_MEASUREMENT, self._on_hr)

    def _on_hr(self, _char, data: bytearray):
        r = P.parse_heart_rate(bytes(data))
        if r.contact is False:
            self.tel.update(hr_contact=False)
            return
        self.tel.update(hr=r.bpm, hr_contact=True)
        if r.rr_s:
            self.tel.update(rr=r.rr_s)


class CadenceConnection(_Connection):
    role = "cadence"

    async def setup(self):
        self._crank = P.CrankCadence()
        await self.client.start_notify(P.CSC_MEASUREMENT, self._on_csc)

    def _on_csc(self, _char, data):
        d = P.parse_csc(bytes(data))
        if "crank_revs" in d:
            rpm = self._crank.update(d["crank_revs"], d["crank_time"], time.monotonic())
            self.tel.update_cadence(round(rpm), "csc")


class TrainerConnection(_Connection):
    role = "trainer"

    def __init__(self, hub, address):
        super().__init__(hub, address)
        self.mode = None                  # "ftms" | "wahoo" | None (no control point)
        self._cp_future: asyncio.Future | None = None
        self._crank = P.CrankCadence()
        self._wahoo_sim_ready = False
        self._lock = asyncio.Lock()
        self.ready = asyncio.Event()
        self.has_weight = False
        self.last_result: int | None = None

    async def setup(self):
        self.ready.clear()
        c = self.client
        svcs = c.services
        has_ftms = svcs.get_characteristic(P.FTMS_CONTROL_POINT) is not None
        has_bike_data = svcs.get_characteristic(P.FTMS_INDOOR_BIKE_DATA) is not None
        has_wahoo = svcs.get_characteristic(P.WAHOO_CONTROL) is not None
        has_cps = svcs.get_characteristic(P.CPS_MEASUREMENT) is not None
        if not (has_ftms or has_bike_data or has_wahoo or has_cps):
            raise RuntimeError("device reports neither power nor a trainer control point")
        pref = self.hub.settings.control_protocol
        if pref == "wahoo" and has_wahoo:
            self.mode = "wahoo"
        elif pref in ("auto", "ftms") and has_ftms:
            self.mode = "ftms"
        elif has_wahoo:
            self.mode = "wahoo"
        else:
            self.mode = None

        cap = "manual"
        if self.mode == "wahoo":
            cap = "sim"
        elif self.mode == "ftms":
            cap = "sim"                   # if the feature bits can't be read, try and see
            if svcs.get_characteristic(P.FTMS_FEATURE) is not None:
                try:
                    _, target = P.parse_ftms_features(await c.read_gatt_char(P.FTMS_FEATURE))
                    cap = ("sim" if target & P.FTMS_TARGET_SIMULATION else
                           "erg" if target & P.FTMS_TARGET_POWER else "manual")
                except Exception as e:                   # noqa: BLE001
                    self.tel.message(f"could not read FTMS features: {e}")
        self.tel.capability = cap
        want = self.hub.control_mode()
        self.tel.message(
            f"trainer: control point {self.mode.upper() if self.mode else 'none'}, "
            f"can do {CAP_TEXT[cap]}, using {CAP_TEXT[want]} "
            f"(FTMS={'yes' if has_ftms else 'no'}, Wahoo={'yes' if has_wahoo else 'no'}, "
            f"power={'yes' if has_cps or has_bike_data else 'no'})")
        self._set_control_text()

        self.has_weight = svcs.get_characteristic(P.UDS_WEIGHT) is not None
        if self.mode == "ftms" and self.has_weight:
            await self._sync_weight()

        if has_cps:
            await c.start_notify(P.CPS_MEASUREMENT, self._on_cps)
        if has_bike_data:
            await c.start_notify(P.FTMS_INDOOR_BIKE_DATA, self._on_bike_data)
        if self.mode is None or want == "manual":
            pass                          # nothing to control: the rider sets the resistance
        elif self.mode == "ftms":
            await c.start_notify(P.FTMS_CONTROL_POINT, self._on_cp)
            await self._ftms(P.ftms_request_control())
            await self._ftms(P.ftms_start(), required=False)
        else:
            await c.start_notify(P.WAHOO_CONTROL, lambda *_: None)
            await c.write_gatt_char(P.WAHOO_CONTROL, P.wahoo_unlock(), response=True)
            self._wahoo_sim_ready = False
        self.ready.set()
        self.hub._resend.set()            # re-apply the current target after (re)connect

    def _set_control_text(self):
        self.tel.control = f"{self.mode or 'no control'}, {self.hub.control_mode()}"

    async def _sync_weight(self):
        """FTMS simulation has no weight field; the KICKR takes it from the
        User Data Service instead. Write rider + bike mass if it differs."""
        want = round(self.hub.settings.total_mass_kg, 1)
        try:
            have = P.decode_weight(await self.client.read_gatt_char(P.UDS_WEIGHT))
            if abs(have - want) >= 0.1:
                await self.client.write_gatt_char(P.UDS_WEIGHT, P.encode_weight(want), response=True)
                self.tel.message(f"trainer weight updated {have:.1f} -> {want:.1f} kg")
            else:
                self.tel.message(f"trainer weight already {have:.1f} kg")
        except Exception as e:                           # noqa: BLE001
            self.tel.message(f"could not set trainer weight: {e}")

    # -- notifications --
    def _on_cps(self, _c, data):
        d = P.parse_cycling_power(bytes(data))
        if "power" in d:
            self.tel.update(power=d["power"])
        if "crank_revs" in d:
            rpm = self._crank.update(d["crank_revs"], d["crank_time"], time.monotonic())
            self.tel.update_cadence(round(rpm), "cps")

    def _on_bike_data(self, _c, data):
        d = P.parse_indoor_bike_data(bytes(data))
        if "power" in d:
            self.tel.update(power=d["power"])
        if "cadence" in d:
            self.tel.update_cadence(round(d["cadence"]), "ftms")
        if "speed_kmh" in d:
            self.tel.update(trainer_speed_kmh=d["speed_kmh"])

    def _on_cp(self, _c, data):
        r = P.parse_ftms_response(bytes(data))
        if r and self._cp_future and not self._cp_future.done():
            self._cp_future.set_result(r)

    # -- commands --
    async def _ftms(self, payload: bytes, required: bool = True) -> bool:
        loop = asyncio.get_running_loop()
        self._cp_future = loop.create_future()
        await self.client.write_gatt_char(P.FTMS_CONTROL_POINT, payload, response=True)
        self.last_result = None
        try:
            op, result = await asyncio.wait_for(self._cp_future, 3.0)
        except asyncio.TimeoutError:
            if required:
                self.tel.message(f"FTMS: no response to op 0x{payload[0]:02x}")
            return False
        self.last_result = result
        if result != 0x01:
            msg = P.FTMS_RESULTS.get(result, hex(result))
            self.tel.message(f"FTMS op 0x{op:02x}: {msg}")
            if result == 0x05 and payload[0] != P.FTMS_OP_REQUEST_CONTROL:
                await self._ftms(P.ftms_request_control())
            return False
        return True

    async def send(self, cmd: tuple) -> None:
        if not self.client or not self.client.is_connected or not self.ready.is_set():
            return
        if self.mode is None or self.hub.control_mode() == "manual":
            return
        s = self.hub.settings
        async with self._lock:
            kind, value = cmd
            if self.mode == "ftms":
                if kind == "erg":
                    await self._ftms(P.ftms_set_target_power(value))
                else:
                    g = value
                    if s.trainer_assumed_mass_kg > 0 and not self.has_weight:
                        g = value * s.total_mass_kg / s.trainer_assumed_mass_kg
                    ok = await self._ftms(P.ftms_set_simulation(g, 0.0, s.crr, s.cw_kg_m))
                    if not ok and self.last_result == 0x02:    # op code not supported
                        # trainer rejects slope commands: the session switches to target power
                        self.tel.capability = "erg"
                        self._set_control_text()
                        self.tel.message("trainer rejected the slope command: "
                                         "using target power (ERG) instead")
            else:
                if kind == "erg":
                    self._wahoo_sim_ready = False
                    await self.client.write_gatt_char(P.WAHOO_CONTROL, P.wahoo_set_erg(value),
                                                      response=True)
                else:
                    if not self._wahoo_sim_ready:
                        await self.client.write_gatt_char(
                            P.WAHOO_CONTROL,
                            P.wahoo_init_sim(s.total_mass_kg, s.crr, s.cw_kg_m), response=True)
                        self._wahoo_sim_ready = True
                    await self.client.write_gatt_char(P.WAHOO_CONTROL, P.wahoo_set_grade(value),
                                                      response=True)


CAP_TEXT = {"sim": "slope", "erg": "target power (ERG)", "manual": "no control (manual)"}


class BleHub(DeviceHub):
    """Runs bleak on its own asyncio loop in a background thread."""

    def __init__(self, settings: Settings):
        super().__init__(settings)
        self.loop = asyncio.new_event_loop()
        self._thread = threading.Thread(target=self._run_loop, daemon=True, name="ble")
        self._tasks: list = []
        self.trainer: TrainerConnection | None = None
        self._desired: tuple | None = None
        self._sent: tuple | None = None
        self._resend: asyncio.Event | None = None

    def _run_loop(self):
        asyncio.set_event_loop(self.loop)
        self.loop.run_forever()

    def start(self) -> None:
        self._thread.start()
        asyncio.run_coroutine_threadsafe(self._main(), self.loop)

    async def _main(self):
        self._resend = asyncio.Event()
        s = self.settings
        if s.hr_device:
            self._tasks.append(asyncio.create_task(HrConnection(self, s.hr_device).run()))
        if s.cadence_device:
            self._tasks.append(asyncio.create_task(
                CadenceConnection(self, s.cadence_device).run()))
        if s.trainer_device:
            self.trainer = TrainerConnection(self, s.trainer_device)
            self._tasks.append(asyncio.create_task(self.trainer.run()))
            self._tasks.append(asyncio.create_task(self._command_worker()))

    async def _command_worker(self):
        """Sends the latest desired trainer command, at most ~2 per second."""
        while True:
            try:
                await asyncio.wait_for(self._resend.wait(), 1.0)
            except asyncio.TimeoutError:
                pass
            force = self._resend.is_set()
            self._resend.clear()
            cmd = self._desired
            if cmd is None or self.trainer is None:
                continue
            if force or not self._same(cmd, self._sent):
                try:
                    await self.trainer.send(cmd)
                    self._sent = cmd
                except Exception as e:                   # noqa: BLE001
                    self.telemetry.message(f"trainer command failed: {e}")
                    self._sent = None
            await asyncio.sleep(0.5)

    @staticmethod
    def _same(a, b) -> bool:
        if a is None or b is None or a[0] != b[0]:
            return False
        tol = 1.0 if a[0] == "erg" else 0.1
        return abs(a[1] - b[1]) < tol

    def set_erg(self, watts: float) -> None:
        self._desired = ("erg", float(watts))

    def set_grade(self, grade_pct: float) -> None:
        self._desired = ("sim", float(grade_pct))

    def stop(self) -> None:
        async def _cancel():
            for t in self._tasks:
                t.cancel()
            await asyncio.gather(*self._tasks, return_exceptions=True)
        if self._thread.is_alive():
            fut = asyncio.run_coroutine_threadsafe(_cancel(), self.loop)
            try:
                fut.result(timeout=5)
            except Exception:                            # noqa: BLE001
                pass
            self.loop.call_soon_threadsafe(self.loop.stop)

    def scan(self, timeout: float = 8.0) -> Future:
        return asyncio.run_coroutine_threadsafe(scan_devices(timeout), self.loop)


def scan_in_thread(timeout: float = 8.0) -> Future:
    """Scan without a running BleHub (e.g. while the simulator is active)."""
    fut: Future = Future()

    def run():
        try:
            fut.set_result(asyncio.run(scan_devices(timeout)))
        except Exception as e:                           # noqa: BLE001
            fut.set_exception(e)
    threading.Thread(target=run, daemon=True).start()
    return fut


def make_hub(settings: Settings) -> DeviceHub:
    return SimHub(settings) if settings.use_simulator else BleHub(settings)
