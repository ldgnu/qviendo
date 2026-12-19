"""Read-only evdev monitor for physical human input (v0).

- Opens devices with ``readonly=True`` (O_RDONLY, non-blocking) and NEVER calls
  ``grab()`` / EVIOCGRAB, so events still reach the user's apps and the agent
  cannot capture/steal them.
- Filters virtual devices (wtype/computer-use-linux/qviendo/uinput and sysfs
  ``/devices/virtual/``).
- Detects double Esc within <= 1.0 s and generic human keyboard/mouse activity.
- Does NOT log keycodes/keys (only in-memory timestamps for Esc).
- Lazy import of evdev: missing package gives a clear availability reason.
"""
from __future__ import annotations

import os
import re
import selectors
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

VIRTUAL_NAME_RE = re.compile(
    r"(qviendo|computer[-_ ]?use|cul|wtype|ydotool|uinput|virtual|xdotool|xte|"
    r"py[-_]?evdev|fake|synthetic)",
    re.IGNORECASE,
)

# Linux input event constants (avoid importing evdev at module load).
EV_SYN = 0x00
EV_KEY = 0x01
EV_REL = 0x02
EV_ABS = 0x03
REL_X = 0x00
REL_Y = 0x01
KEY_ESC = 1
KEY_MAX = 0x2FF


class EvdevUnavailable(RuntimeError):
    """python-evdev is not installed."""


def evdev_status() -> dict:
    """Check evdev importability without failing module import."""
    try:
        import evdev  # type: ignore  # noqa: F401

        return {"available": True, "error": None}
    except Exception as exc:
        return {
            "available": False,
            "error": str(exc),
            "instruction": "Instalar dev-python/evdev (portage) o usar el venv de qviendo.",
        }


def _require_evdev():
    try:
        import evdev  # type: ignore
        from evdev import ecodes  # type: ignore

        return evdev, ecodes
    except Exception as exc:
        raise EvdevUnavailable(
            f"python-evdev no disponible: {exc}. Instalar dev-python/evdev."
        ) from exc


def sysfs_is_virtual(path: str, sys_root: str | Path = "/sys/class/input") -> bool:
    """Check sysfs `/sys/class/input/eventN/device` for virtual devices."""
    try:
        event = Path(path).name
        if not event.startswith("event"):
            return False
        base = Path(sys_root)
        device = base / event / "device"
        candidates = [device]
        node = base / event
        candidates.append(node)
        for cand in candidates:
            try:
                resolved = str(cand.resolve(strict=True))
            except OSError:
                continue
            if "/devices/virtual/" in resolved or "virtual/input" in resolved:
                return True
    except OSError:
        pass
    return False


def udev_is_virtual(
    path: str,
    udev_root: str | Path = "/run/udev/data",
    minor: int | None = None,
) -> bool:
    """Check udev database entry for virtual markers (ID_INPUT_VIRTUAL/DEVPATH)."""
    try:
        if minor is None:
            st = os.stat(path)
            if not hasattr(os, "major") or os.major(st.st_rdev) != 13:
                return False
            minor = os.minor(st.st_rdev)
        db_file = Path(udev_root) / f"c13:{minor}"
        if not db_file.is_file():
            return False
        with db_file.open("r", encoding="utf-8", errors="replace") as f:
            for line in f:
                line = line.strip()
                if line in ("E:ID_INPUT_VIRTUAL=1", "E:ID_VIRTUAL=1"):
                    return True
                if line.startswith("E:DEVPATH=") and (
                    "/devices/virtual/" in line or "virtual/input" in line
                ):
                    return True
    except (OSError, ValueError, AttributeError):
        pass
    return False


def is_virtual_device(name: str = "", phys: str = "", path: str | None = None) -> bool:
    """True if the device looks virtual/synthetic (must be ignored)."""
    if name and VIRTUAL_NAME_RE.search(name):
        return True
    if phys and VIRTUAL_NAME_RE.search(phys):
        return True
    if path:
        try:
            real = os.path.realpath(path)
            if "/devices/virtual/" in real:
                return True
        except OSError:
            pass
        if sysfs_is_virtual(path) or udev_is_virtual(path):
            return True
    return False


@dataclass
class HumanActivity:
    """Sanitized event summary: never contains which key was pressed."""
    kind: str  # "key" | "mouse_move" | "mouse_button"
    source: str = ""


@dataclass
class DoubleEscDetector:
    interval_s: float = 1.0
    _last_esc: float | None = None

    def feed_esc(self, now: float | None = None) -> bool:
        now = time.monotonic() if now is None else now
        if self._last_esc is not None and (now - self._last_esc) <= self.interval_s:
            self._last_esc = None
            return True
        self._last_esc = now
        return False

    def reset(self) -> None:
        self._last_esc = None


@dataclass
class DeviceInfo:
    path: str
    name: str
    phys: str
    has_keyboard: bool = False
    has_mouse: bool = False
    virtual: bool = False


class HumanInputMonitor:
    """Select-loop monitor over physical event nodes (read-only, no grab)."""

    def __init__(
        self,
        on_activity: Callable[[HumanActivity], None] | None = None,
        on_double_esc: Callable[[], None] | None = None,
        double_esc_interval: float = 1.0,
        mouse_threshold: int = 6,
        activity_debounce_s: float = 0.15,
    ) -> None:
        self.on_activity = on_activity
        self.on_double_esc = on_double_esc
        self.esc_detector = DoubleEscDetector(double_esc_interval)
        self.mouse_threshold = mouse_threshold
        self.activity_debounce_s = activity_debounce_s
        self._devices: dict[int, object] = {}
        self._move_acc = 0
        self._last_activity_emit = 0.0

    def discover(self) -> list[DeviceInfo]:
        """List event devices and mark physical (non-virtual) ones."""
        evdev, ecodes = _require_evdev()
        infos: list[DeviceInfo] = []
        for path in sorted(Path("/dev/input").glob("event*")):
            try:
                dev = evdev.InputDevice(str(path), readonly=True)
            except OSError:
                continue
            try:
                caps = dev.capabilities()
                has_key = any(
                    k in caps
                    for k in (
                        ecodes.EV_KEY,
                        ecodes.EV_REL,
                        ecodes.EV_ABS,
                    )
                )
                keys = set(caps.get(ecodes.EV_KEY, []))
                has_keyboard = bool(
                    keys
                    and any(
                        not (getattr(ecodes, "BTN_MOUSE", 0x110) <= k <= getattr(ecodes, "BTN_TASK", 0x117))
                        for k in keys
                    )
                )
                has_mouse = ecodes.EV_REL in caps or any(
                    getattr(ecodes, "BTN_MOUSE", 0x110) <= k <= getattr(ecodes, "BTN_TASK", 0x117)
                    for k in keys
                )
                name = str(getattr(dev, "name", "") or "")
                phys = str(getattr(dev, "phys", "") or "")
                infos.append(
                    DeviceInfo(
                        path=str(path),
                        name=name,
                        phys=phys,
                        has_keyboard=has_keyboard,
                        has_mouse=has_mouse,
                        virtual=is_virtual_device(name, phys, str(path)),
                    )
                )
                del has_key
            finally:
                try:
                    dev.close()
                except Exception:
                    pass
        return infos

    def open_devices(self, include_virtual: bool = False):
        evdev, _ecodes = _require_evdev()
        self.close()
        errors: list[str] = []
        for path in sorted(Path("/dev/input").glob("event*")):
            try:
                dev = evdev.InputDevice(str(path), readonly=True)
            except OSError as exc:
                errors.append(f"{path}: {exc}")
                continue
            name = str(getattr(dev, "name", "") or "")
            phys = str(getattr(dev, "phys", "") or "")
            if not include_virtual and is_virtual_device(name, phys, str(path)):
                try:
                    dev.close()
                except Exception:
                    pass
                continue
            self._devices[dev.fd] = dev
        return errors

    def close(self) -> None:
        for dev in list(self._devices.values()):
            try:
                dev.close()
            except Exception:
                pass
        self._devices.clear()

    def feed_event(
        self,
        etype: int,
        code: int,
        value: int,
        now: float | None = None,
        source: str = "",
    ) -> None:
        """Process one raw evdev event (used by loop and unit tests)."""
        now = time.monotonic() if now is None else now
        if etype == EV_KEY:
            if code == KEY_ESC and value == 1:
                if self.esc_detector.feed_esc(now):
                    if self.on_double_esc:
                        self.on_double_esc()
                    return
            if value in (1, 2):  # key press/repeat (never stored/logged)
                self._emit_activity("key", now, source=source)

        elif etype == EV_REL and code in (REL_X, REL_Y):
            self._move_acc += abs(value)
            if self._move_acc >= self.mouse_threshold:
                self._move_acc = 0
                self._emit_activity("mouse_move", now, source=source)

        elif etype == EV_ABS:
            self._move_acc += abs(value)
            if self._move_acc >= self.mouse_threshold:
                self._move_acc = 0
                self._emit_activity("mouse_move", now, source=source)

    def _emit_activity(
        self,
        kind: str,
        now: float | None = None,
        source: str = "",
    ) -> None:
        now = time.monotonic() if now is None else now
        if self.on_activity is None:
            return
        if kind != "key" and (now - self._last_activity_emit) < self.activity_debounce_s:
            return
        self._last_activity_emit = now
        self.on_activity(HumanActivity(kind=kind, source=source))

    def poll_once(self, timeout: float = 0.2) -> int:
        """Wait once for events on open devices; returns number of events processed."""
        if not self._devices:
            return 0
        sel = selectors.DefaultSelector()
        try:
            for fd in self._devices:
                try:
                    sel.register(fd, selectors.EVENT_READ)
                except (OSError, ValueError):
                    continue
            ready = sel.select(timeout=timeout)
        finally:
            sel.close()
        count = 0
        for key, _mask in ready:
            dev = self._devices.get(key.fd)
            if dev is None:
                continue
            try:
                events = dev.read()
            except (BlockingIOError, OSError):
                continue
            for ev in events:
                count += 1
                # Never persist/log keycodes; only pass numeric values in-memory.
                name = str(getattr(dev, "name", "") or "")
                self.feed_event(
                    int(ev.type), int(ev.code), int(ev.value), source=name
                )
        return count

    def run(self, stop_event=None) -> None:
        self.open_devices()
        try:
            while stop_event is None or not stop_event.is_set():
                self.poll_once(timeout=0.2)
        finally:
            self.close()


def available_physical_count() -> int:
    """Best-effort count for doctor; returns -1 if evdev is unavailable."""
    try:
        mon = HumanInputMonitor()
        return sum(1 for d in mon.discover() if not d.virtual)
    except Exception:
        return -1


__all__ = [
    "DeviceInfo",
    "DoubleEscDetector",
    "EvdevUnavailable",
    "HumanActivity",
    "HumanInputMonitor",
    "available_physical_count",
    "evdev_status",
    "is_virtual_device",
]
