"""Small cancellable JSON HTTP client (stdlib only).

Cancellation is per-request/epoch: ``cancel()`` aborts ONLY the sockets/requests
currently in flight and marks those request states cancelled; new requests on
the same client start clean. A request also watches its optional
``cancel_event`` so an in-flight read/wait aborts promptly instead of waiting
for the full timeout.
"""
from __future__ import annotations

import base64
import http.client
import json
import socket
import threading
import time
from urllib.parse import urlparse


class HttpTransportError(RuntimeError):
    pass


class RequestCancelled(HttpTransportError):
    pass


class _RequestState:
    def __init__(self) -> None:
        self.cancelled = threading.Event()
        self._lock = threading.Lock()
        self.conn: http.client.HTTPConnection | None = None

    def set_conn(self, conn: http.client.HTTPConnection) -> bool:
        with self._lock:
            self.conn = conn
            already = self.cancelled.is_set()
        if already:
            self._close_conn(conn)
            return False
        return True

    def clear_conn(self) -> None:
        with self._lock:
            self.conn = None

    def cancel(self) -> None:
        self.cancelled.set()
        with self._lock:
            conn = self.conn
        if conn is not None:
            self._close_conn(conn)

    @staticmethod
    def _close_conn(conn: http.client.HTTPConnection) -> None:
        try:
            sock = getattr(conn, "sock", None)
            if sock is not None:
                try:
                    sock.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass
        except Exception:
            pass
        try:
            conn.close()
        except Exception:
            pass


class JsonHttpClient:
    def __init__(
        self,
        base_url: str,
        *,
        username: str | None = None,
        password: str | None = None,
        auth_header: str | None = None,
        timeout: float = 30.0,
    ) -> None:
        parsed = urlparse(base_url)
        if parsed.scheme not in ("http", "https") or not parsed.hostname:
            raise ValueError(f"invalid base_url: {base_url!r}")
        self.scheme = parsed.scheme
        self.host = parsed.hostname
        self.port = parsed.port or (443 if parsed.scheme == "https" else 80)
        self.base_path = parsed.path.rstrip("/")
        self.timeout = float(timeout)
        self._headers: dict[str, str] = {"Accept": "application/json"}
        if auth_header:
            self._headers["Authorization"] = auth_header
        elif username is not None and password is not None:
            token = base64.b64encode(f"{username}:{password}".encode()).decode()
            self._headers["Authorization"] = "Basic " + token
        self._lock = threading.Lock()
        self._active: set[_RequestState] = set()

    def cancel(self) -> None:
        """Cancel currently active requests only (never future requests)."""
        with self._lock:
            states = list(self._active)
        for st in states:
            st.cancel()

    def reset_cancel(self) -> None:
        """Compatibility no-op: cancellation is not sticky anymore."""
        return None

    def request(
        self,
        method: str,
        path: str,
        body=None,
        timeout: float | None = None,
        cancel_event: threading.Event | None = None,
        headers_extra: dict[str, str] | None = None,
    ) -> tuple[int, object]:
        if cancel_event is not None and cancel_event.is_set():
            raise RequestCancelled("request cancelled")
        # Serialize the body BEFORE registering watcher/state so a failing
        # json.dumps (non-serializable body) cannot leak an active request state.
        data = None
        headers = dict(self._headers)
        if headers_extra:
            headers.update(headers_extra)
        if body is not None:
            data = json.dumps(body, ensure_ascii=False).encode("utf-8")
            headers["Content-Type"] = "application/json"
        headers["Content-Length"] = str(len(data) if data is not None else 0)
        full_path = self.base_path + path
        eff_timeout = self.timeout if timeout is None else float(timeout)
        if self.scheme == "https":
            conn: http.client.HTTPConnection = http.client.HTTPSConnection(
                self.host, self.port, timeout=eff_timeout
            )
        else:
            conn = http.client.HTTPConnection(self.host, self.port, timeout=eff_timeout)

        state = _RequestState()
        stop_watch = threading.Event()
        watcher: threading.Thread | None = None
        try:
            with self._lock:
                self._active.add(state)
            if cancel_event is not None:
                def _watch() -> None:
                    # Poll is_set so any event-like object works (Event or combined).
                    while not stop_watch.is_set():
                        try:
                            if cancel_event.is_set():
                                state.cancel()
                                return
                        except Exception:
                            return
                        stop_watch.wait(0.01)

                watcher = threading.Thread(target=_watch, name="qviendo-http-cancel", daemon=True)
                watcher.start()

            def _was_cancelled() -> bool:
                return state.cancelled.is_set() or (
                    cancel_event is not None and cancel_event.is_set()
                )

            if not state.set_conn(conn):
                raise RequestCancelled("request cancelled")
            if _was_cancelled():
                raise RequestCancelled("request cancelled")
            try:
                conn.request(method, full_path, body=data, headers=headers)
                resp = conn.getresponse()
                raw = resp.read()
                status = int(resp.status)
            except (OSError, http.client.HTTPException) as exc:
                if _was_cancelled():
                    raise RequestCancelled("request cancelled") from exc
                raise HttpTransportError(f"HTTP transport error: {exc}") from exc
            if _was_cancelled():
                raise RequestCancelled("request cancelled")
        finally:
            stop_watch.set()
            if watcher is not None:
                watcher.join(timeout=0.05)
            state.clear_conn()
            try:
                conn.close()
            except Exception:
                pass
            with self._lock:
                self._active.discard(state)

        parsed = None
        if raw.strip():
            try:
                parsed = json.loads(raw.decode("utf-8", "replace"))
            except json.JSONDecodeError:
                parsed = {"raw": raw.decode("utf-8", "replace")[:2000]}
        return status, parsed


__all__ = ["HttpTransportError", "JsonHttpClient", "RequestCancelled"]
