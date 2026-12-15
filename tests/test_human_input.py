import io
import logging
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from qviendo.human_input import (
    EV_KEY,
    EV_REL,
    KEY_ESC,
    REL_X,
    DoubleEscDetector,
    HumanActivity,
    HumanInputMonitor,
    udev_is_virtual,
    is_virtual_device,
    sysfs_is_virtual,
)


class TestHumanInput(unittest.TestCase):
    def test_double_esc_within_one_second(self):
        events = []
        mon = HumanInputMonitor(on_double_esc=lambda: events.append("stop"))
        mon.feed_event(EV_KEY, KEY_ESC, 1, now=10.0)
        self.assertEqual(events, [])
        mon.feed_event(EV_KEY, 0, 1, now=10.2)
        mon.feed_event(EV_KEY, KEY_ESC, 1, now=10.8)
        self.assertEqual(events, ["stop"])
        mon.feed_event(EV_KEY, KEY_ESC, 1, now=11.0)
        self.assertEqual(events, ["stop"])

    def test_double_esc_too_slow_resets(self):
        events = []
        mon = HumanInputMonitor(on_double_esc=lambda: events.append("stop"))
        mon.feed_event(EV_KEY, KEY_ESC, 1, now=10.0)
        mon.feed_event(EV_KEY, KEY_ESC, 1, now=11.2)
        self.assertEqual(events, [])
        mon.feed_event(EV_KEY, KEY_ESC, 1, now=11.5)
        self.assertEqual(events, ["stop"])

    def test_double_esc_detector_direct(self):
        det = DoubleEscDetector(interval_s=1.0)
        self.assertFalse(det.feed_esc(0.0))
        self.assertTrue(det.feed_esc(1.0))
        self.assertFalse(det.feed_esc(5.0))

    def test_human_activity_keys_and_mouse(self):
        acts = []
        mon = HumanInputMonitor(on_activity=lambda a: acts.append(a.kind))
        mon.feed_event(EV_KEY, 30, 1, now=1.0)
        mon.feed_event(EV_KEY, 30, 0, now=1.1)
        mon.feed_event(EV_REL, REL_X, 3, now=1.2)
        mon.feed_event(EV_REL, REL_X, 4, now=1.3)
        self.assertEqual(acts, ["key", "mouse_move"])
        self.assertTrue(all(isinstance(a, str) for a in acts))

    def test_virtual_filter_names_phys_sysfs_udev(self):
        self.assertTrue(is_virtual_device(name="wtype virtual keyboard"))
        self.assertTrue(is_virtual_device(name="computer-use-linux virtual pointer"))
        self.assertTrue(is_virtual_device(name="qviendo keyboard"))
        self.assertTrue(is_virtual_device(name="Some device", phys="wtype/input0"))
        self.assertFalse(is_virtual_device(name="AT Translated Set 2 keyboard", phys="usb-0000:00:14.0-1/input0"))
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            real = root / "devices" / "virtual" / "input" / "input99"
            real.mkdir(parents=True)
            sys_root = root / "class" / "input"
            (sys_root / "event99").mkdir(parents=True)
            os.symlink(real, sys_root / "event99" / "device")
            self.assertTrue(sysfs_is_virtual("/dev/input/event99", sys_root=sys_root))
            real2 = root / "devices" / "pci0000:00" / "input" / "input1"
            real2.mkdir(parents=True)
            (sys_root / "event1").mkdir(parents=True)
            os.symlink(real2, sys_root / "event1" / "device")
            self.assertFalse(sysfs_is_virtual("/dev/input/event1", sys_root=sys_root))
            udev_root = root / "udev"
            udev_root.mkdir()
            (udev_root / "c13:64").write_text("E:ID_INPUT=1\nE:ID_INPUT_VIRTUAL=1\n")
            self.assertTrue(udev_is_virtual("/dev/input/event0", udev_root=udev_root, minor=64))
            self.assertFalse(udev_is_virtual("/dev/input/event0", udev_root=udev_root, minor=65))

    def test_does_not_log_or_print_keycodes(self):
        stream = io.StringIO()
        records = []

        class Capture(logging.Handler):
            def emit(self, record):
                records.append(record.getMessage())

        handler = Capture()
        root_logger = logging.getLogger()
        root_logger.addHandler(handler)
        acts = []
        mon = HumanInputMonitor(on_activity=lambda a: acts.append(a))
        try:
            with mock.patch("builtins.print") as mp, mock.patch.object(sys, "stderr", stream):
                mon.feed_event(EV_KEY, 30, 1, now=1.0)
                mon.feed_event(EV_KEY, 31, 1, now=1.1)
                mon.feed_event(EV_KEY, KEY_ESC, 1, now=1.2)
                mon.feed_event(EV_KEY, KEY_ESC, 1, now=1.4)
            mp.assert_not_called()
        finally:
            root_logger.removeHandler(handler)
        self.assertEqual(stream.getvalue(), "")
        self.assertEqual(records, [])
        self.assertEqual(len(acts), 3)
        self.assertTrue(all(isinstance(a, HumanActivity) for a in acts))


if __name__ == "__main__":
    unittest.main()
