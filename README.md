# KICKR Trainer

Adaptive indoor training for a Wahoo KICKR (Core) with a Bluetooth heart-rate
strap (Polar H10 etc.) on Linux. It keeps your heart rate inside a target zone
(default 140–160 bpm, never above 170) and learns from each 45-minute session
to plan the next one.

## Install (Linux: Debian/Ubuntu)

    ./install.sh

Then run `kickr-trainer` from a terminal on the machine's own desktop, or pick
"KICKR Trainer" in the app menu. If you start it over SSH, set the display
first: `DISPLAY=:0 kickr-trainer` (or `WAYLAND_DISPLAY=wayland-0`).

Try it without hardware: `kickr-trainer --sim --speed 10`.

## Install (Windows 10/11)

Not yet tested on real Windows hardware: reports welcome.

1. Install Python 3.10 or newer from [python.org](https://www.python.org/downloads/)
   (tick *Add python.exe to PATH*) or with `winget install Python.Python.3.13`.
2. Download the project (*Code → Download ZIP* on GitHub, then unzip it, or
   `git clone`).
3. Double-click **`install.bat`**. It creates a virtualenv in `.venv`, installs
   the dependencies, adds *KICKR Trainer* to the Start menu and the desktop,
   and runs the tests.

Notes:

* Don't pair the strap or trainer in Windows Bluetooth settings: the app finds
  them itself in *Devices…*. If a device was paired before and won't connect,
  remove it in Windows settings and scan again.
* Built-in Bluetooth on some PCs is unreliable; a USB Bluetooth 5 adapter helps.
* Settings, your learned profile and session files are kept in
  `%APPDATA%\kickr-trainer`. When started from the shortcut there is no console;
  the log goes to `%APPDATA%\kickr-trainer\kickr-trainer.log`.
* Full screen / maximised keeps the screen on and the PC awake (Windows
  `SetThreadExecutionState`).
* To update: `git pull` (or download the ZIP again) and run `install.bat` again.

## First use

1. **Devices…**: put the heart rate monitor on (it may only advertise when worn), spin the
   pedals to wake the KICKR, then press *Scan*, pick both and press *Save & reconnect*.
   The status bar shows `trainer: connected (ftms)` or `(wahoo)`.
2. **Settings…**: enter your weight, bike weight and any changes to the limits.
3. **Step test** (loaded automatically the first time): 5 min at 75 W / 80 rpm,
   then 2-minute steps up to 200 W / 90 rpm over 40 minutes. The trainer is in
   ERG mode (it holds the power whatever gear you're in). The test ends at 170
   bpm, at the end, or when you press **Esc** to give up. Giving up early is fine.
4. After that, **Adaptive session** plans a fresh 45-minute mix of flats,
   gentle climbs, climbs and descents each time.

## Keys

| Key | Action |
|---|---|
| Space | start / pause / resume |
| Esc | finish (or give up the step test) |
| [ / ] | session 5 min shorter / longer (adaptive session, before you start) |
| + / − | make the slope 0.5% harder / easier for the rest of the session |
| F11 | full screen |
| Ctrl+Q | quit (an active session is saved) |

Each tile shows the live value in large type with the target after it in smaller
grey type (`179/225` W, `23.5/27.0` km/h). Heart rate and cadence show the
top and bottom of the allowed range beside the value instead.

While the window is **full screen or maximised** the app asks the desktop
(through the freedesktop ScreenSaver and PowerManagement D-Bus interfaces) not
to dim, blank, lock or suspend. KDE Plasma applies this after about 5 seconds.
The request is dropped when the window is restored or the app quits.

## How it learns

* **Heart-rate model**, fitted to every session at 1 Hz:
  `HR = a + b·power + c·minutes` (c = cardiac drift), with a first-order lag.
  The step test sets it up; each later session refines it (50/50 blend).
* **How hard you push on slopes**: in simulation mode the trainer sets
  resistance and you choose gear/cadence, so the app learns
  `power ≈ flat_power + W_per_% × slope` from your rides.
* **Gearing**: if your cadence falls below 65 on a climb for a sustained
  period, the steepest planned slope is reduced; if you cope, it rises 1% a session.
* **Planning**: target HR per segment type (flat ≈ 146, gentle ≈ 151,
  climb ≈ 157, descent ≈ 138) → power from the HR model → slope from your
  slope response. It then simulates the predicted HR (dotted line on the
  chart) and adjusts slopes so the peaks stay in the zone. Climbs get longer
  as sessions accumulate. As you get fitter, the same heart rate needs more
  power, so the slopes get steeper.
* **Live governor** (safety net): predicts HR 15 s ahead. Above 160 it eases
  the slope. At 167 (or a predicted 170) it switches the trainer to an easy
  ERG spin until HR is back below 158. In adaptive sessions it adds a little
  slope if you're well below 140.

Data: `~/.local/share/kickr-trainer/` (`profile.json`, `sessions/*.csv|json`).
Settings: `~/.config/kickr-trainer/settings.json`.
Delete `profile.json` to start learning from scratch.

## GPX courses

*GPX course ▾* → *Open GPX file…* or *GPX from URL…* load any GPX track or route that has elevation
data. Export one from RideWithGPS, Komoot or Strava (they need an account),
or download one from a sportive/event page. Slopes are smoothed and clamped to
+15/−10 %, and *Settings → GPX course grade scale* softens them (0.5 = half).
The heart-rate governor still applies.

## Trainer protocol notes

* **FTMS** (standard Fitness Machine Service) is used when the KICKR exposes
  it. Update the KICKR firmware in the Wahoo app first.
* FTMS simulation has no weight field. The KICKR Core takes weight from its
  User Data Service instead, and the app writes your rider + bike weight there
  when it connects (only if it has changed). If climbs feel too heavy, the
  trainer may already be allowing for a bike, so try bike weight 0.
* Cadence: taken from the trainer if it reports it, otherwise add a BLE
  cadence sensor (CSC) as the optional third device.

## Other trainers and bikes

The app checks what the trainer can do when it connects (the status bar shows
it, e.g. `trainer: connected (ftms, sim)`), and *Settings → Trainer →
Resistance control* can force a lower level:

| Mode | Used for | What happens |
|---|---|---|
| **slope** (`sim`) | FTMS trainers with simulation, Wahoo KICKRs | the trainer simulates the planned slope |
| **erg** | FTMS trainers that only take a target power, or that reject slope commands during a ride | each slope is turned into the power you'd ride it at, and the trainer holds that |
| **manual** | spin bikes and power meters with no control point (Schwinn IC4 / Bowflex C6, Stages or Assioma pedals on a basic trainer, ...) | nothing is sent; the banner tells you to turn the resistance up or down to match the target power |

The heart-rate limit works in every mode: in manual mode it tells you to turn
the resistance right down. ERG and manual rides still train the heart-rate
model, but not the slope response or the gearing limit, because the power was
set by the app rather than by how you rode the hill.

Bikes that only broadcast (Keiser M3i) or use their own protocol (Concept2
PM5, Peloton, older Tacx/Elite) are not supported.

## Tests

    .venv/bin/python -m pytest -q tests

## Licence

MIT, see [LICENSE](LICENSE). Not affiliated with Wahoo or Polar. The Wahoo
legacy control protocol support is based on community reverse engineering.
