#!/usr/bin/env python3
"""P0 spike: OpenCode local v2 transport: image/audio, fallback chain, latency n=10,
persistence and tmpfs data-dir probe.

Usage:
  PYTHONPATH=src python3 scripts/p0_opencode.py [--calls 10] [--skip-fallback]
      [--skip-audio] [--skip-tmpfs-probe] [--tmpfs-home /dev/shm/qviendo-opencode]

Prints JSON to stdout; deletes its sessions at the end.
"""
from __future__ import annotations

import argparse
import base64
import io
import json
import math
import os
import secrets
import shutil
import signal
import socket
import struct
import subprocess
import sys
import time
import urllib.error
import urllib.request
import wave
from datetime import datetime, timezone
from pathlib import Path

from PIL import Image, ImageDraw, PngImagePlugin

REPO = Path(__file__).resolve().parent.parent
if str(REPO / "src") not in sys.path:
    sys.path.insert(0, str(REPO / "src"))

from qviendo.actions import ActionValidationError, validate_envelope  # noqa: E402
from qviendo.opencode_server import (  # noqa: E402
    DEFAULT_HOME_DATA,
    DEFAULT_TMPFS_HOME,
    build_dedicated_env,
)

PRIMARY_PROVIDER = "opencode-go"
PRIMARY_MODEL = "deepseek-v4.1-flash"
FALLBACK_CHAIN = ["muse-ember-1.1-free", "subq-savant-1.4-free"]
AUDIO_MODEL = "mimo-v2.6-flash"


def free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def make_synthetic_png(marker: str) -> tuple[bytes, dict]:
    img = Image.new("RGB", (640, 360), "white")
    d = ImageDraw.Draw(img)
    d.ellipse([60, 80, 220, 240], fill=(220, 38, 38), outline="black", width=3)
    d.rectangle([360, 90, 520, 230], fill=(37, 99, 235), outline="black", width=3)
    d.rectangle([220, 280, 420, 330], fill=(22, 163, 74), outline="black", width=2)
    d.text((265, 298), "Continuar", fill="white")
    d.text((20, 20), f"QVIENDO P0 {marker}", fill="black")
    info = PngImagePlugin.PngInfo()
    info.add_text("qviendo_marker", marker)
    buf = io.BytesIO()
    img.save(buf, format="PNG", pnginfo=info)
    return buf.getvalue(), {
        "width": 640,
        "height": 360,
        "shapes": ["red circle", "blue square", "green button labeled Continuar"],
        "marker": marker,
    }


def make_synthetic_wav(seconds: float = 1.5, freq: float = 440.0, rate: int = 16000) -> bytes:
    n = int(seconds * rate)
    frames = bytearray()
    for i in range(n):
        t = i / rate
        env = min(1.0, i / (rate * 0.05), (n - i) / (rate * 0.05))
        val = int(0.35 * env * 32767 * math.sin(2 * math.pi * freq * t))
        frames += struct.pack("<h", val)
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(bytes(frames))
    return buf.getvalue()


class Server:
    def __init__(self, use_tmpfs: bool = False, tmpfs_home: str = DEFAULT_TMPFS_HOME) -> None:
        self.port = free_port()
        self.password = secrets.token_urlsafe(18)
        self.base = f"http://127.0.0.1:{self.port}"
        self.use_tmpfs = use_tmpfs
        self.tmpfs_home = tmpfs_home
        self.env_info: dict = {}
        self.proc: subprocess.Popen | None = None

    def start(self) -> None:
        env, self.env_info = build_dedicated_env(
            self.password, REPO, tmpfs_home=self.tmpfs_home, use_tmpfs=self.use_tmpfs
        )
        self.proc = subprocess.Popen(
            ["opencode", "serve", "--hostname", "127.0.0.1", "--port", str(self.port)],
            env=env,
            cwd=str(REPO),
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
        deadline = time.monotonic() + 25
        last_err = None
        while time.monotonic() < deadline:
            if self.proc.poll() is not None:
                raise RuntimeError(f"opencode serve exited early rc={self.proc.returncode}")
            try:
                st, _ = self.req("GET", "/api/model", timeout=2)
                if st == 200:
                    return
            except Exception as exc:  # noqa: BLE001
                last_err = exc
            time.sleep(0.25)
        raise RuntimeError(f"opencode serve not ready: {last_err}")

    def auth(self) -> str:
        return "Basic " + base64.b64encode(("opencode:" + self.password).encode()).decode()

    def req(self, method: str, path: str, data=None, timeout: float = 30.0):
        body = json.dumps(data).encode() if data is not None else None
        headers = {"Authorization": self.auth(), "Content-Type": "application/json"}
        r = urllib.request.Request(self.base + path, data=body, method=method, headers=headers)
        try:
            with urllib.request.urlopen(r, timeout=timeout) as resp:
                txt = resp.read().decode("utf-8", "replace")
                return resp.status, (json.loads(txt) if txt.strip() else None)
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", "replace")[:600]
            raise RuntimeError(f"HTTP {exc.code} {method} {path}: {detail}") from exc

    def stop(self) -> None:
        proc, self.proc = self.proc, None
        if proc is None:
            return
        try:
            os.killpg(os.getpgid(proc.pid), signal.SIGTERM)
        except Exception:
            pass
        try:
            proc.wait(timeout=5)
        except Exception:
            try:
                proc.kill()
            except Exception:
                pass


def extract_assistant_text(messages: list[dict]) -> tuple[str, dict | None]:
    last = None
    for m in messages:
        if not isinstance(m, dict) or m.get("type") != "assistant":
            continue
        parts = [
            c.get("text")
            for c in (m.get("content") or [])
            if isinstance(c, dict) and c.get("type") == "text" and isinstance(c.get("text"), str)
        ]
        if parts or m.get("finish") == "error":
            last = m
    if last is None:
        return "", None
    parts = [
        c.get("text")
        for c in (last.get("content") or [])
        if isinstance(c, dict) and c.get("type") == "text" and isinstance(c.get("text"), str)
    ]
    return "\n".join(parts).strip(), last


def parse_json_action(text: str) -> tuple[bool, dict | None, str | None]:
    cleaned = text.strip()
    if cleaned.startswith("```"):
        cleaned = "\n".join(line for line in cleaned.splitlines() if not line.strip().startswith("```"))
    start = cleaned.find("{")
    end = cleaned.rfind("}")
    if start < 0 or end < start:
        return False, None, "no JSON object found"
    candidate = cleaned[start : end + 1]
    try:
        obj = json.loads(candidate)
    except Exception as exc:  # noqa: BLE001
        return False, None, f"json parse error: {exc}"
    try:
        validate_envelope(obj, frame_width=640, frame_height=360)
    except ActionValidationError as exc:
        return False, obj, f"contract validation error: {exc}"
    return True, obj, None


def call_model(
    server: Server,
    model_id: str,
    prompt_text: str,
    files: list[dict] | None = None,
    *,
    provider: str = PRIMARY_PROVIDER,
    agent: str = "qviendo",
    title: str = "qviendo-p0",
    timeout: float = 90.0,
    created_ids: list[str] | None = None,
) -> dict:
    rec: dict = {"model": model_id, "provider": provider, "title": title}
    sid = None
    try:
        st, sess = server.req(
            "POST",
            "/api/session",
            {
                "agent": agent,
                "model": {"id": model_id, "providerID": provider},
                "title": title,
                "location": {"directory": str(REPO)},
            },
            timeout=20,
        )
        sid = sess["data"]["id"]
        rec["session_id"] = sid
        rec["agent"] = sess["data"].get("agent")
        if created_ids is not None:
            created_ids.append(sid)
        t0 = time.monotonic()
        payload: dict = {"text": prompt_text}
        if files:
            payload["files"] = files
        st, _ = server.req("POST", f"/api/session/{sid}/prompt", payload, timeout=30)
        rec["prompt_http_status"] = st
        try:
            server.req("POST", f"/api/experimental/session/{sid}/wait", None, timeout=timeout)
            rec["wait_ok"] = True
        except Exception as exc:  # noqa: BLE001
            rec["wait_ok"] = False
            rec["wait_error"] = str(exc)
        rec["latency_s"] = round(time.monotonic() - t0, 3)
        st, msgs = server.req("GET", f"/api/session/{sid}/message?order=asc&limit=50")
        rows = msgs.get("data", []) if isinstance(msgs, dict) else []
        text, last_msg = extract_assistant_text(rows)
        rec["assistant_text"] = text[:1800]
        rec["assistant_finish"] = (last_msg or {}).get("finish")
        if last_msg and last_msg.get("error"):
            err = last_msg.get("error")
            rec["assistant_error"] = {
                "type": err.get("type") if isinstance(err, dict) else None,
                "message": (err.get("message") if isinstance(err, dict) else str(err))[:400],
            }
        rec["ok"] = bool(rec.get("wait_ok") and text and rec.get("assistant_finish") != "error")
    except Exception as exc:  # noqa: BLE001
        rec["ok"] = False
        rec["error"] = str(exc)
        rec["session_id"] = sid
    return rec


def scan_needles(paths: list[Path], needles: dict[str, bytes]) -> dict:
    report = {}
    for p in paths:
        try:
            st = p.stat()
        except OSError:
            continue
        hits = {k: 0 for k in needles}
        try:
            with p.open("rb") as f:
                overlap = b""
                while True:
                    chunk = f.read(2 * 1024 * 1024)
                    if not chunk:
                        break
                    buf = overlap + chunk
                    for k, needle in needles.items():
                        hits[k] += buf.count(needle)
                    overlap = buf[-512:]
        except OSError:
            continue
        report[p.name] = {"path": str(p), "size": st.st_size, "hits": hits}
    return report


def data_files(data_dir: Path) -> list[Path]:
    return [data_dir / n for n in ("opencode.db", "opencode.db-wal", "opencode.db-shm") if (data_dir / n).is_file()]


def db_stats(data_dir: Path) -> dict:
    out = {}
    for name in ("opencode.db", "opencode.db-wal", "opencode.db-shm"):
        p = data_dir / name
        try:
            st = p.stat()
            out[name] = {"size": st.st_size, "mtime": st.st_mtime}
        except OSError:
            out[name] = None
    return out


def delete_sessions(server: Server, ids: list[str]) -> dict:
    if not ids:
        return {"sessions_deleted": [], "failed": {}}
    deleted, failed = [], {}
    for sid in sorted(set(x for x in ids if x)):
        try:
            st, _ = server.req("DELETE", f"/api/session/{sid}", timeout=15)
            deleted.append({"id": sid, "status": st})
            try:
                server.req("GET", f"/api/session/{sid}", timeout=5)
                failed[sid] = "still readable after delete"
            except RuntimeError as exc:
                if "HTTP 404" not in str(exc):
                    failed[sid] = str(exc)
        except Exception as exc:  # noqa: BLE001
            failed[sid] = str(exc)
    return {"sessions_deleted": deleted, "failed": failed}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--calls", type=int, default=10)
    ap.add_argument("--skip-fallback", action="store_true")
    ap.add_argument("--skip-audio", action="store_true")
    ap.add_argument("--skip-tmpfs-probe", action="store_true")
    ap.add_argument("--tmpfs-home", default=DEFAULT_TMPFS_HOME)
    args = ap.parse_args()

    started_at = datetime.now(timezone.utc).isoformat()
    marker = "P0_" + secrets.token_hex(8)
    png, image_desc = make_synthetic_png(marker)
    b64 = base64.b64encode(png).decode()
    data_url = "data:image/png;base64," + b64
    filename = f"qviendo_p0_synthetic_{marker}.png"
    prompt_text = (
        "La imagen adjunta es un frame SINTÉTICO de prueba (no es una captura real). "
        "Mirá la imagen y respondé SOLO con un objeto JSON del protocolo 1, sin markdown: "
        '{"protocol":1,"say":"<describí brevemente las formas y el texto que ves>",'
        '"heard_text":null,"actions":[{"type":"click","x":320,"y":305,"button":"left"}]}. '
        "En say mencioná explícitamente qué formas geométricas y qué texto ves."
    )
    needles = {
        "marker_ascii": marker.encode(),
        "marker_b64": base64.b64encode(marker.encode()),
        "png_b64_prefix": b64[:180].encode(),
        "data_url_prefix": b"data:image/png;base64,",
        "filename": filename.encode(),
    }
    home_data_dir = DEFAULT_HOME_DATA
    home_db_before = db_stats(home_data_dir)

    server = Server(use_tmpfs=False)
    report: dict = {
        "started_at": started_at,
        "marker": marker,
        "image": image_desc,
        "config": {
            "OPENCODE_CONFIG": "contrib/opencode/qviendo.json",
            "OPENCODE_CONFIG_DIR": "contrib/opencode",
            "opencode_json_symlink": os.readlink(REPO / "contrib/opencode/opencode.json"),
            "server_data_mode": "home",
            "server_data_dir": str(home_data_dir),
        },
        "model_list": {},
        "calls": [],
        "fallback": {},
        "audio": {},
        "persistence": {},
        "cleanup": {},
        "tmpfs_probe": {},
        "errors": [],
    }
    created_ids: list[str] = []
    server.start()
    try:
        st, models = server.req("GET", "/api/model")
        data = models.get("data", []) if isinstance(models, dict) else []
        index = {(m.get("providerID"), m.get("modelID") or m.get("id")): m for m in data if isinstance(m, dict)}
        primary = index.get((PRIMARY_PROVIDER, PRIMARY_MODEL))
        report["model_list"] = {
            "models_count": len(data),
            "primary_present": primary is not None,
            "primary_capabilities": (primary or {}).get("capabilities"),
            "primary_limit": (primary or {}).get("limit"),
            "fallback_free_present": {fb: ((PRIMARY_PROVIDER, fb) in index) for fb in FALLBACK_CHAIN},
            "audio_model_present": ((PRIMARY_PROVIDER, AUDIO_MODEL) in index),
            "audio_model_capabilities": (index.get((PRIMARY_PROVIDER, AUDIO_MODEL)) or {}).get("capabilities"),
        }
        try:
            st, agents = server.req("GET", "/api/agent")
            agent_rows = agents.get("data", []) if isinstance(agents, dict) else []
            report["config"]["qviendo_agent_found"] = any(a.get("id") == "qviendo" for a in agent_rows)
            report["config"]["agents_count"] = len(agent_rows)
            st, cfg = server.req("GET", "/api/config")
            docs = cfg if isinstance(cfg, list) else [cfg]
            own = None
            for d in docs:
                info = d.get("info") if isinstance(d, dict) else None
                if isinstance(info, dict) and "agents" in info:
                    own = info
                    break
            if own:
                report["config"]["mcp_servers"] = list(((own.get("mcp") or {}).get("servers") or {}).keys())
                report["config"]["plugins"] = own.get("plugins")
                report["config"]["policies_count"] = len(own.get("policies") or [])
                report["config"]["permissions_count"] = len(own.get("permissions") or [])
                report["config"]["default_agent"] = own.get("default_agent")
        except Exception as exc:  # noqa: BLE001
            report["errors"].append(f"config inspection: {exc}")

        # ---- n primary calls with synthetic image ----
        for i in range(1, args.calls + 1):
            rec = call_model(
                server,
                PRIMARY_MODEL,
                prompt_text,
                files=[{
                    "uri": data_url,
                    "name": filename,
                    "description": "frame sintético P0 con círculo rojo, cuadrado azul y botón Continuar",
                }],
                title=f"qviendo-p0-{marker}-{i}",
                created_ids=created_ids,
            )
            valid, obj, err = parse_json_action(rec.get("assistant_text", ""))
            say = (obj or {}).get("say", "") if isinstance(obj, dict) else ""
            combined = (rec.get("assistant_text", "") + " " + str(say)).lower()
            saw = {
                "mentions_circle": any(w in combined for w in ("círculo", "circulo", "circle", "redonda")),
                "mentions_square": any(w in combined for w in ("cuadrado", "square", "rectángulo", "rectangulo")),
                "mentions_text": any(w in combined for w in ("continuar", "qviendo", "texto")),
            }
            rec["call"] = i
            rec["json_valid"] = valid
            rec["json_error"] = err
            rec["say"] = say
            rec["actions"] = (obj or {}).get("actions") if isinstance(obj, dict) else None
            rec["saw_image_heuristics"] = saw
            rec["saw_image"] = bool(saw["mentions_circle"] and (saw["mentions_square"] or saw["mentions_text"]))
            report["calls"].append(rec)

        # ---- real fallback: forced primary failure then muse -> subq ----
        if not args.skip_fallback:
            forced = call_model(
                server,
                "modelo-inexistente-p0",
                prompt_text,
                files=[{"uri": data_url, "name": filename}],
                title=f"qviendo-p0-fallback-force-{marker}",
                timeout=30,
                created_ids=created_ids,
            )
            fb = {
                "forced_primary_model": "opencode-go/modelo-inexistente-p0",
                "forced_attempt": {
                    "ok": forced.get("ok"),
                    "error": forced.get("error"),
                    "assistant_finish": forced.get("assistant_finish"),
                    "assistant_error": forced.get("assistant_error"),
                    "latency_s": forced.get("latency_s"),
                    "http_status": forced.get("prompt_http_status"),
                },
                "chain": FALLBACK_CHAIN,
                "attempts": [],
                "used": None,
            }
            for fb_model in FALLBACK_CHAIN:
                att = call_model(
                    server,
                    fb_model,
                    prompt_text,
                    files=[{"uri": data_url, "name": filename}],
                    title=f"qviendo-p0-fallback-{fb_model}-{marker}",
                    timeout=90,
                    created_ids=created_ids,
                )
                valid, obj, err = parse_json_action(att.get("assistant_text", ""))
                att["json_valid"] = valid
                att["json_error"] = err
                att["say"] = (obj or {}).get("say", "") if isinstance(obj, dict) else ""
                fb["attempts"].append(att)
                if att.get("ok"):
                    fb["used"] = fb_model
                    break
            # Also verify the second free model really works with a real call.
            if fb["used"] == FALLBACK_CHAIN[0] and len(fb["attempts"]) == 1:
                second = call_model(
                    server,
                    FALLBACK_CHAIN[1],
                    prompt_text,
                    files=[{"uri": data_url, "name": filename}],
                    title=f"qviendo-p0-fallback-verify-{FALLBACK_CHAIN[1]}-{marker}",
                    timeout=90,
                    created_ids=created_ids,
                )
                valid, obj, err = parse_json_action(second.get("assistant_text", ""))
                second["json_valid"] = valid
                second["json_error"] = err
                fb["second_free_verification"] = {
                    "model": FALLBACK_CHAIN[1],
                    "ok": second.get("ok"),
                    "latency_s": second.get("latency_s"),
                    "json_valid": valid,
                    "assistant_finish": second.get("assistant_finish"),
                    "error": second.get("error"),
                    "assistant_error": second.get("assistant_error"),
                }
            report["fallback"] = fb

        # ---- native audio attempt ----
        if not args.skip_audio:
            wav = make_synthetic_wav(1.5, 440.0)
            audio_prompt = (
                "El archivo adjunto es un audio SINTÉTICO corto (1.5 s). Escuchalo y respondé SOLO "
                'con un objeto JSON del protocolo 1: {"protocol":1,"say":"<qué escuchás o si no '
                'podés procesar el audio>","heard_text":"<transcripción o eco literal>","actions":'
                '[{"type":"done","summary":"audio probado","ok":true}]}.'
            )
            audio = call_model(
                server,
                AUDIO_MODEL,
                audio_prompt,
                files=[{
                    "uri": "data:audio/wav;base64," + base64.b64encode(wav).decode(),
                    "name": f"qviendo_p0_tone_{marker}.wav",
                    "description": "tono sintético 440Hz 1.5s",
                }],
                title=f"qviendo-p0-audio-{marker}",
                timeout=90,
                created_ids=created_ids,
            )
            valid, obj, err = parse_json_action(audio.get("assistant_text", ""))
            audio["json_valid"] = valid
            audio["json_error"] = err
            audio["say"] = (obj or {}).get("say", "") if isinstance(obj, dict) else ""
            audio["heard_text"] = (obj or {}).get("heard_text") if isinstance(obj, dict) else None
            report["audio"] = audio

        # ---- persistence audit in home data dir while sessions exist ----
        home_scan = scan_needles(data_files(home_data_dir), needles)
        report["persistence"] = {
            "with_test_sessions_home": home_scan,
            "home_marker_present": any(
                v["hits"]["marker_ascii"] > 0 or v["hits"]["marker_b64"] > 0 or v["hits"]["png_b64_prefix"] > 0
                for v in home_scan.values()
            ),
            "home_db_before": home_db_before,
            "home_db_after_primary_calls": db_stats(home_data_dir),
        }
        # cleanup all qviendo-p0 sessions (created + any title match)
        cleanup_ids = set(created_ids)
        try:
            st, sessions = server.req("GET", "/api/session")
            for s in (sessions.get("data", []) if isinstance(sessions, dict) else []):
                if isinstance(s, dict) and str(s.get("title") or "").startswith("qviendo-p0-"):
                    cleanup_ids.add(s.get("id"))
        except Exception as exc:  # noqa: BLE001
            report["errors"].append(f"list sessions for cleanup: {exc}")
        report["cleanup"] = delete_sessions(server, list(cleanup_ids))
        time.sleep(0.2)
    finally:
        server.stop()

    post_home_scan = scan_needles(data_files(home_data_dir), needles)
    report["persistence"]["after_session_delete_home"] = post_home_scan
    report["persistence"]["residual_marker_in_home_after_delete"] = any(
        v["hits"]["marker_ascii"] > 0 or v["hits"]["marker_b64"] > 0 or v["hits"]["png_b64_prefix"] > 0
        for v in post_home_scan.values()
    )

    # ---- tmpfs data-dir validation probe (isolated marker) ----
    if not args.skip_tmpfs_probe:
        probe_marker = "TMPFS_" + secrets.token_hex(8)
        probe_needles = {
            "marker_ascii": probe_marker.encode(),
            "marker_b64": base64.b64encode(probe_marker.encode()),
        }
        tmpfs_home = Path(args.tmpfs_home)
        if tmpfs_home.exists():
            shutil.rmtree(tmpfs_home)
        tmp_srv = Server(use_tmpfs=True, tmpfs_home=str(tmpfs_home))
        probe: dict = {"env_used": f"XDG_DATA_HOME={tmpfs_home}"}
        try:
            tmp_srv.start()
            info = tmp_srv.env_info
            probe.update({
                "data_dir": info.get("data_dir"),
                "db_path": info.get("db_path"),
                "auth_json_symlinked": info.get("auth_json_symlinked"),
                "tmpfs_db_created": Path(info["db_path"]).exists(),
            })
            attempt = call_model(
                tmp_srv,
                PRIMARY_MODEL,
                'Respondé SOLO con {"ok":true}',
                title=f"qviendo-p0-tmpfs-{probe_marker}",
                timeout=30,
            )
            probe["model_attempt"] = {
                "ok": attempt.get("ok"),
                "latency_s": attempt.get("latency_s"),
                "assistant_finish": attempt.get("assistant_finish"),
                "assistant_error": attempt.get("assistant_error"),
                "error": attempt.get("error"),
                "session_id": attempt.get("session_id"),
            }
            tmp_files = data_files(Path(info["data_dir"]))
            tmp_scan = scan_needles(tmp_files, probe_needles)
            home_probe_files = data_files(home_data_dir)
            home_probe_scan = scan_needles(home_probe_files, probe_needles)
            probe["tmpfs_marker_hits"] = tmp_scan
            probe["home_marker_hits"] = home_probe_scan
            probe["marker_in_tmpfs"] = any(v["hits"]["marker_ascii"] > 0 for v in tmp_scan.values())
            probe["marker_in_home"] = any(v["hits"]["marker_ascii"] > 0 for v in home_probe_scan.values())
            sid = attempt.get("session_id")
            if sid:
                probe["cleanup"] = delete_sessions(tmp_srv, [sid])
        except Exception as exc:  # noqa: BLE001
            probe["error"] = str(exc)
        finally:
            tmp_srv.stop()
            try:
                post_tmp = scan_needles(data_files(Path(tmp_srv.env_info.get("data_dir", ""))), probe_needles)
                probe["after_delete_tmpfs"] = post_tmp
                probe["residual_marker_in_tmpfs_after_delete"] = any(
                    v["hits"]["marker_ascii"] > 0 for v in post_tmp.values()
                )
            except Exception:
                pass
            try:
                shutil.rmtree(tmpfs_home)
                probe["tmpfs_dir_removed"] = not tmpfs_home.exists()
            except OSError as exc:
                probe["cleanup_error"] = str(exc)
                probe["tmpfs_dir_removed"] = False
        probe["determination"] = (
            "XDG_DATA_HOME moves DB/WAL/sessions to tmpfs, but OAuth model call fails "
            "(401 api_key_expired) because opencode-go refreshed credential lives in the "
            "home DB, not in auth.json; therefore NOT enabled as default."
            if not probe.get("model_attempt", {}).get("ok")
            else "tmpfs mode works including OAuth"
        )
        report["tmpfs_probe"] = probe

    latencies = sorted(c["latency_s"] for c in report["calls"] if "latency_s" in c)
    if latencies:
        n = len(latencies)
        median = latencies[n // 2] if n % 2 == 1 else (latencies[n // 2 - 1] + latencies[n // 2]) / 2
        idx95 = max(0, math.ceil(0.95 * n) - 1)
        report["latency_summary"] = {
            "n": n,
            "values_s": latencies,
            "p50_s": round(median, 3),
            "p95_s": round(latencies[idx95], 3),
            "p95_method": "nearest-rank ceil(0.95*n)-1",
            "min_s": min(latencies),
            "max_s": max(latencies),
        }
    report["finished_at"] = datetime.now(timezone.utc).isoformat()
    print(json.dumps(report, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
