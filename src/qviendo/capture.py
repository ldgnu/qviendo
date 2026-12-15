"""Screen capture in memory: grim -> PIL downscale -> JPEG (BytesIO), no disk files.

Includes the overlay hide/ACK -> capture -> show handshake. If the overlay does
not ACK ``hide <seq>`` within the timeout, the capture is aborted (raises) and
never calls grim.
"""
from __future__ import annotations

import hashlib
import io
import queue
import subprocess
import threading
import time
from dataclasses import dataclass, field

from PIL import Image

from .config import FrameLimits, OverlayConfig, overlay_socket_path
from .overlay import OverlayClient, OverlayHandshakeError

DEFAULT_LIMITS = FrameLimits()
DEFAULT_OVERLAY_CONFIG = OverlayConfig()


class CaptureError(RuntimeError):
    pass


@dataclass
class CapturedFrame:
    jpeg: bytes
    width: int
    height: int
    orig_width: int
    orig_height: int
    sha256: str
    signature: tuple[int, ...]
    tile_cols: int
    tile_rows: int
    captured_at: float = field(default_factory=time.time)
    monitor: str | None = None

    @property
    def size(self) -> int:
        return len(self.jpeg)

    def metadata(self) -> dict:
        """Safe metadata to send to the model; no image bytes."""
        return {
            "frame_w": self.width,
            "frame_h": self.height,
            "orig_w": self.orig_width,
            "orig_h": self.orig_height,
            "jpeg_bytes": len(self.jpeg),
            "jpeg_sha256": self.sha256,
            "monitor": self.monitor,
        }


def resize_for_model(
    image: Image.Image,
    max_width: int = DEFAULT_LIMITS.max_width,
    max_height: int = DEFAULT_LIMITS.max_height,
) -> Image.Image:
    """Downscale preserving aspect ratio to fit max_width x max_height."""
    if image.mode != "RGB":
        image = image.convert("RGB")
    w, h = image.size
    if w <= 0 or h <= 0:
        raise CaptureError("image has invalid dimensions")
    if w <= max_width and h <= max_height:
        return image.copy()
    scale = min(max_width / w, max_height / h)
    nw = max(1, int(round(w * scale)))
    nh = max(1, int(round(h * scale)))
    return image.resize((nw, nh), Image.Resampling.LANCZOS)


def encode_jpeg(image: Image.Image, quality: int = DEFAULT_LIMITS.jpeg_quality) -> bytes:
    """Encode image to JPEG bytes entirely in memory (BytesIO). Never writes disk."""
    buf = io.BytesIO()
    image.convert("RGB").save(buf, format="JPEG", quality=quality, optimize=False)
    return buf.getvalue()


def frame_signature(
    image: Image.Image,
    cols: int = DEFAULT_LIMITS.tile_cols,
    rows: int = DEFAULT_LIMITS.tile_rows,
) -> tuple[int, ...]:
    """Compact per-tile luminance signature (grid cols x rows) for basic diffing."""
    if image.mode != "RGB":
        image = image.convert("RGB")
    small = image.convert("L").resize((cols, rows), Image.Resampling.BILINEAR)
    return tuple(int(v) for v in small.tobytes())


def tile_diff(
    sig_a: tuple[int, ...],
    sig_b: tuple[int, ...],
    cols: int = DEFAULT_LIMITS.tile_cols,
    rows: int = DEFAULT_LIMITS.tile_rows,
    threshold: int = DEFAULT_LIMITS.tile_diff_threshold,
    changed_ratio: float = DEFAULT_LIMITS.tile_changed_ratio,
) -> dict:
    """Compare two tile signatures; returns changed tile count/ratio and a bool."""
    if len(sig_a) != len(sig_b):
        raise CaptureError("signature lengths differ")
    changed = [abs(a - b) > threshold for a, b in zip(sig_a, sig_b)]
    changed_count = sum(1 for c in changed if c)
    total = len(changed) or 1
    ratio = changed_count / total
    return {
        "changed_tiles": changed_count,
        "total_tiles": len(changed),
        "ratio": ratio,
        "changed": changed_count > 0 and ratio >= changed_ratio,
        "mask": changed,
    }


def process_screenshot_bytes(
    png_bytes: bytes,
    limits: FrameLimits | None = None,
    monitor: str | None = None,
) -> CapturedFrame:
    """Convert raw PNG (from grim) to a downscaled in-memory JPEG frame."""
    lim = limits or DEFAULT_LIMITS
    if not png_bytes:
        raise CaptureError("empty screenshot data")
    try:
        with Image.open(io.BytesIO(png_bytes)) as img:
            img.load()
            orig_w, orig_h = img.size
            resized = resize_for_model(img, lim.max_width, lim.max_height)
    except Exception as exc:
        raise CaptureError(f"cannot decode screenshot: {exc}") from exc
    jpeg = encode_jpeg(resized, lim.jpeg_quality)
    sig = frame_signature(resized, lim.tile_cols, lim.tile_rows)
    return CapturedFrame(
        jpeg=jpeg,
        width=resized.width,
        height=resized.height,
        orig_width=orig_w,
        orig_height=orig_h,
        sha256=hashlib.sha256(jpeg).hexdigest(),
        signature=sig,
        tile_cols=lim.tile_cols,
        tile_rows=lim.tile_rows,
        monitor=monitor,
    )


def _run_grim(output: str | None = None, timeout: float = 5.0) -> bytes:
    """Run grim writing PNG to stdout (in-memory, no files)."""
    cmd = ["grim"]
    if output:
        cmd += ["-o", output]
    cmd.append("-")
    try:
        proc = subprocess.run(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=timeout,
            check=False,
        )
    except FileNotFoundError as exc:
        raise CaptureError("grim not found (instalar grim)") from exc
    except subprocess.TimeoutExpired as exc:
        raise CaptureError(f"grim timed out after {timeout}s") from exc
    if proc.returncode != 0:
        err = proc.stderr.decode("utf-8", "replace").strip()
        raise CaptureError(f"grim failed ({proc.returncode}): {err[:300]}")
    if not proc.stdout:
        raise CaptureError("grim returned no image data")
    return proc.stdout


def capture_with_overlay(
    client: OverlayClient | None = None,
    *,
    seq: int = 1,
    monitor: str | None = None,
    limits: FrameLimits | None = None,
    hide_timeout: float | None = None,
    show_timeout: float | None = None,
    require_overlay: bool = True,
) -> CapturedFrame:
    """Hide overlay (ACK required), capture via grim, always try to show again."""
    ov_cfg = DEFAULT_OVERLAY_CONFIG
    client = client or OverlayClient(
        overlay_socket_path(), timeout=ov_cfg.hide_timeout_s
    )
    hide_timeout = ov_cfg.hide_timeout_s if hide_timeout is None else hide_timeout
    show_timeout = ov_cfg.show_timeout_s if show_timeout is None else show_timeout

    if require_overlay:
        # Raises OverlayHandshakeError on timeout/missing ACK -> no capture.
        client.hide(seq, timeout=hide_timeout)
    try:
        png = _run_grim(output=monitor)
        return process_screenshot_bytes(png, limits=limits, monitor=monitor)
    finally:
        try:
            client.show(timeout=show_timeout)
        except OverlayHandshakeError:
            # Best effort: the capture result/exception is more important; caller logs.
            pass


def capture_frame(
    *,
    monitor: str | None = None,
    limits: FrameLimits | None = None,
    overlay_socket=None,
    require_overlay: bool = True,
    seq: int = 1,
) -> CapturedFrame:
    """Convenience entrypoint: capture with overlay handshake using default socket."""
    client = OverlayClient(overlay_socket or overlay_socket_path())
    return capture_with_overlay(
        client,
        seq=seq,
        monitor=monitor,
        limits=limits,
        require_overlay=require_overlay,
    )


class OverlaySession(threading.Thread):
    """Test/dev helper: minimal fake overlay server (ACK hide/show) without GTK."""

    def __init__(self, socket_path) -> None:
        super().__init__(daemon=True)
        from .overlay import OverlayCommandServer

        self.hidden = False
        self.seq_log: queue.Queue[int] = queue.Queue()
        self._server = OverlayCommandServer(
            socket_path,
            on_hide=self._hide,
            on_show=self._show,
        )
        self._server.prepare()

    def _hide(self, seq: int) -> bool:
        self.hidden = True
        self.seq_log.put(seq)
        return True

    def _show(self) -> bool:
        self.hidden = False
        return True

    def run(self) -> None:
        self._server.run()

    def stop(self) -> None:
        self._server.stop()


__all__ = [
    "CaptureError",
    "CapturedFrame",
    "OverlaySession",
    "capture_frame",
    "capture_with_overlay",
    "encode_jpeg",
    "frame_signature",
    "process_screenshot_bytes",
    "resize_for_model",
    "tile_diff",
]
