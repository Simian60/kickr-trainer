# KICKR Trainer

Adaptive indoor cycling sessions driven by your heart rate. Connect a smart
trainer and a Bluetooth heart-rate monitor, and the app plans each ride as a
mix of flats, climbs and descents that keeps your heart rate inside a target
zone, without letting it pass a hard limit you set. It learns how your heart
rate responds to effort from every ride, and uses that to plan the next one.

It was written for a Wahoo KICKR, but works with any trainer that uses the
standard Bluetooth fitness machine protocol (FTMS), and has fallbacks for
trainers that only hold a target power and for bikes that can't be controlled
at all. It runs on Linux and Windows.

![Adaptive session](docs/screenshots/adaptive-ride.png)

> **Heart-rate limits are yours to choose.** The defaults (target zone
> 140–160 bpm, never above 170) are only a starting point and won't suit
> everyone: heart-rate zones vary a lot between people and with age. Set them
> from your own experience, a fitness test or advice from your doctor or coach.
> The app is a training aid, not a medical device.

## Features

* **Step test** to measure how your heart rate responds to power.
* **Adaptive sessions**, planned fresh each time from what has been learned:
  flats, gentle climbs, climbs and descents, with a warm-up and cool-down.
* **Live heart-rate governor** that eases the resistance when your heart rate
  goes above the zone, and drops to an easy spin before it reaches the limit.
* **Cadence monitoring**: tells you to change gear when your cadence stays
  outside a comfortable range.
* **GPX courses**: ride any route with elevation data, with the same
  heart-rate protection.
* Large live display of heart rate, power, cadence, slope, speed, time and
  calories, with targets; a shaded course profile showing your position;
  heart-rate and power charts.
* Keeps the screen on and the PC awake while full screen or maximised.
* Mouse and keyboard control, and a simulator for trying it without hardware.

## What you need

* **A smart trainer or bike**: see [Trainers and bikes](#trainers-and-bikes).
* **A Bluetooth heart-rate monitor**: any chest strap, arm band or watch that
  broadcasts the standard Bluetooth heart-rate profile (Polar, Wahoo, Garmin,
  Coospo and so on). ANT+-only straps don't work.
* **A PC with Bluetooth LE**, running Linux (BlueZ) or Windows 10/11.
* Optional: a Bluetooth cadence sensor, if your trainer doesn't report cadence.

## Install

### Linux (Debian, Ubuntu and derivatives)

    git clone https://github.com/Simian60/kickr-trainer.git
    cd kickr-trainer
    ./install.sh

The script installs any missing system packages (it asks for your password
only if something is missing), creates a Python virtualenv in `.venv`, adds a
`kickr-trainer` command in `~/.local/bin` and an entry in the desktop's app
menu, and runs the tests. On other distributions, install Python 3.10+, BlueZ
and the Qt runtime libraries yourself, then run the script.

To update: `git pull`, then run `./install.sh` again.

### Windows 10/11

Not yet tested on real Windows hardware: reports welcome.

1. Install Python 3.10 or newer from [python.org](https://www.python.org/downloads/)
   (tick *Add python.exe to PATH*), or with `winget install Python.Python.3.13`.
2. Download the project (*Code → Download ZIP* on GitHub, then unzip it), or
   `git clone` it.
3. Double-click **`install.bat`**. It creates a virtualenv in `.venv`, installs
   the dependencies, adds *KICKR Trainer* to the Start menu and the desktop,
   and runs the tests.

To update: download the ZIP again (or `git pull`) and run `install.bat` again.

## Running

Start *KICKR Trainer* from the app menu or Start menu, or from a terminal:

| Command | |
|---|---|
| `kickr-trainer` | normal use, with your devices |
| `kickr-trainer --sim` | simulated rider, trainer and strap: no hardware needed |
| `kickr-trainer --sim --speed 10` | simulator at 10× speed |
| `kickr-trainer --fullscreen` | start full screen |
| `kickr-trainer --debug` | detailed logging |

On Windows the command is `.venv\Scripts\kickr-trainer.exe`.

## First use

1. **Devices…**: put the heart rate monitor on (it may only advertise when
   worn), turn the pedals to wake the trainer, then press *Scan for devices*.
   Pick your heart-rate monitor and trainer (and cadence sensor, if you have
   one) and press *Save & reconnect*. The status bar shows what is connected
   and how the trainer is being controlled. Don't pair the devices in the
   operating system's Bluetooth settings: the app connects to them directly.
2. **Settings…**: enter your weight and your bike's weight, and set the
   heart-rate zone and limit that are right for you.
3. **Step test** (loaded automatically the first time): with the default
   settings, 5 minutes at 75 W and 80 rpm, then 2-minute steps up to 200 W and
   90 rpm over 40 minutes. The trainer holds each power whatever gear you're
   in (ERG mode). The test ends when your heart rate reaches the limit, when
   the ramp finishes, or when you press **Esc**. Stopping early is fine: the
   app learns from whatever you managed. If the default powers are far too
   easy or too hard for you, change the step test's start and final power in
   Settings first.
4. After that, **Adaptive session** plans a new session each time.

## The main screen

The top tiles show live heart rate, power and cadence. The smaller tiles show
the current slope, the time to the next change, speed, time remaining and
calories. Power and speed show the target after the live value in smaller grey
type (for example `179/225` W); heart rate and cadence show the top and bottom
of their range beside the value. Colours show how you're doing: green on
target, amber or red when off it, and blue for a heart rate below the zone.

Below them are the course profile (shaded by steepness, with your position)
and charts of heart rate (with the target zone, the limit and the predicted
heart rate) and power (actual, target and planned).

## Controls

| Key | Action |
|---|---|
| Space | start / pause / resume |
| Esc | finish the session (or stop the step test) |
| [ / ] | session 5 minutes shorter / longer (adaptive session, before you start) |
| + / − | make the slope 0.5 % harder / easier for the rest of the session |
| F11 | full screen on / off |
| Ctrl+Q | quit (a session in progress is saved) |

The toolbar has *Adaptive session* (with the **− 45 min +** length control),
*Step test*, *GPX course ▾*, *Start/Pause*, *Finish*, *Devices*, *Settings*,
*History* (past sessions and how your fitness has changed) and *Full screen*.

While the window is full screen or maximised, the app asks the operating
system not to dim, blank or lock the screen, or suspend the PC. On Linux this
uses the freedesktop ScreenSaver and PowerManagement D-Bus interfaces, which
KDE Plasma and most other desktops support (KDE waits about 5 seconds before
applying it); on Windows it uses `SetThreadExecutionState`. The request ends
when the window is restored or the app quits.

## Settings and defaults

All settings are in *Settings…* and are saved between runs.

**Rider & bike**

| Setting | Default | Notes |
|---|---|---|
| Rider weight | 80 kg | |
| Bike weight | 9 kg | |
| Drag area (CdA) | 0.40 m² | upright on a road bike; used for virtual speed |
| Rolling resistance (Crr) | 0.0040 | |
| Air density | 1.20 kg/m³ | |
| Metabolic efficiency | 0.24 | converts work done into calories burned |

**Heart rate**

| Setting | Default | Notes |
|---|---|---|
| Target zone low | 140 bpm | |
| Target zone high | 160 bpm | |
| Never exceed | 170 bpm | the governor acts before this is reached; it also ends the step test |

**Cadence**

| Setting | Default | Notes |
|---|---|---|
| Comfortable low / high | 65 / 95 rpm | outside this range you are told to change gear |
| Brief excursion low / high | 50 / 120 rpm | short spells out to these limits are allowed... |
| Max excursion time | 20 s | ...for up to this long before you are alerted |

**Session**

| Setting | Default | Notes |
|---|---|---|
| Session length | 45 min | includes warm-up and cool-down; also on the toolbar |
| Warm-up / Cool-down | 5 / 5 min | |
| Steepest climb | 15 % | limit for planned slopes and GPX courses |
| Steepest descent | −10 % | |
| GPX course grade scale | 1.0 | 0.5 halves the slopes of GPX courses |
| Auto-pause | on | pauses the session when you stop pedalling |

**Step test**

| Setting | Default |
|---|---|
| Warm-up length | 300 s |
| Warm-up / start power | 75 W |
| Final power | 200 W |
| Start / final cadence | 80 / 90 rpm |
| Ramp length | 40 min |
| Step length | 120 s |

**Trainer**

| Setting | Default | Notes |
|---|---|---|
| Control protocol | auto | FTMS if the trainer has it, otherwise Wahoo's own protocol |
| Resistance control | auto | slope, erg or manual: see [Trainers and bikes](#trainers-and-bikes) |
| FTMS weight compensation | 0 (off) | only for FTMS trainers with no weight setting: the weight the trainer assumes, so slopes can be scaled to yours |
| Use simulated devices | off | same as `--sim` |

## How it learns

* **Heart-rate model**, fitted to every session:
  `HR = a + b × power + c × minutes`, where c is cardiac drift (the slow rise
  in heart rate at a steady effort), plus a delay for how quickly your heart
  rate reacts. The step test sets it up, and each later session refines it.
* **How hard you push on slopes**: when the trainer simulates slopes, you
  choose the gear and cadence, so the app learns how your power rises with
  the slope.
* **Gearing**: if your cadence stays below the comfortable range on a climb,
  the steepest planned slope is reduced; if you cope, it rises 1 % per
  session. It starts at 6 % and never goes above *Steepest climb*.
* **Planning**: each kind of segment has a target heart rate within your
  zone: flats 30 % of the way up the zone, gentle climbs 55 %, climbs 85 %,
  and descents just below the zone. With the default zone that is about 146,
  151, 157 and 138 bpm. The model turns each target heart rate into a power,
  and your slope response turns that power into a slope. The planner then
  simulates the predicted heart rate (the dotted line on the chart) and
  adjusts the slopes so the peaks stay inside the zone. Climbs start at up to
  2 minutes long and get longer as sessions accumulate, up to 5 minutes. As
  you get fitter, the same heart rate needs more power, so the slopes get
  steeper.
* **Live governor** (the safety net): predicts your heart rate 15 seconds
  ahead. Above the zone, it eases the slope. Within 3 bpm of the limit, or if
  it predicts the limit will be reached, it switches the trainer to an easy
  spin (half your usual flat-road power, between 50 and 120 W) until your
  heart rate is 2 bpm below the top of the zone. In adaptive sessions it adds
  a little slope if you are well below the zone.

To start learning from scratch, delete `profile.json` (see [Files](#files)).

## GPX courses

*GPX course ▾* → *Open GPX file…* or *GPX from URL…* loads any GPX track or
route with elevation data, for example one exported from RideWithGPS, Komoot
or Strava, or downloaded from an event page. Slopes are smoothed and limited
by the *Steepest climb* and *Steepest descent* settings, and *GPX course
grade scale* softens them. The target power follows the slope but stays
within the range that keeps you in your heart-rate zone, and the heart-rate
governor still applies.

## Trainers and bikes

The app checks what the trainer can do when it connects, and the status bar
shows the result (for example `trainer: connected (ftms, sim)`). *Settings →
Trainer → Resistance control* can force a lower level:

| Mode | Used for | What happens |
|---|---|---|
| **slope** (`sim`) | FTMS trainers with simulation; Wahoo KICKRs | the trainer simulates the planned slope |
| **erg** | FTMS trainers that only take a target power, or that reject slope commands during a ride | each slope is turned into the power you'd ride it at, and the trainer holds that |
| **manual** | spin bikes and power meters with no control (e.g. Schwinn IC4 / Bowflex C6, power-meter pedals on a basic trainer) | nothing is sent; the banner tells you to turn the resistance up or down to match the target power |

Trainers that should work in slope mode include current models from Wahoo
(KICKR, KICKR Core, Snap, Move, Bike), Tacx/Garmin (Neo, Flux), Elite (Suito,
Direto, Justo), Zwift Hub, Saris, JetBlack, Wattbike Atom and Stages SB20.
Only the KICKR Core has been tested so far; reports on others are welcome.
Update the trainer's firmware first.

The heart-rate limit works in every mode: in manual mode the banner tells you
to turn the resistance right down. ERG and manual rides still train the
heart-rate model, but not the slope response or the gearing limit, because the
power was set by the app rather than by how you rode the hill.

Not supported: bikes that only broadcast their data (Keiser M3i), bikes with
their own closed protocols (Concept2 PM5, Peloton, Echelon), and older
trainers that only use ANT+ or a proprietary protocol.

Protocol notes:

* FTMS slope simulation has no weight field. Trainers that offer the User
  Data Service (such as the KICKR Core) take your weight from there, and the
  app writes your rider + bike weight to it when it connects (only if it has
  changed). If climbs feel too heavy, the trainer may already be allowing for
  a bike, so try a bike weight of 0.
* Cadence comes from a cadence sensor if you have one, otherwise from the
  trainer.

## Files

| | Linux | Windows |
|---|---|---|
| Settings | `~/.config/kickr-trainer/settings.json` | `%APPDATA%\kickr-trainer\settings.json` |
| Learned profile | `~/.local/share/kickr-trainer/profile.json` | `%APPDATA%\kickr-trainer\profile.json` |
| Sessions (CSV at 1 Hz + JSON summary) | `~/.local/share/kickr-trainer/sessions/` | `%APPDATA%\kickr-trainer\sessions\` |
| Log, when started without a console | | `%APPDATA%\kickr-trainer\kickr-trainer.log` |

`XDG_CONFIG_HOME` and `XDG_DATA_HOME` override these locations on any platform.

## Troubleshooting

* **A device doesn't appear in the scan**: heart-rate monitors usually only
  broadcast while worn, and trainers sleep until the pedals turn. Many devices
  allow only one connection at a time, so disconnect them from phone apps,
  Zwift and so on. On Windows, if a device was paired in Bluetooth settings
  before, remove it there and scan again.
* **Bluetooth is unreliable**: built-in Bluetooth on some PCs is poor, and a
  USB Bluetooth 5 adapter usually helps. On Linux, check that the `bluetooth`
  service is running.
* **Starting the app over SSH (Linux)**: it needs the desktop's display, for
  example `DISPLAY=:0 kickr-trainer`, or `WAYLAND_DISPLAY=wayland-0
  kickr-trainer` on Wayland.
* **The trainer doesn't change resistance**: check the status bar. `manual`
  means the app found no control it can use; if your trainer should have one,
  try setting *Control protocol* to `ftms` or `wahoo`.

## Tests

    .venv/bin/python -m pytest -q tests

On Windows: `.venv\Scripts\python -m pytest -q tests`.

## Licence

MIT, see [LICENSE](LICENSE). Not affiliated with Wahoo, Polar or any other
manufacturer named here. The Wahoo control protocol support is based on
community reverse engineering.
