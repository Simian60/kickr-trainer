"""Keep the screen on and the PC awake while the window is full screen or maximised.

Uses the freedesktop D-Bus interfaces that KDE Plasma (and most other desktops)
implement:

* org.freedesktop.ScreenSaver.Inhibit: stops screen dimming, blanking and locking.
* org.freedesktop.PowerManagement.Inhibit: stops automatic suspend (KDE).

The inhibitions are made over a private D-Bus connection. Desktops drop an
inhibition when the connection that asked for it goes away, so releasing them
is just closing that connection: no cookies (and no uint32 marshalling) needed.
If the app crashes, the inhibitions vanish with the process.
"""
from __future__ import annotations

import logging

log = logging.getLogger(__name__)

APP = "kickr-trainer"
REASON = "Training session in progress"

_CALLS = (
    ("org.freedesktop.ScreenSaver", "/ScreenSaver", "org.freedesktop.ScreenSaver",
     "Inhibit", (APP, REASON)),
    ("org.freedesktop.PowerManagement", "/org/freedesktop/PowerManagement/Inhibit",
     "org.freedesktop.PowerManagement.Inhibit", "Inhibit", (APP, REASON)),
)


class SleepInhibitor:
    def __init__(self):
        self._conn_name = None
        self._count = 0
        try:
            from PySide6 import QtDBus  # noqa: F401
            self._ok = True
        except ImportError:                              # pragma: no cover
            self._ok = False

    @property
    def active(self) -> bool:
        return self._conn_name is not None

    def set(self, on: bool):
        if on and not self.active:
            self._acquire()
        elif not on and self.active:
            self._release()

    def _acquire(self):
        if not self._ok:
            return
        from PySide6.QtDBus import QDBusConnection, QDBusInterface, QDBusMessage
        self._count += 1
        name = f"{APP}-inhibit-{self._count}"
        conn = QDBusConnection.connectToBus(QDBusConnection.SessionBus, name)
        if not conn.isConnected():
            log.warning("sleep inhibit: no D-Bus session bus")
            QDBusConnection.disconnectFromBus(name)
            return
        done = []
        for service, path, iface, method, args in _CALLS:
            i = QDBusInterface(service, path, iface, conn)
            if not i.isValid():
                continue
            r = i.call(method, *args)
            if r.type() == QDBusMessage.ErrorMessage:
                log.debug("sleep inhibit %s failed: %s", iface, r.errorMessage())
            else:
                done.append(iface.rsplit(".", 1)[-1])
        if done:
            log.info("screen/sleep inhibited (%s)", ", ".join(done))
            self._conn_name = name
        else:
            log.warning("sleep inhibit: no screensaver/power service accepted the request")
            QDBusConnection.disconnectFromBus(name)

    def _release(self):
        from PySide6.QtDBus import QDBusConnection
        QDBusConnection.disconnectFromBus(self._conn_name)
        self._conn_name = None
        log.info("screen/sleep inhibit released")
