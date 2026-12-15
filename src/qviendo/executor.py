"""Minimal executor against computer-use-linux (verified v0.7.68 MCP stdio surface).

P0 finding: CUL 0.7.68 exposes desktop input through its MCP stdio server
(`computer-use-linux mcp`) rather than ad-hoc click/type CLI subcommands. This
module wraps that MCP server with a tiny JSON-RPC stdio client and translates
qviendo protocol-1 actions to CUL tools.

Safety: the subprocess is launched with COMPUTER_USE_LINUX_ENABLE_SHELL=0,
COMPUTER_USE_LINUX_ENABLE_REPL=0 and COMPUTER_USE_LINUX_INDICATOR=0.
Tests must never send real input to user apps; use mocks or read-only doctor.
"""
from __future__ import annotations

import json
import os
import selectors
import shutil
import subprocess
import threading
import time
from pathlib import Path
from typing import Any

CUL_BINARY = "computer-use-linux"
MCP_PROTOCOL_VERSION = "2024-11-05"
CUL_ENV = {
    "COMPUTER_USE_LINUX_INDICATOR": "0",
    "COMPUTER_USE_LINUX_ENABLE_SHELL": "0",
    "COMPUTER_USE_LINUX_ENABLE_REPL": "0",
}
# Minimal allowlist passed to CUL; never inherit tokens/API keys/whole env.
CUL_ENV_ALLOWLIST = (
    "PATH",
    "HOME",
    "XDG_RUNTIME_DIR",
    "WAYLAND_DISPLAY",
    "DISPLAY",
    "SWAYSOCK",
    "XDG_SESSION_TYPE",
    "XDG_CURRENT_DESKTOP",
    "DBUS_SESSION_BUS_ADDRESS",
)


def build_cul_env(source: dict[str, str] | None = None) -> dict[str, str]:
    src = os.environ if source is None else source
    env = {k: src[k] for k in CUL_ENV_ALLOWLIST if k in src}
    env.update(CUL_ENV)
    return env


class ExecutorError(RuntimeError):
    pass


class CulNotInstalledError(ExecutorError):
    pass


class CulCallError(ExecutorError):
    pass


class ExecutorTimeout(ExecutorError):
    pass


class UnsupportedAction(ExecutorError):
    pass


class ExecutorAborted(ExecutorError):
    """Raised when a cancelable wait/abort event fires."""


def find_cul_binary() -> str | None:
    override = os.environ.get("QVIENDO_CUL_BIN")
    if override and Path(override).is_file() and os.access(override, os.X_OK):
        return override
    found = shutil.which(CUL_BINARY)
    if found:
        return found
    candidate = Path.home() / ".local" / "bin" / CUL_BINARY
    if candidate.is_file() and os.access(candidate, os.X_OK):
        return str(candidate)
    return None


class CulExecutor:
    """Persistent MCP stdio client for computer-use-linux."""

    def __init__(self, binary: str | None = None, timeout: float = 10.0) -> None:
        self.binary = binary or find_cul_binary()
        if not self.binary:
            raise CulNotInstalledError(
                "computer-use-linux no está instalado. Instalar binario prebuilt "
                "verificado en ~/.local/bin o `cargo install computer-use-linux --locked` "
                "(ver scripts/install-user.sh / docs/setup)."
            )
        self.timeout = float(timeout)
        self._proc: subprocess.Popen | None = None
        self._next_id = 1
        self._buf = b""

    # --- lifecycle ---
    def start(self) -> None:
        if self._proc is not None and self._proc.poll() is None:
            return
        env = build_cul_env()
        try:
            self._proc = subprocess.Popen(
                [self.binary, "mcp"],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                env=env,
                bufsize=0,
            )
        except OSError as exc:
            raise CulNotInstalledError(f"no se pudo ejecutar {self.binary}: {exc}") from exc
        self._next_id = 1
        self._buf = b""
        self._request(
            "initialize",
            {
                "protocolVersion": MCP_PROTOCOL_VERSION,
                "capabilities": {},
                "clientInfo": {"name": "qviendo", "version": "0.0.1"},
            },
        )
        self._notify("notifications/initialized", {})

    def close(self) -> None:
        proc, self._proc = self._proc, None
        if proc is None:
            return
        try:
            if proc.stdin:
                proc.stdin.close()
        except OSError:
            pass
        try:
            proc.wait(timeout=1.0)
        except Exception:
            try:
                proc.terminate()
                proc.wait(timeout=1.0)
            except Exception:
                proc.kill()
        for stream in (proc.stdout, proc.stderr):
            try:
                if stream:
                    stream.close()
            except OSError:
                pass

    def abort(self) -> None:
        """Immediate kill switch: kill the MCP subprocess without waiting."""
        proc, self._proc = self._proc, None
        if proc is None:
            return
        try:
            if proc.stdin:
                proc.stdin.close()
        except OSError:
            pass
        try:
            proc.kill()
        except Exception:
            pass
        for stream in (proc.stdout, proc.stderr):
            try:
                if stream:
                    stream.close()
            except OSError:
                pass

    def __enter__(self) -> "CulExecutor":
        self.start()
        return self

    def __exit__(self, *_exc) -> None:
        self.close()

    def __del__(self) -> None:  # pragma: no cover - cleanup best effort
        try:
            self.close()
        except Exception:
            pass

    # --- JSON-RPC stdio ---
    def _send(self, obj: dict) -> None:
        if self._proc is None or self._proc.stdin is None:
            raise ExecutorError("CUL MCP server not started")
        data = (json.dumps(obj, ensure_ascii=False) + "\n").encode("utf-8")
        try:
            self._proc.stdin.write(data)
            self._proc.stdin.flush()
        except OSError as exc:
            raise ExecutorError(f"failed writing to CUL MCP: {exc}") from exc

    def _notify(self, method: str, params: dict) -> None:
        self._send({"jsonrpc": "2.0", "method": method, "params": params})

    def _read_line(self, deadline: float) -> bytes:
        if self._proc is None or self._proc.stdout is None:
            raise ExecutorError("CUL MCP server not started")
        fd = self._proc.stdout.fileno()
        sel = selectors.DefaultSelector()
        sel.register(fd, selectors.EVENT_READ)
        try:
            while b"\n" not in self._buf:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise ExecutorTimeout("timeout waiting for CUL MCP response")
                events = sel.select(timeout=remaining)
                if not events:
                    raise ExecutorTimeout("timeout waiting for CUL MCP response")
                chunk = os.read(fd, 65536)
                if not chunk:
                    raise CulCallError("CUL MCP server closed stdout")
                self._buf += chunk
        finally:
            sel.close()
        line, self._buf = self._buf.split(b"\n", 1)
        return line

    def _request(self, method: str, params: dict, timeout: float | None = None) -> Any:
        rid = self._next_id
        self._next_id += 1
        self._send({"jsonrpc": "2.0", "id": rid, "method": method, "params": params})
        deadline = time.monotonic() + (self.timeout if timeout is None else timeout)
        while True:
            line = self._read_line(deadline).strip()
            if not line:
                continue
            try:
                msg = json.loads(line.decode("utf-8", "replace"))
            except json.JSONDecodeError:
                continue
            if msg.get("id") != rid:
                # Notification or unrelated response; ignore.
                continue
            if "error" in msg:
                raise CulCallError(f"CUL MCP error: {msg['error']}")
            return msg.get("result")

    def list_tools(self, timeout: float | None = None) -> list[dict]:
        """Return the real CUL MCP tools/list payload (used by fixtures/tests)."""
        if self._proc is None:
            self.start()
        result = self._request("tools/list", {}, timeout=timeout)
        if isinstance(result, dict):
            tools = result.get("tools")
            if isinstance(tools, list):
                return tools
        return []

    def call_tool(self, name: str, arguments: dict, timeout: float | None = None) -> dict:
        if self._proc is None:
            self.start()
        result = self._request(
            "tools/call",
            {"name": name, "arguments": arguments},
            timeout=timeout,
        )
        return self._unwrap_result(result)

    @staticmethod
    def _unwrap_result(result: Any) -> dict:
        if not isinstance(result, dict):
            return {"raw": result}
        texts: list[str] = []
        content = result.get("content") or []
        for item in content:
            if isinstance(item, dict) and item.get("type") == "text":
                texts.append(str(item.get("text", "")))
        parsed: Any = None
        if texts:
            joined = "\n".join(texts)
            try:
                parsed = json.loads(joined)
            except json.JSONDecodeError:
                parsed = {"text": joined}
        out: dict = {"ok": not bool(result.get("isError")), "result": parsed}
        if result.get("isError"):
            out["error"] = parsed
        return out

    # --- action translation ---
    @staticmethod
    def translate_action(action: dict) -> tuple[str, dict]:
        """Translate a protocol-1 action to (CUL tool name, arguments)."""
        atype = action.get("type")
        if atype in ("click", "double_click", "right_click"):
            if action.get("modifiers"):
                raise UnsupportedAction(
                    "click.modifiers is not supported by CUL click (reject in actions.py)"
                )
            args: dict[str, Any] = {
                "x": int(round(action["x"])),
                "y": int(round(action["y"])),
            }
            if atype == "right_click":
                args["button"] = "right"
            else:
                args["button"] = action.get("button", "left")
            if atype == "double_click":
                args["click_count"] = 2
            return "click", args
        if atype == "drag":
            if "duration_ms" in action:
                raise UnsupportedAction(
                    "drag.duration_ms is not supported by CUL drag (reject in actions.py)"
                )
            if action.get("button", "left") != "left":
                raise UnsupportedAction("CUL drag only supports the left button")
            src, dst = action["from"], action["to"]
            return "drag", {
                "start_x": int(round(src[0])),
                "start_y": int(round(src[1])),
                "end_x": int(round(dst[0])),
                "end_y": int(round(dst[1])),
            }
        if atype == "type_text":
            return "type_text", {"text": action["text"]}
        if atype == "press_key":
            args = {"key": action["keys"]}
            # Contract `target?` maps to CUL press_key `title` substring.
            if action.get("target"):
                args["title"] = action["target"]
            return "press_key", args
        if atype == "scroll":
            amount = int(action.get("amount", 1))
            return "scroll", {
                "x": int(round(action["x"])),
                "y": int(round(action["y"])),
                "direction": action["direction"],
                "pages": max(0.2, amount / 5.0),
            }
        if atype in ("ask_confirm", "done", "annotate"):
            raise UnsupportedAction(f"action {atype!r} is handled outside the executor")
        raise UnsupportedAction(f"unknown or unsupported action type: {atype!r}")

    @staticmethod
    def wait_cancelable(
        ms: int,
        abort_event: threading.Event | None = None,
        sleep=None,
        step_s: float = 0.05,
    ) -> dict:
        """Wait in <=50 ms slices, checking abort_event each slice."""
        sleep = sleep or time.sleep
        remaining = max(0, int(ms)) / 1000.0
        while remaining > 0:
            if abort_event is not None and abort_event.is_set():
                raise ExecutorAborted("wait aborted by kill/pause event")
            chunk = min(step_s, remaining)
            sleep(chunk)
            remaining -= chunk
        if abort_event is not None and abort_event.is_set():
            raise ExecutorAborted("wait aborted by kill/pause event")
        return {"ok": True, "waited_ms": int(ms)}

    def execute_action(
        self,
        action: dict,
        timeout: float | None = None,
        abort_event: threading.Event | None = None,
    ) -> dict:
        atype = action.get("type")
        if atype == "wait":
            return self.wait_cancelable(int(action.get("ms", 0)), abort_event=abort_event)
        tool, args = self.translate_action(action)
        result = self.call_tool(tool, args, timeout=timeout)
        result["tool"] = tool
        result["arguments"] = args
        return result


__all__ = [
    "CUL_BINARY",
    "CUL_ENV",
    "CUL_ENV_ALLOWLIST",
    "CulCallError",
    "CulExecutor",
    "CulNotInstalledError",
    "ExecutorAborted",
    "ExecutorError",
    "ExecutorTimeout",
    "UnsupportedAction",
    "build_cul_env",
    "find_cul_binary",
]
