"""Qt user interface."""
from __future__ import annotations

import argparse
import collections
import logging
import sys
import time
import traceback
from dataclasses import fields
from pathlib import Path

import numpy as np
import pyqtgraph as pg
from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QAction, QColor, QFont, QKeySequence, QPalette, QShortcut
from PySide6.QtWidgets import (
    QApplication, QCheckBox, QComboBox, QDialog, QDialogButtonBox, QDoubleSpinBox,
    QFileDialog, QFormLayout, QFrame, QGridLayout, QGroupBox, QHBoxLayout,
    QHeaderView, QInputDialog, QLabel, QMainWindow, QMenu, QMessageBox, QPlainTextEdit,
    QPushButton, QScrollArea, QSizePolicy, QSpinBox, QTableWidget, QTableWidgetItem,
    QToolBar, QToolButton, QVBoxLayout, QWidget)

from . import storage
from .config import Settings
from .course import Course, fetch_url, parse_gpx, step_test
from .devices import BleHub, DeviceHub, SimHub, scan_in_thread
from .inhibit import SleepInhibitor
from .model import RiderProfile, analyse_ride, analyse_step_test, plan_session
from .session import SessionEngine

log = logging.getLogger(__name__)

BG, PANEL, TEXT, DIM = "#101317", "#1a1f26", "#e8eaed", "#8a93a0"
GREEN, AMBER, RED, BLUE, YELLOW = "#3ccf7a", "#f5b041", "#ff5252", "#4aa3ff", "#e6d34a"

STYLE = f"""
QMainWindow, QDialog {{ background: {BG}; color: {TEXT}; }}
QWidget {{ color: {TEXT}; font-size: 11pt; }}
QToolBar {{ background: {PANEL}; border: none; spacing: 6px; padding: 4px; }}
QToolButton {{ padding: 6px 8px; border-radius: 4px; }}
QToolButton#lenBtn {{ padding: 6px 6px; font-weight: bold; }}
QToolButton:hover {{ background: #2a313b; }}
QToolButton::menu-indicator {{ image: none; }}
QMenu {{ background: {PANEL}; border: 1px solid #2f3742; }}
QMenu::item {{ padding: 6px 18px; }}
QMenu::item:selected {{ background: #2a313b; }}
QFrame#tile {{ background: {PANEL}; border-radius: 8px; }}
QLabel#tileTitle {{ color: #b4bcc8; font-size: 10pt; font-weight: bold; letter-spacing: 1px; }}
QLabel#tileSub {{ color: {DIM}; font-size: 11pt; }}
QLabel#banner {{ background: {PANEL}; border-radius: 8px; padding: 8px 14px;
                 font-size: 15pt; font-weight: bold; }}
QStatusBar {{ background: {PANEL}; color: {DIM}; }}
QGroupBox {{ border: 1px solid #2f3742; border-radius: 6px; margin-top: 14px; padding-top: 8px; }}
QGroupBox::title {{ subcontrol-origin: margin; left: 10px; color: {DIM}; }}
QSpinBox, QDoubleSpinBox, QComboBox, QPlainTextEdit, QTableWidget {{
    background: #232a33; border: 1px solid #2f3742; border-radius: 4px; padding: 3px; }}
QPushButton {{ background: #2a313b; border: 1px solid #3a4350; border-radius: 4px; padding: 6px 14px; }}
QPushButton:hover {{ background: #343c48; }}
QHeaderView::section {{ background: {PANEL}; color: {DIM}; border: none; padding: 4px; }}
QScrollArea, QScrollArea > QWidget > QWidget {{ background: {BG}; }}
QGroupBox QLabel, QCheckBox {{ color: {TEXT}; }}
"""


def dark_palette() -> QPalette:
    """Dark palette so widgets the stylesheet doesn't cover (scroll areas, popups,
    dialog backgrounds) don't fall back to the desktop's light theme."""
    p = QPalette()
    c = {QPalette.Window: BG, QPalette.Base: "#232a33", QPalette.AlternateBase: PANEL,
         QPalette.WindowText: TEXT, QPalette.Text: TEXT, QPalette.ButtonText: TEXT,
         QPalette.Button: "#2a313b", QPalette.ToolTipBase: PANEL, QPalette.ToolTipText: TEXT,
         QPalette.Highlight: BLUE, QPalette.HighlightedText: "#ffffff",
         QPalette.PlaceholderText: DIM, QPalette.BrightText: RED}
    for role, col in c.items():
        p.setColor(role, QColor(col))
    for role in (QPalette.WindowText, QPalette.Text, QPalette.ButtonText):
        p.setColor(QPalette.Disabled, role, QColor(DIM))
    return p


def fmt_time(s: float | None) -> str:
    if s is None:
        return "--:--"
    s = int(max(0, round(s)))
    h, rem = divmod(s, 3600)
    m, sec = divmod(rem, 60)
    return f"{h}:{m:02d}:{sec:02d}" if h else f"{m}:{sec:02d}"


def grade_color(g: float) -> str:
    if g <= -1:
        return BLUE
    if g < 1.5:
        return GREEN
    if g < 4:
        return YELLOW
    if g < 8:
        return AMBER
    return RED


# --------------------------------------------------------------------------
# Widgets
# --------------------------------------------------------------------------

class Tile(QFrame):
    """A big live value, optionally followed by a smaller grey target.

    aside: "" for none; "/150" style for a single target (baseline-aligned);
    a (high, low) tuple shows a range, one above the other, beside the value.
    """
    ASIDE = 0.5      # aside text height relative to the value

    def __init__(self, title: str, unit: str = ""):
        super().__init__()
        self.setObjectName("tile")
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(14, 8, 14, 10)
        lay.setSpacing(0)
        self.title = QLabel(title.upper() + (f" ({unit})" if unit else ""))
        self.title.setObjectName("tileTitle")
        self.value = QLabel("--")
        self.value.setAlignment(Qt.AlignCenter)
        self.value.setTextFormat(Qt.RichText)
        self.value.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Ignored)
        self.sub = QLabel("")
        self.sub.setObjectName("tileSub")
        self.sub.setAlignment(Qt.AlignCenter)
        lay.addWidget(self.title)
        lay.addWidget(self.value, 1)
        lay.addWidget(self.sub)
        self._key = None
        self._text, self._aside, self._color, self._px = "--", "", TEXT, 40

    def set(self, value: str, sub: str = "", color: str = TEXT, aside: str | tuple = ""):
        key = (value, aside, color)
        if key != self._key:
            self._key = key
            self._text, self._aside, self._color = value, aside, color
            self._fit()
        if self.sub.text() != sub:
            self.sub.setText(sub)

    def _fit(self):
        h, w = self.value.height(), self.value.width()
        n = max(3, len(self._text or ""))
        if isinstance(self._aside, tuple):
            n += 0.6 + self.ASIDE * max(len(x) for x in self._aside)
        elif self._aside:
            n += self.ASIDE * len(self._aside)
        hmax = h * (0.72 if isinstance(self._aside, tuple) else 0.85)   # range needs 2 lines
        self._px = int(max(14, min(hmax, w / (n * 0.62))))
        self._render()

    def _render(self):
        # font sizes must be inline: the app stylesheet overrides setFont()
        px = self._px
        small = max(9, int(px * (0.45 if isinstance(self._aside, tuple) else self.ASIDE)))
        main = (f'<span style="color:{self._color}; font-weight:bold; font-size:{px}px">'
                f'{self._text}</span>')
        if isinstance(self._aside, tuple):
            hi, lo = self._aside
            cell = f'style="color:{DIM}; font-weight:bold; font-size:{small}px; line-height:100%"'
            html = (f'<table cellspacing="0" cellpadding="0" align="center"><tr>'
                    f'<td valign="middle">{main}</td><td width="{int(px * 0.35)}"></td>'
                    f'<td valign="middle"><div {cell}>{hi}</div><div {cell}>{lo}</div></td>'
                    f'</tr></table>')
        elif self._aside:
            html = (main + f'<span style="color:{DIM}; font-weight:bold; font-size:{small}px">'
                    f'{self._aside}</span>')
        else:
            html = main
        self.value.setText(html)

    def resizeEvent(self, e):
        super().resizeEvent(e)
        QTimer.singleShot(0, self._fit)


class CourseChart(pg.PlotWidget):
    def __init__(self):
        super().__init__()
        self.setMenuEnabled(False)
        self.setMouseEnabled(False, False)
        self.hideButtons()
        self.showGrid(x=True, y=True, alpha=0.12)
        self._xs = np.array([0.0])
        self._ys = np.array([0.0])

    def draw(self, course: Course):
        self.clear()
        xs, ys, bounds = course.profile()
        self._xs, self._ys = np.array(xs), np.array(ys)
        erg = course.kind == "steptest"
        lo = 0.0 if erg else float(min(ys)) - max(5.0, 0.15 * (max(ys) - min(ys) + 1))
        if erg:
            self.addItem(pg.PlotDataItem(xs, ys, pen=pg.mkPen(AMBER, width=2),
                                         fillLevel=0, brush=QColor(245, 176, 65, 90)))
            self.setLabel("left", "target power", units="W")
        else:
            for i, sg in enumerate(course.segments):
                c = QColor(grade_color(sg.grade))
                fill = QColor(c)
                fill.setAlpha(150)
                self.addItem(pg.PlotDataItem(
                    [bounds[i], bounds[i + 1]], [ys[i], ys[i + 1]],
                    pen=pg.mkPen(c, width=2), fillLevel=lo, brush=fill))
            self.setLabel("left", "height", units="m")
        self.setLabel("bottom", "minutes" if course.basis == "time" else "km")
        self.done = pg.LinearRegionItem((0, 0), movable=False,
                                        brush=QColor(0, 0, 0, 120), pen=pg.mkPen(None))
        self.addItem(self.done)
        self.line = pg.InfiniteLine(0, angle=90, pen=pg.mkPen("w", width=2))
        self.addItem(self.line)
        self.dot = pg.ScatterPlotItem(size=14, brush=pg.mkBrush("w"), pen=pg.mkPen(BG, width=2))
        self.addItem(self.dot)
        self.setXRange(0, xs[-1] if xs else 1, padding=0.01)
        self.setYRange(lo, max(ys) + (10 if erg else 0.1 * (max(ys) - lo) + 2), padding=0)

    def set_position(self, x: float):
        self.done.setRegion((0, x))
        self.line.setValue(x)
        y = float(np.interp(x, self._xs, self._ys)) if len(self._xs) > 1 else 0.0
        self.dot.setData([x], [y])


class HistoryChart(pg.GraphicsLayoutWidget):
    def __init__(self, settings: Settings):
        super().__init__()
        self.s = settings
        self.hr = self.addPlot(row=0, col=0)
        self.pw = self.addPlot(row=1, col=0)
        for p in (self.hr, self.pw):
            p.setMenuEnabled(False)
            p.setMouseEnabled(False, False)
            p.hideButtons()
            p.showGrid(x=True, y=True, alpha=0.12)
        self.pw.setXLink(self.hr)
        self.hr.setLabel("left", "HR")
        self.pw.setLabel("left", "W")
        self.pw.setLabel("bottom", "minutes")
        self.ci.layout.setRowStretchFactor(0, 3)
        self.ci.layout.setRowStretchFactor(1, 2)

    def reset(self, course: Course):
        s = self.s
        self.hr.clear()
        self.pw.clear()
        self.hr.addItem(pg.LinearRegionItem((s.hr_low, s.hr_high), orientation="horizontal",
                                            movable=False, brush=QColor(60, 207, 122, 40),
                                            pen=pg.mkPen(None)))
        self.hr.addItem(pg.InfiniteLine(s.hr_max, angle=0,
                                        pen=pg.mkPen(RED, width=1, style=Qt.DashLine)))
        if course.predicted_hr:
            x = np.arange(len(course.predicted_hr)) / 60.0
            self.hr.plot(x, course.predicted_hr, pen=pg.mkPen(DIM, width=1, style=Qt.DotLine))
        # planned power
        t, xs, ys = 0.0, [], []
        for sg in course.segments:
            w = sg.erg_watts if sg.is_erg else sg.expected_power
            if w is not None and course.basis == "time":
                xs += [t / 60, (t + sg.duration_s) / 60]
                ys += [w, w]
            t += sg.duration_s
        if xs:
            self.pw.plot(xs, ys, pen=pg.mkPen(DIM, width=1, style=Qt.DotLine))
        self.hr_curve = self.hr.plot([], [], pen=pg.mkPen(RED, width=2))
        self.tg_curve = self.pw.plot([], [], pen=pg.mkPen(GREEN, width=1.5, style=Qt.DashLine))
        self.pw_curve = self.pw.plot([], [], pen=pg.mkPen(AMBER, width=1.5))
        self.hr.setYRange(min(90, s.hr_low - 40), s.hr_max + 10, padding=0)
        span = course.total / 60 if course.basis == "time" else max(10, s.session_minutes)
        self.hr.setXRange(0, span, padding=0.01)

    def update_data(self, samples: list[dict]):
        if not samples:
            return
        t = np.array([x["t"] for x in samples]) / 60.0
        hr = np.array([np.nan if x["hr"] is None else x["hr"] for x in samples], float)
        pw = np.array([np.nan if x["power"] is None else x["power"] for x in samples], float)
        self.hr_curve.setData(t, hr, connect="finite")
        self.pw_curve.setData(t, pw, connect="finite")
        tg = np.array([np.nan if x.get("target_w") is None else x["target_w"] for x in samples], float)
        self.tg_curve.setData(t, tg, connect="finite")
        if t[-1] > self.hr.viewRange()[0][1]:
            self.hr.setXRange(0, t[-1] * 1.1, padding=0)


# --------------------------------------------------------------------------
# Dialogs
# --------------------------------------------------------------------------

class SettingsDialog(QDialog):
    def __init__(self, settings: Settings, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Settings")
        self.resize(640, 760)
        self.s = settings.copy()
        self.editors = {}
        groups: dict[str, QFormLayout] = {}
        inner = QWidget()
        vl = QVBoxLayout(inner)
        for f in fields(Settings):
            md = f.metadata
            if md.get("hidden"):
                continue
            g = md["group"]
            if g not in groups:
                box = QGroupBox(g.replace("&", "&&"))
                groups[g] = QFormLayout(box)
                vl.addWidget(box)
            val = getattr(self.s, f.name)
            if md.get("choices"):
                w = QComboBox()
                w.addItems(md["choices"])
                w.setCurrentText(val)
            elif isinstance(val, bool):
                w = QCheckBox()
                w.setChecked(val)
            elif isinstance(val, int):
                w = QSpinBox()
                w.setRange(int(md["lo"]), int(md["hi"]))
                w.setSingleStep(int(md["step"] or 1))
                w.setValue(val)
                if md["unit"]:
                    w.setSuffix(" " + md["unit"])
            else:
                w = QDoubleSpinBox()
                step = md["step"] or 0.1
                dec = max(0, len(f"{step}".rstrip("0").split(".")[-1])) if "." in f"{step}" else 0
                w.setDecimals(dec)
                w.setRange(md["lo"], md["hi"])
                w.setSingleStep(step)
                w.setValue(val)
                if md["unit"]:
                    w.setSuffix(" " + md["unit"])
            groups[g].addRow(md["label"], w)
            self.editors[f.name] = w
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setWidget(inner)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        scroll.setMinimumWidth(inner.sizeHint().width()
                               + scroll.verticalScrollBar().sizeHint().width() + 4)
        bb = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        bb.accepted.connect(self._accept)
        bb.rejected.connect(self.reject)
        lay = QVBoxLayout(self)
        lay.addWidget(scroll)
        lay.addWidget(bb)

    def _accept(self):
        for name, w in self.editors.items():
            if isinstance(w, QComboBox):
                v = w.currentText()
            elif isinstance(w, QCheckBox):
                v = w.isChecked()
            else:
                v = w.value()
            setattr(self.s, name, v)
        s = self.s
        problems = []
        if not s.hr_low < s.hr_high < s.hr_max:
            problems.append("Heart rate: zone low < zone high < never-exceed.")
        if not s.cadence_excursion_low <= s.cadence_low < s.cadence_high <= s.cadence_excursion_high:
            problems.append("Cadence: excursion low ≤ comfortable low < comfortable high ≤ excursion high.")
        if s.warmup_minutes + s.cooldown_minutes >= s.session_minutes:
            problems.append("Warm-up + cool-down must be shorter than the session.")
        if problems:
            QMessageBox.warning(self, "Settings", "\n".join(problems))
            return
        self.accept()


class DevicesDialog(QDialog):
    ROLES = [("hr", "Heart rate strap"), ("trainer", "Trainer"),
             ("cadence", "Cadence sensor (optional)")]

    def __init__(self, settings: Settings, hub: DeviceHub, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Devices")
        self.resize(620, 520)
        self.s, self.hub = settings.copy(), hub
        lay = QVBoxLayout(self)
        form = QFormLayout()
        self.combos = {}
        for role, label in self.ROLES:
            cb = QComboBox()
            cb.addItem("(none)", "")
            addr = getattr(self.s, f"{role}_device")
            if addr:
                cb.addItem(f"{getattr(self.s, f'{role}_device_name') or addr}  [{addr}]", addr)
                cb.setCurrentIndex(1)
            status = QLabel(hub.telemetry.status.get(role, ""))
            status.setStyleSheet(f"color: {DIM}")
            row = QHBoxLayout()
            row.addWidget(cb, 1)
            row.addWidget(status)
            form.addRow(label, row)
            self.combos[role] = cb
        lay.addLayout(form)
        self.sim = QCheckBox("Use simulated devices instead of Bluetooth")
        self.sim.setChecked(self.s.use_simulator)
        lay.addWidget(self.sim)
        hb = QHBoxLayout()
        self.scan_btn = QPushButton("Scan for devices (8 s)")
        self.scan_btn.clicked.connect(self._scan)
        hb.addWidget(self.scan_btn)
        self.scan_status = QLabel("Wake the devices first: put the strap on, spin the pedals.")
        self.scan_status.setStyleSheet(f"color: {DIM}")
        hb.addWidget(self.scan_status, 1)
        lay.addLayout(hb)
        lay.addWidget(QLabel("Log"))
        self.log = QPlainTextEdit()
        self.log.setReadOnly(True)
        self.log.setPlainText("\n".join(hub.telemetry.messages))
        lay.addWidget(self.log, 1)
        bb = QDialogButtonBox(QDialogButtonBox.Save | QDialogButtonBox.Cancel)
        bb.button(QDialogButtonBox.Save).setText("Save && reconnect")
        bb.accepted.connect(self._accept)
        bb.rejected.connect(self.reject)
        lay.addWidget(bb)
        self._fut = None
        self._poll = QTimer(self, interval=250, timeout=self._check_scan)

    def _scan(self):
        self.scan_btn.setEnabled(False)
        self.scan_status.setText("Scanning…")
        self._fut = self.hub.scan() if isinstance(self.hub, BleHub) else scan_in_thread()
        self._poll.start()

    def _check_scan(self):
        if not self._fut.done():
            return
        self._poll.stop()
        self.scan_btn.setEnabled(True)
        try:
            found = self._fut.result()
        except Exception as e:                           # noqa: BLE001
            self.scan_status.setText(f"Scan failed: {e}")
            return
        self.scan_status.setText(f"Found {len(found)} device(s).")
        for role, cb in self.combos.items():
            current = cb.currentData()
            for d in found:
                if role in d["kinds"] and cb.findData(d["address"]) < 0:
                    cb.addItem(f"{d['name']}  [{d['address']}]  {d['rssi']} dBm", d["address"])
            if not current:
                for i in range(1, cb.count()):
                    cb.setCurrentIndex(i)
                    break

    def _accept(self):
        for role, cb in self.combos.items():
            addr = cb.currentData() or ""
            name = cb.currentText().split("  [")[0] if addr else ""
            setattr(self.s, f"{role}_device", addr)
            setattr(self.s, f"{role}_device_name", name)
        self.s.use_simulator = self.sim.isChecked()
        self.accept()


class HistoryDialog(QDialog):
    def __init__(self, profile: RiderProfile, settings: Settings, parent=None):
        super().__init__(parent)
        self.setWindowTitle("History & rider profile")
        self.resize(900, 640)
        lay = QVBoxLayout(self)
        s = settings
        if profile.hr_model:
            m = profile.model
            txt = (f"<b>Rider profile</b> ({profile.sessions} adaptive/GPX sessions)<br>"
                   f"Power at {s.hr_low} bpm: <b>{m.power_for(s.hr_low, 20):.0f} W</b> · "
                   f"{s.hr_high} bpm: <b>{m.power_for(s.hr_high, 20):.0f} W</b> · "
                   f"{s.hr_max} bpm: <b>{m.power_for(s.hr_max, 20):.0f} W</b> (after 20 min)<br>"
                   f"HR response: {m.a:.0f} + {m.b:.2f}·W + {m.c:.2f}/min drift, lag {m.tau:.0f} s<br>"
                   f"You ride ~{profile.flat_power or 0:.0f} W on the flat, "
                   f"+{profile.watts_per_grade or 0:.0f} W per % of slope; "
                   f"steepest climb at comfortable cadence: {profile.max_grade_ok:.0f}%")
        else:
            txt = "<b>No rider profile yet</b>: do the step test first."
        lbl = QLabel(txt)
        lbl.setWordWrap(True)
        lay.addWidget(lbl)

        hist = [h for h in profile.history if f"p{s.hr_high}" in h]
        if len(hist) >= 2:
            pw = pg.PlotWidget()
            pw.setMaximumHeight(200)
            pw.setMenuEnabled(False)
            pw.setLabel("left", "W")
            pw.setLabel("bottom", "session")
            pw.addLegend()
            x = list(range(1, len(hist) + 1))
            pw.plot(x, [h[f"p{s.hr_low}"] for h in hist], pen=pg.mkPen(GREEN, width=2),
                    symbol="o", name=f"power at {s.hr_low} bpm")
            pw.plot(x, [h[f"p{s.hr_high}"] for h in hist], pen=pg.mkPen(AMBER, width=2),
                    symbol="o", name=f"power at {s.hr_high} bpm")
            lay.addWidget(pw)

        sessions = storage.list_sessions()
        cols = ["Date", "Session", "Time", "km", "Avg HR", "Max HR", "In zone",
                "Avg W", "kcal", "Ended"]
        tbl = QTableWidget(len(sessions), len(cols))
        tbl.setHorizontalHeaderLabels(cols)
        tbl.verticalHeader().setVisible(False)
        tbl.setEditTriggers(QTableWidget.NoEditTriggers)
        tbl.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeToContents)
        tbl.horizontalHeader().setStretchLastSection(True)
        for r, d in enumerate(sessions):
            sm, an = d.get("summary", {}), d.get("analysis", {})
            vals = [sm.get("started"), sm.get("name"), fmt_time(sm.get("duration_s")),
                    sm.get("distance_km"), sm.get("avg_hr"), sm.get("max_hr"),
                    f"{an['in_zone_pct']}%" if an.get("in_zone_pct") is not None else "",
                    sm.get("avg_power"), sm.get("kcal"), sm.get("reason")]
            for c, v in enumerate(vals):
                tbl.setItem(r, c, QTableWidgetItem("" if v is None else str(v)))
        lay.addWidget(tbl, 1)
        folder = QLabel(f"Session files: {storage.sessions_dir()}")
        folder.setStyleSheet(f"color: {DIM}")
        folder.setTextInteractionFlags(Qt.TextSelectableByMouse)
        lay.addWidget(folder)
        bb = QDialogButtonBox(QDialogButtonBox.Close)
        bb.rejected.connect(self.reject)
        lay.addWidget(bb)


# --------------------------------------------------------------------------
# Main window
# --------------------------------------------------------------------------

class MainWindow(QMainWindow):
    def __init__(self, settings: Settings, force_sim: bool, speed: float):
        super().__init__()
        self.s = settings
        self.force_sim = force_sim
        self._inhibitor = SleepInhibitor()
        self.speed = speed
        self.profile = RiderProfile.load()
        self.hub: DeviceHub = self._make_hub()
        self.hub.start()
        self.engine: SessionEngine | None = None
        self._handled_finish = False
        self._power_avg = collections.deque(maxlen=15)
        self._last = time.monotonic()
        self._last_chart = 0.0

        self.setWindowTitle("KICKR Trainer")
        self.resize(1280, 860)
        self._build_ui()
        self._build_shortcuts()
        if self.profile.step_test_done:
            self.new_adaptive(confirm=False)
        else:
            self.load_course(step_test(self.s))
        self.timer = QTimer(self, interval=200, timeout=self._tick)
        self.timer.start()

    # -- construction ------------------------------------------------------
    def _make_hub(self) -> DeviceHub:
        if self.force_sim or self.s.use_simulator:
            return SimHub(self.s)
        return BleHub(self.s)

    def _build_ui(self):
        tb = QToolBar()
        tb.setMovable(False)
        tb.setFocusPolicy(Qt.NoFocus)
        self.addToolBar(tb)

        def act(text, slot, tip=""):
            a = QAction(text, self)
            a.triggered.connect(slot)
            if tip:
                a.setToolTip(tip)
            tb.addAction(a)
            return a
        act("Adaptive session", self.new_adaptive, "Plan the next session from what has been learned")
        # session length, adjustable before an adaptive session starts
        lw = QWidget()
        lh = QHBoxLayout(lw)
        lh.setContentsMargins(4, 0, 4, 0)
        lh.setSpacing(2)
        self.len_minus, self.len_plus = QToolButton(), QToolButton()
        self.len_minus.setText("−")
        self.len_plus.setText("+")
        self.len_minus.setObjectName("lenBtn")
        self.len_plus.setObjectName("lenBtn")
        self.len_label = QLabel()
        self.len_label.setAlignment(Qt.AlignCenter)
        self.len_label.setMinimumWidth(56)
        self.len_label.setStyleSheet("font-weight: bold;")
        self.len_minus.clicked.connect(lambda: self.change_length(-5))
        self.len_plus.clicked.connect(lambda: self.change_length(5))
        for wdg in (self.len_minus, self.len_label, self.len_plus):
            lh.addWidget(wdg)
        lw.setToolTip("Session length, including warm-up and cool-down  [ and ] keys")
        self.len_act = tb.addWidget(lw)
        self._len_state = None
        act("Step test", self.new_step_test, "Measure your heart-rate response (do this first)")
        gpx = QToolButton()
        gpx.setText("GPX course ▾")
        gpx.setPopupMode(QToolButton.InstantPopup)
        gm = QMenu(gpx)
        gm.addAction("Open GPX file…", self.open_gpx)
        gm.addAction("GPX from URL…", self.gpx_url)
        gpx.setMenu(gm)
        tb.addWidget(gpx)
        tb.addSeparator()
        self.start_act = act("▶ Start  [Space]", self.toggle)
        act("■ Finish  [Esc]", self.finish)
        tb.addSeparator()
        act("Devices", self.devices)
        act("Settings", self.settings_dialog)
        act("History", self.history)
        act("Full screen  [F11]", self.toggle_fullscreen)
        for w in tb.findChildren(QWidget):
            w.setFocusPolicy(Qt.NoFocus)

        central = QWidget()
        self.setCentralWidget(central)
        v = QVBoxLayout(central)
        v.setContentsMargins(10, 10, 10, 10)
        v.setSpacing(8)
        self.banner = QLabel("")
        self.banner.setObjectName("banner")
        v.addWidget(self.banner)

        grid = QGridLayout()
        grid.setSpacing(8)
        self.t_hr = Tile("Heart rate", "BPM")
        self.t_pw = Tile("Power", "W")
        self.t_cad = Tile("Cadence", "RPM")
        self.t_slope, self.t_next = Tile("Slope", "%"), Tile("Next change")
        self.t_left, self.t_kcal = Tile("Time remaining"), Tile("Calories", "kcal")
        self.t_speed = Tile("Speed", "km/h")
        for i, t in enumerate((self.t_hr, self.t_pw, self.t_cad)):
            grid.addWidget(t, 0, i * 20, 1, 20)
        for i, t in enumerate((self.t_slope, self.t_next, self.t_speed, self.t_left, self.t_kcal)):
            grid.addWidget(t, 1, i * 12, 1, 12)
        grid.setRowStretch(0, 3)
        grid.setRowStretch(1, 2)
        gw = QWidget()
        gw.setLayout(grid)
        v.addWidget(gw, 5)

        self.course_chart = CourseChart()
        v.addWidget(self.course_chart, 3)
        self.history_chart = HistoryChart(self.s)
        v.addWidget(self.history_chart, 3)
        self.status = self.statusBar()

    def _build_shortcuts(self):
        for key, slot in ((Qt.Key_Space, self.toggle), (Qt.Key_Escape, self.finish),
                          (Qt.Key_F11, self.toggle_fullscreen),
                          (Qt.Key_Plus, lambda: self.nudge(0.5)),
                          (Qt.Key_Equal, lambda: self.nudge(0.5)),
                          (Qt.Key_Minus, lambda: self.nudge(-0.5))):
            QShortcut(QKeySequence(key), self, activated=slot)
        QShortcut(QKeySequence("Ctrl+Q"), self, activated=self.close)
        QShortcut(QKeySequence(Qt.Key_BracketLeft), self, activated=lambda: self.change_length(-5))
        QShortcut(QKeySequence(Qt.Key_BracketRight), self, activated=lambda: self.change_length(5))

    # -- sessions ------------------------------------------------------------
    def _busy(self) -> bool:
        return self.engine is not None and self.engine.state in (
            SessionEngine.RUNNING, SessionEngine.PAUSED)

    def _confirm_replace(self) -> bool:
        if not self._busy():
            return True
        r = QMessageBox.question(self, "Session in progress",
                                 "End the current session (it will be saved) and load a new one?")
        if r != QMessageBox.Yes:
            return False
        self.engine.stop("replaced by a new session")
        self._on_finished()
        return True

    def recovery_watts(self) -> float:
        fp = self.profile.flat_power or 120
        return max(50.0, min(120.0, 0.5 * fp))

    def load_course(self, course: Course):
        self.engine = SessionEngine(self.hub, self.s, course, self.recovery_watts(),
                                    profile=self.profile)
        self._handled_finish = False
        self.course_chart.draw(course)
        self.history_chart.reset(course)
        self.course_chart.set_position(0)
        mins = course.total / 60 if course.basis == "time" else None
        what = f"{mins:.0f} min" if mins else f"{course.total / 1000:.1f} km"
        self.status.showMessage(f"Loaded: {course.name} ({what})", 8000)

    def new_adaptive(self, confirm=True):
        if confirm and not self._confirm_replace():
            return
        if not self.profile.step_test_done and confirm:
            r = QMessageBox.question(
                self, "No step test yet",
                "The adaptive planner hasn't measured you yet, so it will use cautious "
                "defaults (and the heart-rate governor).\n\nDo the step test instead?")
            if r == QMessageBox.Yes:
                self.load_course(step_test(self.s))
                return
        self.load_course(plan_session(self.profile, self.s, seed=int(time.time())))

    def _length_editable(self) -> bool:
        e = self.engine
        return bool(e and e.course.kind == "adaptive" and e.state == SessionEngine.IDLE)

    def change_length(self, delta: int):
        """Change the session length and replan, before an adaptive session starts."""
        if not self._length_editable():
            return
        s = self.s
        lo = s.warmup_minutes + s.cooldown_minutes + 10
        new = max(lo, min(180, s.session_minutes + delta))
        if new == s.session_minutes:
            return
        s.session_minutes = new
        s.save()
        self.load_course(plan_session(self.profile, s, seed=int(time.time())))

    def _update_length_control(self):
        e = self.engine
        state = (bool(e and e.course.kind == "adaptive"), self._length_editable(),
                 self.s.session_minutes)
        if state == self._len_state:
            return
        self._len_state = state
        visible, editable, mins = state
        self.len_act.setVisible(visible)
        self.len_label.setText(f"{mins} min")
        lo = self.s.warmup_minutes + self.s.cooldown_minutes + 10
        self.len_minus.setEnabled(editable and mins > lo)
        self.len_plus.setEnabled(editable and mins < 180)
        self.len_label.setEnabled(editable)

    def new_step_test(self):
        if self._confirm_replace():
            self.load_course(step_test(self.s))

    def open_gpx(self):
        if not self._confirm_replace():
            return
        path, _ = QFileDialog.getOpenFileName(self, "Open GPX course", str(Path.home()),
                                              "GPX files (*.gpx);;All files (*)")
        if path:
            self._load_gpx(Path(path).read_bytes(), Path(path).name)

    def gpx_url(self):
        if not self._confirm_replace():
            return
        url, ok = QInputDialog.getText(
            self, "GPX from URL",
            "Direct link to a .gpx file (with elevation data).\n"
            "Routes exported from RideWithGPS, Komoot, Strava, cycling.waymarkedtrails.org, "
            "or event/sportive websites all work.", text="https://")
        if not ok or not url.strip() or url.strip() == "https://":
            return
        QApplication.setOverrideCursor(Qt.WaitCursor)
        try:
            data = fetch_url(url.strip())
        except Exception as e:                           # noqa: BLE001
            QApplication.restoreOverrideCursor()
            QMessageBox.warning(self, "Download failed", str(e))
            return
        QApplication.restoreOverrideCursor()
        self._load_gpx(data, url.strip().rsplit("/", 1)[-1] or "course.gpx")

    def _load_gpx(self, data: bytes, name: str):
        try:
            course = parse_gpx(data, name, self.s)
        except Exception as e:                           # noqa: BLE001
            QMessageBox.warning(self, "Could not read GPX", str(e))
            return
        self.load_course(course)

    # -- controls ------------------------------------------------------------
    def toggle(self):
        if not self.engine:
            return
        if self.engine.state == SessionEngine.FINISHED:
            return
        self.engine.toggle()

    def finish(self):
        if not self._busy():
            return
        was_running = self.engine.state == SessionEngine.RUNNING
        self.engine.pause()
        q = ("End the step test now? (Giving up is fine: the data so far is still used.)"
             if self.engine.is_test else "Finish this session now? It will be saved and learned from.")
        if QMessageBox.question(self, "Finish", q) == QMessageBox.Yes:
            self.engine.stop("stopped by rider")
        elif was_running:
            self.engine.start()

    def nudge(self, d: float):
        if self.engine and not self.engine.is_test:
            self.engine.nudge(d)

    def changeEvent(self, e):
        super().changeEvent(e)
        if e.type() == e.Type.WindowStateChange:
            self._inhibitor.set(bool(self.windowState() & (Qt.WindowFullScreen | Qt.WindowMaximized)))

    def toggle_fullscreen(self):
        self.showNormal() if self.isFullScreen() else self.showFullScreen()

    # -- dialogs -------------------------------------------------------------
    def settings_dialog(self):
        dlg = SettingsDialog(self.s, self)
        if dlg.exec() != QDialog.Accepted:
            return
        old = self.s.copy()
        for f in fields(Settings):
            setattr(self.s, f.name, getattr(dlg.s, f.name))
        self.s.save()
        if (self._length_editable() and (old.session_minutes, old.warmup_minutes, old.cooldown_minutes)
                != (self.s.session_minutes, self.s.warmup_minutes, self.s.cooldown_minutes)):
            self.load_course(plan_session(self.profile, self.s, seed=int(time.time())))
        if ((old.use_simulator, old.control_protocol, old.resistance_control)
                != (self.s.use_simulator, self.s.control_protocol, self.s.resistance_control)):
            self._restart_hub()
        if self.engine and self.engine.state == SessionEngine.IDLE:
            self.history_chart.reset(self.engine.course)

    def devices(self):
        dlg = DevicesDialog(self.s, self.hub, self)
        if dlg.exec() != QDialog.Accepted:
            return
        for f in fields(Settings):
            if f.name.endswith(("_device", "_device_name")) or f.name == "use_simulator":
                setattr(self.s, f.name, getattr(dlg.s, f.name))
        self.s.save()
        self._restart_hub()

    def _restart_hub(self):
        if self._busy():
            QMessageBox.information(self, "Devices",
                                    "Device changes will apply after this session.")
            return
        self.hub.stop()
        self.hub = self._make_hub()
        self.hub.start()
        if self.engine:
            self.engine.hub = self.hub

    def history(self):
        HistoryDialog(self.profile, self.s, self).exec()

    # -- finishing -----------------------------------------------------------
    def _on_finished(self):
        if self._handled_finish or not self.engine:
            return
        self._handled_finish = True
        e = self.engine
        summary = e.summary()
        analysis: dict = {}
        learned = e.elapsed >= 300
        try:
            if learned:
                if e.is_test:
                    analysis = analyse_step_test(self.profile, e.samples, self.s, e.finish_reason)
                else:
                    analysis = analyse_ride(self.profile, e.samples, e.course, self.s)
                self.profile.save()
        except Exception:                                # noqa: BLE001
            log.exception("analysis failed")
            analysis = {"error": traceback.format_exc(limit=2)}
        path = storage.save_session(summary, e.samples, e.course.to_dict(), analysis)
        log.info("saved %s", path)

        lines = [f"<b>{summary['name']}</b>: {summary['reason']}",
                 f"Time {fmt_time(summary['duration_s'])} · {summary['distance_km']} km · "
                 f"{summary['kcal']} kcal",
                 f"Heart rate avg {summary['avg_hr']} / max {summary['max_hr']} bpm · "
                 f"power avg {summary['avg_power']} W"]
        if "in_zone_pct" in analysis:
            lines.append(f"Main section: {analysis['in_zone_pct']}% in zone, "
                         f"{analysis['above_zone_pct']}% above, {analysis['below_zone_pct']}% below")
        if e.is_test and f"p{self.s.hr_low}" in analysis:
            a = analysis
            lines.append(f"Estimated power at {self.s.hr_low} bpm: <b>{a[f'p{self.s.hr_low}']:.0f} W</b>, "
                         f"at {self.s.hr_high} bpm: <b>{a[f'p{self.s.hr_high}']:.0f} W</b>, "
                         f"at {self.s.hr_max} bpm: {a[f'p{self.s.hr_max}']:.0f} W")
        if analysis.get("note"):
            lines.append(analysis["note"])
        if not learned:
            lines.append("Session shorter than 5 minutes: saved, but not used for learning.")
        if summary.get("on_target_pct") is not None:
            lines.append(f"Within ±10% of target power: {summary['on_target_pct']:.0f}% of the time")
        if summary["cadence_alerts"]:
            lines.append(f"Cadence alerts: {summary['cadence_alerts']}")
        if summary["hr_overrides"]:
            lines.append(f"Heart-rate limit interventions: {summary['hr_overrides']}")
        nxt = self.profile.step_test_done
        if nxt:
            lines.append("<br>The next adaptive session has been planned from this data.")
        QMessageBox.information(self, "Session finished", "<br>".join(lines))
        if nxt:
            self.load_course(plan_session(self.profile, self.s, seed=int(time.time())))

    # -- tick ------------------------------------------------------------------
    def _tick(self):
        now = time.monotonic()
        dt = (now - self._last) * self.speed
        self._last = now
        try:
            self.hub.tick(dt)
            if self.engine:
                self.engine.tick(dt)
            self._update_view()
            if self.engine and self.engine.state == SessionEngine.FINISHED:
                if not self._handled_finish:
                    QTimer.singleShot(0, self._on_finished)
        except Exception:                                # noqa: BLE001
            log.exception("tick failed")

    def _update_view(self):
        s, e = self.s, self.engine
        snap = self.hub.snapshot()
        hr, pw, cad = snap.get("hr"), snap.get("power"), snap.get("cadence")
        v = e.view() if e else {}
        running = e and e.state == SessionEngine.RUNNING
        self._update_length_control()

        # heart rate
        if hr is None:
            self.t_hr.set("--", "no signal" if s.hr_device or self.hub.simulated
                          else "no strap configured: Devices…", DIM,
                          (str(s.hr_high), str(s.hr_low)))
        else:
            col = (BLUE if hr < s.hr_low else GREEN if hr <= s.hr_high
                   else AMBER if hr < s.hr_max - 3 else RED)
            self.t_hr.set(f"{hr}", f"limit {s.hr_max}", col, (str(s.hr_high), str(s.hr_low)))

        # power (3 s average for readability)
        if pw is not None:
            self._power_avg.append(pw)
        avg3 = sum(self._power_avg) / len(self._power_avg) if self._power_avg else None
        tw = v.get("target_w")
        col = TEXT if pw is not None else DIM
        aside = ""
        if tw is None:
            sub = "no target yet: do the step test"
        else:
            aside = f"/{tw:.0f}"
            parts = ["ERG"] if v.get("erg") is not None and v.get("ctrl") != "manual" else []
            if avg3 is not None and running:
                diff = avg3 - tw
                ok = abs(diff) <= 0.10 * max(tw, 1)
                col = GREEN if ok else AMBER
                parts.append("✓" if ok else f"{diff:+.0f} W")
            if v.get("on_target_pct") is not None:
                parts.append(f"on target {v['on_target_pct']:.0f}%")
            sub = " · ".join(parts)
        self.t_pw.set("--" if pw is None else f"{avg3:.0f}", sub, col, aside)

        # cadence
        cs = v.get("cadence_state", "none")
        col = {"ok": GREEN, "excursion": AMBER, "alert": RED}.get(cs, TEXT)
        sub = v.get("cadence_msg") or ""
        seg = v.get("seg")
        aside = (str(s.cadence_high), str(s.cadence_low))
        if e and e.is_test and seg is not None and seg.target_cadence:
            aside = f"/{seg.target_cadence:.0f}"
        self.t_cad.set("--" if cad is None else f"{cad:.0f}", sub,
                       col if cad is not None else DIM, aside)

        if not e:
            return
        nxt = v["next"]
        # slope
        if e.is_test:
            if v["ctrl"] == "manual":
                self.t_slope.set("SET", "set resistance to the target power", AMBER)
            else:
                self.t_slope.set("ERG", "trainer holds the target power", AMBER)
        else:
            g = v["grade"] if running or e.state != SessionEngine.IDLE else seg.grade
            extra = []
            if v["override"]:
                extra.append("HR limit: easy spin")
            elif v["gov_adj"] < -0.2:
                extra.append(f"eased {v['gov_adj']:+.1f}% for HR")
            elif v["gov_adj"] > 0.2:
                extra.append(f"boosted {v['gov_adj']:+.1f}%")
            if v["manual"]:
                extra.append(f"manual {v['manual']:+.1f}%")
            if v["ctrl"] == "erg":
                extra.append("trainer in ERG")
            elif v["ctrl"] == "manual":
                extra.append("virtual")
            label = seg.label or ""
            self.t_slope.set(f"{g:+.1f}", " · ".join([label] + extra), grade_color(g))

        # next change
        if nxt is None:
            sub = "finish"
        elif e.is_test:
            sub = f"→ {nxt.erg_watts:.0f} W · {nxt.target_cadence:.0f} rpm"
        else:
            sub = f"→ {nxt.grade:+.1f}% {nxt.label}"
        if v["seg_remaining_m"] is not None:
            sub += f" · in {v['seg_remaining_m']:.0f} m"
        self.t_next.set(fmt_time(v["seg_remaining_s"]), sub)

        # time remaining / calories
        est = "≈ " if e.course.basis == "distance" else ""
        self.t_left.set(est + fmt_time(v["remaining_s"]),
                        f"elapsed {fmt_time(v['elapsed_s'])} · {v['distance_km']:.1f} km")
        self.t_kcal.set(f"{v['kcal']:.0f}", f"{v['kj']:.0f} kJ of work")
        tk = v.get("target_kmh")
        sp_col, sp_aside = TEXT, ""
        if tk is not None:
            sp_aside = f"/{tk:.1f}"
            if running and v["elapsed_s"] > 10:
                sp_col = GREEN if abs(v["speed_kmh"] - tk) <= 0.07 * max(tk, 1) else AMBER
        self.t_speed.set(f"{v['speed_kmh']:.1f}", "", sp_col, sp_aside)

        # banner
        st = e.state
        if st == SessionEngine.IDLE:
            b, col = f"{e.course.name}: press Space to start", TEXT
        elif st == SessionEngine.PAUSED:
            b, col = "Paused: Space to resume, Esc to finish", AMBER
        elif st == SessionEngine.FINISHED:
            b, col = f"Finished: {e.finish_reason}", DIM
        elif v["override"]:
            b, col = f"HEART RATE LIMIT: easy spin until HR is below {s.hr_high - 2}", RED
            if v["ctrl"] == "manual":
                b += " · turn the resistance right down"
        elif v["auto_paused"]:
            b, col = "Auto-paused: start pedalling to continue", AMBER
        elif v["cadence_msg"] and cs == "alert":
            b, col = v["cadence_msg"], RED
        elif v["cue"]:
            way, diff = v["cue"]
            b = (f"Turn the resistance {way.upper()}: {abs(diff):.0f} W "
                 f"{'below' if way == 'up' else 'above'} target")
            col = AMBER
        else:
            b = f"{e.course.name} · {seg.label}"
            if e.is_test:
                b += f" · {seg.erg_watts:.0f} W · stop at {s.hr_max} bpm or press Esc to give up"
            col = TEXT
        self.banner.setText(b)
        self.banner.setStyleSheet(f"color: {col};")
        self.start_act.setText("❚❚ Pause  [Space]" if running else "▶ Start  [Space]")

        self.course_chart.set_position(v["x"])
        now = time.monotonic()
        if now - self._last_chart > 1.0:
            self._last_chart = now
            self.history_chart.update_data(e.samples)
            tel = self.hub.telemetry
            sim = f" · SIM x{self.speed:g}" if self.hub.simulated else ""
            self.status.showMessage(
                f"HR strap: {tel.status['hr']} · trainer: {tel.status['trainer']} "
                f"({tel.control}) · cadence: {snap.get('cadence_source') or '-'}"
                f" · climbed {v['climbed']:.0f} m{sim}")

    def closeEvent(self, ev):
        if self._busy():
            if QMessageBox.question(self, "Quit", "A session is in progress. Save it and quit?") \
                    != QMessageBox.Yes:
                ev.ignore()
                return
            self.engine.stop("app closed")
            self._on_finished()
        self.hub.stop()
        self._inhibitor.set(False)
        ev.accept()


def main(argv=None):
    ap = argparse.ArgumentParser(description="Adaptive heart-rate trainer for Wahoo KICKR + HR strap")
    ap.add_argument("--sim", action="store_true", help="use simulated devices")
    ap.add_argument("--speed", type=float, default=1.0,
                    help="simulation speed-up factor (with --sim), e.g. 10")
    ap.add_argument("--fullscreen", action="store_true")
    ap.add_argument("--debug", action="store_true")
    args = ap.parse_args(argv)
    log_kw = {}
    if sys.stderr is None:
        # started without a console (Windows shortcut via pythonw): log to a file
        from .config import data_dir
        log_kw = dict(filename=str(data_dir() / "kickr-trainer.log"), filemode="w",
                      encoding="utf-8")
    logging.basicConfig(level=logging.DEBUG if args.debug else logging.INFO,
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s", **log_kw)
    if args.speed != 1.0 and not args.sim:
        ap.error("--speed only works with --sim")

    app = QApplication(sys.argv if argv is None else ["kickr-trainer", *argv])
    app.setApplicationName("kickr-trainer")
    app.setStyle("Fusion")
    app.setPalette(dark_palette())
    app.setStyleSheet(STYLE)
    pg.setConfigOptions(antialias=True, background=BG, foreground=DIM)
    w = MainWindow(Settings.load(), args.sim, args.speed)
    w.showFullScreen() if args.fullscreen else w.show()
    return app.exec()
