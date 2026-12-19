import io
import math
import os
import struct
import subprocess
import tempfile
import threading
import time
import unittest
import wave
from pathlib import Path
from unittest import mock

from qviendo.audio import (
    AudioError,
    AudioRecorder,
    AudioUnavailable,
    pcm_rms,
    pcm_to_wav,
)


def tone_pcm(seconds=0.1, rate=16000, amp=4000, freq=440.0):
    n = int(rate * seconds)
    samples = []
    for i in range(n):
        samples.append(int(amp * math.sin(2 * math.pi * freq * i / rate)))
    return struct.pack("<" + "h" * n, *samples)


def silence_pcm(seconds=0.05, rate=16000):
    return b"\x00\x00" * int(rate * seconds)


class FakeClock:
    def __init__(self, step=0.05, start=100.0):
        self.t = start
        self.step = step

    def __call__(self):
        return self.t

    def advance(self, dt=None):
        self.t += self.step if dt is None else dt


class FakeStdout:
    def __init__(self, chunks, proc=None, clock=None, block=False):
        self.chunks = list(chunks)
        self.proc = proc
        self.clock = clock
        self.block = block
        self.closed = False

    def read(self, n):
        if self.block:
            if self.proc is not None:
                self.proc._unblock.wait(2.0)
            return b""
        if self.clock is not None:
            self.clock.advance()
        if not self.chunks:
            if self.proc is not None:
                self.proc._eof = True
            return b""
        data = self.chunks.pop(0)
        if len(data) > n:
            self.chunks.insert(0, data[n:])
            return data[:n]
        return data

    def close(self):
        self.closed = True


class FakeProc:
    def __init__(self, chunks=(), *, clock=None, block=False):
        self._unblock = threading.Event()
        self._eof = False
        self.returncode = None
        self.terminated = False
        self.killed = False
        self.signals = []
        self.stdout = FakeStdout(chunks, proc=self, clock=clock, block=block)
        self.stderr = io.BytesIO()

    def poll(self):
        return self.returncode

    def send_signal(self, sig):
        self.signals.append(sig)
        self.terminated = True
        self.returncode = 0
        self._unblock.set()

    def terminate(self):
        self.terminated = True
        self.returncode = 0
        self._unblock.set()

    def kill(self):
        self.killed = True
        self.terminated = True
        self.returncode = -9
        self._unblock.set()

    def wait(self, timeout=None):
        if self.returncode is None and (self._eof or self.terminated or self.killed):
            self.returncode = 0
        if self.returncode is None:
            raise TimeoutError("still running")
        return self.returncode


class TestAudio(unittest.TestCase):
    def test_pcm_to_wav_valid_header_and_duration(self):
        pcm = tone_pcm(0.25)
        wav = pcm_to_wav(pcm)
        self.assertTrue(wav.startswith(b"RIFF"))
        self.assertIn(b"WAVE", wav[:16])
        with wave.open(io.BytesIO(wav), "rb") as wf:
            self.assertEqual(wf.getnchannels(), 1)
            self.assertEqual(wf.getsampwidth(), 2)
            self.assertEqual(wf.getframerate(), 16000)
            self.assertEqual(wf.getnframes(), len(pcm) // 2)
            self.assertEqual(wf.readframes(wf.getnframes()), pcm)

    def test_record_fake_pw_record_wav_in_ram_no_disk(self):
        pcm = tone_pcm(0.15)
        proc = FakeProc([pcm, b""])
        cmds = []
        popen_kwargs = {}

        def factory(cmd, **kwargs):
            cmds.append(list(cmd))
            popen_kwargs.update(kwargs)
            return proc

        rec = AudioRecorder(popen_factory=factory, max_seconds=2.0)
        with tempfile.TemporaryDirectory() as td:
            old = os.getcwd()
            os.chdir(td)
            try:
                rec.start()
                self.assertTrue(rec.wait(2.0))
                wav = rec.stop()
                self.assertEqual(os.listdir(td), [])
            finally:
                os.chdir(old)
        self.assertEqual(
            cmds[0],
            ["pw-record", "--rate", "16000", "--channels", "1", "--format", "s16", "-"],
        )
        with wave.open(io.BytesIO(wav), "rb") as wf:
            self.assertEqual(wf.getnchannels(), 1)
            self.assertEqual(wf.getframerate(), 16000)
            self.assertEqual(wf.readframes(wf.getnframes()), pcm)
        self.assertTrue(proc.terminated)
        self.assertEqual(rec.pcm_size(), 0)
        self.assertIs(popen_kwargs.get("stdout"), subprocess.PIPE)
        self.assertIs(popen_kwargs.get("stderr"), subprocess.DEVNULL)

    def test_max_seconds_trims_audio_and_auto_stops(self):
        pcm = tone_pcm(1.0)  # > max
        proc = FakeProc([pcm])
        rec = AudioRecorder(popen_factory=lambda cmd, **kw: proc, max_seconds=0.1)
        rec.start()
        self.assertTrue(rec.wait(2.0))
        self.assertEqual(rec.auto_reason, "max_duration")
        wav = rec.stop()
        with wave.open(io.BytesIO(wav), "rb") as wf:
            frames = wf.getnframes()
        self.assertLessEqual(frames, int(16000 * 0.1) + 100)
        self.assertGreater(frames, 0)

    def test_vad_silence_cuts_after_voice(self):
        clock = FakeClock(step=0.05)
        voice = tone_pcm(0.05)
        silent = silence_pcm(0.05)
        chunks = [voice, voice] + [silent] * 10
        proc = FakeProc(chunks, clock=clock)
        rec = AudioRecorder(
            popen_factory=lambda cmd, **kw: proc,
            clock=clock,
            max_seconds=5.0,
            silence_seconds=0.2,
            rms_threshold=200.0,
            frame_ms=50,
        )
        rec.start()
        self.assertTrue(rec.wait(2.0))
        self.assertEqual(rec.auto_reason, "silence")
        wav = rec.stop()
        with wave.open(io.BytesIO(wav), "rb") as wf:
            dur = wf.getnframes() / wf.getframerate()
        self.assertGreater(dur, 0.05)
        self.assertLess(dur, 0.6)

    def test_vad_no_voice_aborts_and_wipes(self):
        clock = FakeClock(step=0.05)
        proc = FakeProc([silence_pcm(0.05)] * 10, clock=clock)
        rec = AudioRecorder(
            popen_factory=lambda cmd, **kw: proc,
            clock=clock,
            max_seconds=2.0,
            no_voice_seconds=0.2,
            rms_threshold=200.0,
        )
        rec.start()
        self.assertTrue(rec.wait(2.0))
        self.assertEqual(rec.auto_reason, "no_voice")
        with self.assertRaises(AudioError) as cm:
            rec.stop()
        self.assertIn("sin voz", str(cm.exception))
        self.assertEqual(rec.pcm_size(), 0)

    def test_cancel_kills_blocking_process_and_wipes(self):
        proc = FakeProc([], block=True)
        rec = AudioRecorder(popen_factory=lambda cmd, **kw: proc)
        rec.start()
        time.sleep(0.05)
        rec.cancel()
        self.assertTrue(proc.terminated or proc.killed)
        self.assertFalse(rec.is_recording)
        self.assertEqual(rec.pcm_size(), 0)
        self.assertFalse(rec._done.is_set() is False)
        with self.assertRaises(AudioError):
            rec.stop()

    def test_missing_pw_record_clear_error(self):
        rec = AudioRecorder()
        with mock.patch("qviendo.audio.shutil.which", return_value=None):
            with self.assertRaises(AudioUnavailable) as cm:
                rec.start()
        self.assertIn("pw-record", str(cm.exception))
        self.assertFalse(rec.is_recording)

    def test_pcm_rms(self):
        self.assertEqual(pcm_rms(b"\x00\x00" * 100), 0.0)
        self.assertGreater(pcm_rms(tone_pcm(0.05, amp=4000)), 1000.0)
        self.assertEqual(pcm_rms(b""), 0.0)


if __name__ == "__main__":
    unittest.main()
