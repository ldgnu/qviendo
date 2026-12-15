import json
import tempfile
import unittest
from pathlib import Path

from qviendo.overlay import (
    OverlayClient,
    OverlayCommandServer,
    OverlayHandshakeError,
    OverlayUnavailable,
)


class TestOverlayProtocol(unittest.TestCase):
    def setUp(self):
        self.td = tempfile.TemporaryDirectory()
        self.sock = Path(self.td.name) / "overlay.sock"
        self.state = {"hidden": False, "seqs": []}

    def tearDown(self):
        svc = getattr(self, "srv", None)
        if svc:
            svc.stop()
        self.td.cleanup()

    def start(self, hide_ok=True, show_ok=True):
        def hide(seq):
            if not hide_ok:
                return False
            self.state["hidden"] = True
            self.state["seqs"].append(seq)
            return True

        def show():
            if not show_ok:
                return False
            self.state["hidden"] = False
            return True

        self.srv = OverlayCommandServer(
            self.sock,
            on_hide=hide,
            on_show=show,
            on_status=lambda: {"hidden": self.state["hidden"], "seqs": list(self.state["seqs"])},
        )
        self.srv.prepare()
        self.srv.start()
        return self.srv

    def test_ping_hide_ack_show_status(self):
        self.start()
        client = OverlayClient(self.sock, timeout=1.0)
        self.assertTrue(client.ping())
        client.hide(5, timeout=1.0)
        self.assertTrue(self.state["hidden"])
        self.assertEqual(self.state["seqs"], [5])
        client.show(timeout=1.0)
        self.assertFalse(self.state["hidden"])
        raw = client._command("status")
        self.assertEqual(json.loads(raw), {"hidden": False, "seqs": [5]})
        self.assertTrue(client._command("bogus").startswith("ERR"))

    def test_hide_ack_not_received_raises(self):
        self.start(hide_ok=False)
        client = OverlayClient(self.sock, timeout=0.5)
        with self.assertRaises(OverlayHandshakeError):
            client.hide(9, timeout=0.5)

    def test_show_failure_raises(self):
        self.start(show_ok=False)
        client = OverlayClient(self.sock, timeout=0.5)
        with self.assertRaises(OverlayHandshakeError):
            client.show(timeout=0.5)

    def test_missing_socket_ping_false_and_hide_raises(self):
        client = OverlayClient(Path(self.td.name) / "nope.sock", timeout=0.2)
        self.assertFalse(client.ping())
        with self.assertRaises(OverlayHandshakeError):
            client.hide(1, timeout=0.2)

    def test_duplicate_server_rejected(self):
        self.start()
        dup = OverlayCommandServer(self.sock, on_hide=lambda s: True, on_show=lambda: True)
        with self.assertRaises(OverlayUnavailable):
            dup.prepare()


if __name__ == "__main__":
    unittest.main()
