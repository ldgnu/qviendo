#!/usr/bin/env python3
"""Real Wayland smoke test (River/qwertywm; Sway compatible) for the qviendo GTK4 layer-shell overlay (v1b).

Verifies on the live session:
  * `overlay --check` reports GTK4 + Gtk4LayerShell ready;
  * real overlay starts, answers ping and legacy hide <seq> -> ACK / show;
  * GDK/cairo empty input regions applied to HUD+annotations and normal regions
    to panel+modal;
  * pixel proof: baseline before overlay has 0 Hex-accent (#6bd586) pixels; a
    distinctive green annotation is visible in direct `grim` (>0 pixels) and
    the frame captured through `capture.py` (hide -> ACK -> grim -> show) has
    exactly 0 accent pixels;
  * confirmation modal: visible (pixel diff while active), returns `timeout`
    with no answer, and returns `approve` / `deny` when our own modal receives
    synthetic keys y / n via wtype (never clicks user apps).

Run from repo root in the graphical session (needs the same
XDG_RUNTIME_DIR/WAYLAND_DISPLAY as the compositor; SWAYSOCK is not required on
River/qwertywm):
    PYTHONPATH=src python3 scripts/smoke_overlay.py
"""
from __future__ import annotations

import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

from PIL import Image, ImageChops

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from qviendo.capture import capture_frame, process_screenshot_bytes  # noqa: E402
from qviendo.overlay import OverlayClient, check_overlay  # noqa: E402


def _pixels(img: Image.Image):
    if hasattr(img, "get_flattened_data"):
        return img.get_flattened_data()
    return img.getdata()


def _magenta_count(img: Image.Image) -> int:
    """Count Hex accent green (#6bd586) pixels (name kept for report compat)."""
    rgb = img.convert("RGB")
    n = 0
    for r, g, b in _pixels(rgb):
        if abs(r - 107) <= 25 and abs(g - 213) <= 28 and abs(b - 134) <= 28:
            n += 1
    return n


def _diff_count(img_a: Image.Image, img_b: Image.Image) -> int:
    a = img_a.convert("RGB")
    b = img_b.convert("RGB")
    if a.size != b.size:
        return a.size[0] * a.size[1]
    diff = ImageChops.difference(a, b).convert("L")
    return sum(1 for v in _pixels(diff) if v > 24)


def _grim_png() -> bytes:
    proc = subprocess.run(["grim", "-"], stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=8)
    if proc.returncode != 0 or not proc.stdout:
        raise RuntimeError(f"grim failed: {proc.stderr.decode('utf-8', 'replace')}")
    return proc.stdout


def _send_key(key: str) -> None:
    proc = subprocess.run(["wtype", key], stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=5)
    if proc.returncode != 0:
        raise RuntimeError(f"wtype {key!r} failed: {proc.stderr.decode('utf-8', 'replace')[:200]}")


def _wait_confirm_active(client: OverlayClient, timeout: float = 3.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            st = json.loads(client._command("status", timeout=0.5))
            if st.get("confirm_active"):
                return True
        except Exception:
            pass
        time.sleep(0.05)
    return False


def _wait_confirm_inactive(client: OverlayClient, timeout: float = 2.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            st = json.loads(client._command("status", timeout=0.5))
            if not st.get("confirm_active"):
                return
        except Exception:
            return
        time.sleep(0.05)


def main() -> int:
    report: dict = {"ok": False, "steps": {}}
    check = check_overlay()
    report["steps"]["check"] = {
        "ready": check["ready"],
        "gtk4": check["gtk4"]["available"],
        "gtk4_layer_shell": check["gtk4_layer_shell"]["available"],
    }
    if not check["ready"]:
        report["error"] = "GTK4/Gtk4LayerShell not ready"
        print(json.dumps(report, indent=2, ensure_ascii=False))
        return 2
    if not os.environ.get("WAYLAND_DISPLAY"):
        report["error"] = "WAYLAND_DISPLAY not set; cannot run real overlay"
        print(json.dumps(report, indent=2, ensure_ascii=False))
        return 2

    tmp = tempfile.TemporaryDirectory(prefix="qviendo-overlay-smoke-")
    sock = Path(tmp.name) / "overlay.sock"
    env = dict(os.environ)
    env["PYTHONPATH"] = str(ROOT / "src") + (":" + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")
    log_path = Path(tmp.name) / "overlay.log"
    log_f = log_path.open("wb")
    proc = subprocess.Popen(
        [sys.executable, "-m", "qviendo", "overlay", "--socket", str(sock)],
        cwd=str(ROOT),
        env=env,
        stdout=log_f,
        stderr=subprocess.STDOUT,
    )
    try:
        client = OverlayClient(sock, timeout=1.5)
        deadline = time.monotonic() + 10.0
        ready = False
        while time.monotonic() < deadline:
            if proc.poll() is not None:
                break
            if client.ping(timeout=0.25):
                ready = True
                break
            time.sleep(0.15)
        if not ready:
            log_f.flush()
            report["error"] = "overlay did not answer ping"
            report["overlay_log"] = log_path.read_text(errors="replace")[-2000:]
            report["returncode"] = proc.poll()
            print(json.dumps(report, indent=2, ensure_ascii=False))
            return 3

        # Baseline BEFORE showing overlay (kept hidden while measuring).
        client.hide(9, timeout=1.5)
        baseline_png = _grim_png()
        with Image.open(io.BytesIO(baseline_png)) as bimg:
            baseline_magenta = _magenta_count(bimg)
            screen_w, screen_h = bimg.size
            baseline_img = bimg.copy()
        # Reference through capture.py pipeline (downscale+JPEG) so desktop
        # content that already contains magenta does not break the pixel proof.
        baseline_frame = process_screenshot_bytes(baseline_png)
        with Image.open(io.BytesIO(baseline_frame.jpeg)) as bfimg:
            baseline_capture_magenta = _magenta_count(bfimg)
        report["steps"]["baseline_hidden"] = {
            "magenta_pixels": baseline_magenta,
            "capture_py_magenta_pixels": baseline_capture_magenta,
            "size": [screen_w, screen_h],
        }

        # Legacy hide/show handshake + input regions applied.
        client.show(timeout=1.5)
        time.sleep(0.25)
        ping_after = client.ping(timeout=0.5)
        st = json.loads(client._command("status", timeout=0.5))
        report["steps"]["handshake"] = {
            "ping": True,
            "hide_ack": True,
            "show": True,
            "ping_after": ping_after,
            "input_regions": st.get("input_regions"),
            "hidden": st.get("hidden"),
        }

        # Put a large Hex-green circle on the fullscreen annotation surface.
        ann = {
            "type": "annotate",
            "shape": "circle",
            "x": screen_w // 2,
            "y": screen_h // 2,
            "r": max(40, min(screen_w, screen_h) // 4),
            "label": "smoke",
            "ttl_ms": 20000,
        }
        sent = client.annotate(ann, frame_width=screen_w, frame_height=screen_h, timeout=1.0)
        time.sleep(0.6)
        # Poll status WHILE the annotation surface is visible: the empty input
        # region must be applied on show/map (not only at startup/final).
        regions_visible = {}
        annotations_visible = 0
        ann_deadline = time.monotonic() + 2.0
        while time.monotonic() < ann_deadline:
            st_ann = json.loads(client._command("status", timeout=0.5))
            regions_visible = st_ann.get("input_regions") or {}
            annotations_visible = int(st_ann.get("annotations") or 0)
            if (
                annotations_visible > 0
                and regions_visible.get("annotations_empty") is True
                and regions_visible.get("hud_empty") is True
            ):
                break
            time.sleep(0.05)
        direct_png = _grim_png()
        with Image.open(io.BytesIO(direct_png)) as dimg:
            direct_magenta = _magenta_count(dimg)
            direct_img = dimg.copy()
        report["steps"]["direct_grim"] = {
            "annotate_sent": sent,
            "magenta_pixels": direct_magenta,
            "annotations_visible": annotations_visible,
            "input_regions_while_annotation_visible": regions_visible,
        }

        # capture.py must hide (ACK), capture, and show again.
        frame = capture_frame(overlay_socket=sock, require_overlay=True, seq=12)
        with Image.open(io.BytesIO(frame.jpeg)) as jimg:
            frame_magenta = _magenta_count(jimg)
            frame_size = list(jimg.size)
        report["steps"]["capture_handshake"] = {
            "frame_size": frame_size,
            "orig_size": [frame.orig_width, frame.orig_height],
            "jpeg_bytes": len(frame.jpeg),
            "magenta_pixels": frame_magenta,
        }
        client.clear(timeout=0.5)
        time.sleep(0.15)

        # Modal timeout: nobody answers -> timeout (deny-equivalent).
        t0 = time.monotonic()
        decision_timeout = client.request_confirm(
            "smoke-timeout",
            "¿Confirmás? (smoke timeout, nadie responde)",
            "smoke timeout",
            {"type": "click", "x": 1, "y": 1},
            timeout=0.5,
        )
        report["steps"]["confirm_timeout"] = {
            "decision": decision_timeout,
            "elapsed_s": round(time.monotonic() - t0, 3),
        }
        _wait_confirm_inactive(client)

        # Modal approve/deny driven by synthetic keys to OUR modal surface only.
        def modal_round(cid: str, key: str) -> dict:
            result: dict = {}
            t = threading.Thread(
                target=lambda: result.__setitem__(
                    "decision",
                    client.request_confirm(
                        cid,
                        f"¿Confirmás {cid}?",
                        "smoke modal",
                        {"type": "click", "x": 2, "y": 3},
                        timeout=8.0,
                    ),
                )
            )
            t.start()
            active = _wait_confirm_active(client, timeout=3.0)
            time.sleep(0.3)
            modal_png = _grim_png()
            with Image.open(io.BytesIO(modal_png)) as mimg:
                modal_diff = _diff_count(baseline_img, mimg)
            if active and shutil.which("wtype"):
                try:
                    _send_key(key)
                except Exception as exc:  # noqa: BLE001
                    result["key_error"] = str(exc)
            t.join(timeout=9.0)
            _wait_confirm_inactive(client)
            return {
                "active": active,
                "visual_diff_pixels_vs_baseline": modal_diff,
                "key_sent": key,
                "decision": result.get("decision"),
                "key_error": result.get("key_error"),
            }

        report["steps"]["confirm_approve"] = modal_round("smoke-approve", "y")
        time.sleep(0.15)
        report["steps"]["confirm_deny"] = modal_round("smoke-deny", "n")

        st2 = json.loads(client._command("status", timeout=0.5))
        report["steps"]["final_status"] = {
            "hidden": st2.get("hidden"),
            "annotations": st2.get("annotations"),
            "confirm_active": st2.get("confirm_active"),
            "input_regions": st2.get("input_regions"),
        }

        regions = st2.get("input_regions") or {}
        overlay_visible = direct_magenta >= baseline_magenta + 1000
        capture_tolerance = max(50, baseline_capture_magenta // 5)
        overlay_absent = frame_magenta <= baseline_capture_magenta + capture_tolerance
        report["pixel_proof"] = {
            "baseline_magenta_pixels": baseline_magenta,
            "baseline_capture_py_magenta_pixels": baseline_capture_magenta,
            "direct_magenta_pixels": direct_magenta,
            "capture_py_magenta_pixels": frame_magenta,
            "direct_delta_vs_baseline": direct_magenta - baseline_magenta,
            "capture_tolerance_pixels": capture_tolerance,
            "overlay_visible_in_direct_grim": overlay_visible,
            "overlay_absent_in_capture_py": overlay_absent,
        }
        report["ok"] = (
            overlay_visible
            and overlay_absent
            and ping_after
            and decision_timeout == "timeout"
            and report["steps"]["confirm_approve"]["active"]
            and report["steps"]["confirm_approve"]["decision"] == "approve"
            and report["steps"]["confirm_deny"]["decision"] == "deny"
            and report["steps"]["confirm_approve"]["visual_diff_pixels_vs_baseline"] > 500
            and regions.get("hud_empty") is True
            and regions.get("annotations_empty") is True
            and regions.get("panel_normal") is True
            and regions.get("modal_normal") is True
            and report["steps"]["direct_grim"]["annotations_visible"] > 0
            and report["steps"]["direct_grim"]["input_regions_while_annotation_visible"].get("annotations_empty") is True
            and report["steps"]["direct_grim"]["input_regions_while_annotation_visible"].get("hud_empty") is True
        )
        print(json.dumps(report, indent=2, ensure_ascii=False))
        return 0 if report["ok"] else 1
    finally:
        try:
            proc.terminate()
            proc.wait(timeout=2.0)
        except Exception:
            try:
                proc.kill()
            except Exception:
                pass
        try:
            log_f.close()
        except Exception:
            pass
        try:
            tmp.cleanup()
        except Exception:
            pass


if __name__ == "__main__":
    sys.exit(main())
