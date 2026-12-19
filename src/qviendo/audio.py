"""In-memory audio capture for voice input (v2).

Uses ``pw-record --rate 16000 --channels 1 --format s16 -`` writing PCM to
stdout (never a file or /tmp). Buffers are RAM-only, bounded by max duration,
with optional simple RMS VAD auto-stop (no voice timeout / trailing silence).
``stop()`` wraps captured PCM in a valid WAV (16 kHz mono s16) in RAM ready for
multipart STT upload; ``cancel()`` terminates the process and wipes the buffer.
"""
from __future__ import annotations

import io
import math
import os
import shutil
import signal
import struct
import subprocess
import threading
import time
import wave
from array import array
from typing import Callable

SAMPLE_RATE = 16000
CHANNELS = 1
SAMPLE_WIDTH = 2
MAX_SECONDS_DEFAULT = 20.0
MAX_BYTES_DEFAULT = int(SAMPLE_RATE * CHANNELS * SAMPLE_WIDTH * MAX_SECONDS_DEFAULT)
FRAME_MS_DEFAULT = 50
SILENCE_SECONDS_DEFAULT = 0.8
NO_VOICE_SECONDS_DEFAULT = 5.0
RMS_THRESHOLD_DEFAULT = 300.0


class AudioError(RuntimeError):
    """Audio capture failure."""


class AudioUnavailable(AudioError):
    """pw-record binary unavailable."""


def pcm_rms(chunk: bytes) -> float:
    """Root-mean-square amplitude of signed 16-bit little-endian PCM."""
    if not chunk:
        return 0.0
    usable = len(chunk) - (len(chunk) % 2)
    if usable <= 0:
        return 0.0
    samples = array("h")
    samples.frombytes(chunk[:usable])
    if samples.itemsize != 2:  # pragma: no cover - platform sanity
        return 0.0
    if os.sys.byteorder != "little":
        samples.byteswap()
    n = len(samples)
    if n == 0:
        return 0.0
    total = 0
    for s in samples:
        total += int(s) * int(s)
    return math.sqrt(total / n)


def pcm_to_wav(
    pcm: bytes,
    sample_rate: int = SAMPLE_RATE,
    channels: int = CHANNELS,
    sample_width: int = SAMPLE_WIDTH,
) -> bytes:
    """Wrap PCM bytes in a RIFF/WAVE container entirely in memory."""
    if sample_width != 2:
        raise AudioError("sólo PCM s16 soportado")
    usable = len(pcm) - (len(pcm) % (sample_width * max(1, channels)))
    if usable <= 0:
        raise AudioError("audio vacío")
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(channels)
        wf.setsampwidth(sample_width)
        wf.setframerate(sample_rate)
        wf.writeframes(pcm[:usable])
    return buf.getvalue()


class AudioRecorder:
    """Push-to-talk recorder backed by ``pw-record`` stdout pipe (RAM only)."""

    def __init__(
        self,
        *,
        sample_rate: int = SAMPLE_RATE,
        channels: int = CHANNELS,
        max_seconds: float = MAX_SECONDS_DEFAULT,
        silence_seconds: float = SILENCE_SECONDS_DEFAULT,
        no_voice_seconds: float | None = NO_VOICE_SECONDS_DEFAULT,
        rms_threshold: float = RMS_THRESHOLD_DEFAULT,
        frame_ms: int = FRAME_MS_DEFAULT,
        binary: str = "pw-record",
        popen_factory: Callable | None = None,
        clock: Callable[[], float] | None = None,
    ) -> None:
        self.sample_rate = int(sample_rate)
        self.channels = int(channels)
        self.sample_width = SAMPLE_WIDTH
        self.max_seconds = max(0.1, min(float(max_seconds), MAX_SECONDS_DEFAULT))
        self.max_bytes = int(
            self.sample_rate * self.channels * self.sample_width * self.max_seconds
        )
        self.silence_seconds = max(0.05, float(silence_seconds))
        self.no_voice_seconds = (
            None if no_voice_seconds is None else max(0.05, float(no_voice_seconds))
        )
        self.rms_threshold = float(rms_threshold)
        self.frame_ms = max(10, int(frame_ms))
        self.frame_bytes = max(
            2, int(self.sample_rate * self.channels * self.sample_width * self.frame_ms / 1000)
        )
        self.binary = binary
        self._popen_factory = popen_factory
        self._clock = clock or time.monotonic
        self._lock = threading.Lock()
        self._pcm = bytearray()
        self._proc = None
        self._thread: threading.Thread | None = None
        self._stop_flag = threading.Event()
        self._cancel_flag = threading.Event()
        self._done = threading.Event()
        self._auto_reason: str | None = None
        self._got_voice = False
        self._speech_started = False
        self._last_voice_at: float | None = None
        self._started_at: float | None = None
        self._running = False
        self._cancelled = False

    # --- properties ---
    @property
    def is_recording(self) -> bool:
        return bool(self._running)

    @property
    def auto_reason(self) -> str | None:
        return self._auto_reason

    def pcm_size(self) -> int:
        with self._lock:
            return len(self._pcm)

    # --- lifecycle ---
    def _resolve_binary(self) -> str:
        if self._popen_factory is not None:
            return self.binary
        if os.path.sep in self.binary:
            if os.path.isfile(self.binary) and os.access(self.binary, os.X_OK):
                return self.binary
            raise AudioUnavailable(f"{self.binary} no ejecutable")
        found = shutil.which(self.binary)
        if not found:
            raise AudioUnavailable(
                "pw-record no encontrado; instalar PipeWire/pulseaudio-utils "
                "(media-sound/pipewire, media-sound/pulseaudio) y verificar el micrófono"
            )
        return found

    def start(self) -> None:
        if self._running:
            raise AudioError("ya se está grabando")
        binary = self._resolve_binary()
        cmd = [
            binary,
            "--rate",
            str(self.sample_rate),
            "--channels",
            str(self.channels),
            "--format",
            "s16",
            "-",
        ]
        factory = self._popen_factory or subprocess.Popen
        try:
            proc = factory(
                cmd,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                bufsize=0,
            )
        except FileNotFoundError as exc:
            raise AudioUnavailable("pw-record no encontrado") from exc
        except OSError as exc:
            raise AudioError(f"no se pudo iniciar pw-record: {type(exc).__name__}") from exc
        with self._lock:
            self._pcm = bytearray()
        self._proc = proc
        self._stop_flag.clear()
        self._cancel_flag.clear()
        self._done.clear()
        self._auto_reason = None
        self._got_voice = False
        self._speech_started = False
        self._last_voice_at = None
        self._cancelled = False
        self._started_at = self._clock()
        self._running = True
        thread = threading.Thread(
            target=self._read_loop, name="qviendo-audio-reader", daemon=True
        )
        self._thread = thread
        thread.start()

    def _terminate_proc(self, proc, hard: bool = False) -> None:
        if proc is None:
            return
        try:
            if proc.poll() is not None:
                return
        except Exception:
            pass
        try:
            if not hard and hasattr(proc, "send_signal"):
                proc.send_signal(signal.SIGINT)
            elif hasattr(proc, "terminate"):
                proc.terminate()
        except Exception:
            pass
        try:
            proc.wait(timeout=0.6)
            return
        except Exception:
            pass
        try:
            if hasattr(proc, "terminate"):
                proc.terminate()
            proc.wait(timeout=0.5)
            return
        except Exception:
            pass
        try:
            if hasattr(proc, "kill"):
                proc.kill()
            proc.wait(timeout=0.3)
        except Exception:
            pass

    def _read_loop(self) -> None:
        proc = self._proc
        try:
            stdout = getattr(proc, "stdout", None)
            if stdout is None:
                return
            while not self._stop_flag.is_set():
                try:
                    chunk = stdout.read(self.frame_bytes)
                except Exception:
                    break
                if not chunk:
                    break
                if self._cancel_flag.is_set() or self._stop_flag.is_set():
                    break
                with self._lock:
                    room = self.max_bytes - len(self._pcm)
                    if room <= 0:
                        self._auto_reason = "max_duration"
                        break
                    self._pcm.extend(chunk[:room])
                    total = len(self._pcm)
                now = self._clock()
                rms = pcm_rms(chunk[:room])
                if rms >= self.rms_threshold:
                    self._got_voice = True
                    self._speech_started = True
                    self._last_voice_at = now
                else:
                    if self._speech_started:
                        last = self._last_voice_at if self._last_voice_at is not None else self._started_at
                        if last is not None and (now - last) >= self.silence_seconds:
                            self._auto_reason = "silence"
                            break
                if (
                    self.no_voice_seconds is not None
                    and not self._got_voice
                    and self._started_at is not None
                    and (now - self._started_at) >= self.no_voice_seconds
                ):
                    self._auto_reason = "no_voice"
                    break
                if total >= self.max_bytes:
                    self._auto_reason = "max_duration"
                    break
        finally:
            if self._thread is not None and self._thread is not threading.current_thread():
                # normal loop/EOF/auto stop: terminate process
                pass
            self._terminate_proc(proc, hard=False)
            try:
                if getattr(proc, "stdout", None):
                    proc.stdout.close()
            except Exception:
                pass
            try:
                err_stream = getattr(proc, "stderr", None)
                if err_stream is not None and hasattr(err_stream, "close"):
                    err_stream.close()
            except Exception:
                pass
            self._running = False
            self._done.set()

    def wait(self, timeout: float | None = None) -> bool:
        """Wait until recording ends (stop/auto); returns True if finished."""
        return bool(self._done.wait(timeout=timeout))

    def _wipe(self) -> None:
        with self._lock:
            if self._pcm:
                self._pcm[:] = b"\x00" * len(self._pcm)
            self._pcm.clear()

    def stop(self) -> bytes:
        """Stop recording and return WAV bytes in RAM."""
        if self._proc is None and not self._running:
            raise AudioError("no hay grabación activa")
        self._stop_flag.set()
        proc = self._proc
        self._terminate_proc(proc, hard=False)
        thread = self._thread
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=2.0)
        self._done.set()
        self._proc = None
        self._thread = None
        self._running = False
        if self._cancelled or self._cancel_flag.is_set():
            self._wipe()
            raise AudioError("grabación cancelada")
        with self._lock:
            pcm = bytes(self._pcm)
        self._wipe()
        if self._auto_reason == "no_voice":
            raise AudioError("sin voz detectada (timeout de VAD)")
        if not pcm:
            raise AudioError("no se capturó audio")
        return pcm_to_wav(
            pcm,
            sample_rate=self.sample_rate,
            channels=self.channels,
            sample_width=self.sample_width,
        )

    def cancel(self) -> None:
        """Abort recording, kill pw-record and wipe buffers."""
        self._cancelled = True
        self._cancel_flag.set()
        self._stop_flag.set()
        proc = self._proc
        self._terminate_proc(proc, hard=True)
        thread = self._thread
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=2.0)
        self._done.set()
        self._proc = None
        self._thread = None
        self._running = False
        self._wipe()

    def __del__(self) -> None:  # pragma: no cover
        try:
            if self._proc is not None:
                self.cancel()
        except Exception:
            pass


__all__ = [
    "AudioError",
    "AudioRecorder",
    "AudioUnavailable",
    "CHANNELS",
    "MAX_SECONDS_DEFAULT",
    "SAMPLE_RATE",
    "SAMPLE_WIDTH",
    "pcm_rms",
    "pcm_to_wav",
]
