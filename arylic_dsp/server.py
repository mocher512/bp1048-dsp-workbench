"""Local HTTP server & JSON REST API for Arylic DSP Workbench (Windows + Linux)."""

from __future__ import annotations

import json
import mimetypes
import traceback
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

from . import apo
from . import protocol as proto
from .hid_transport import ArylicDspDevice, list_devices

WEB_DIR = Path(__file__).parent / "web"


class DspServerState:
    def __init__(self) -> None:
        self.device = ArylicDspDevice()


def _make_handler(state: DspServerState):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, fmt: str, *args: Any) -> None:
            # Keep terminal clean; log only errors
            pass

        def _send_json(self, data: Any, status: int = 200) -> None:
            raw = json.dumps(data, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(raw)

        def _send_text(self, text: str, content_type: str = "text/plain; charset=utf-8", filename: str | None = None) -> None:
            raw = text.encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(raw)))
            if filename:
                self.send_header("Content-Disposition", f'attachment; filename="{filename}"')
            self.end_headers()
            self.wfile.write(raw)

        def _read_json(self) -> dict[str, Any]:
            length = int(self.headers.get("Content-Length", "0"))
            raw = self.rfile.read(length) if length > 0 else b"{}"
            return json.loads(raw.decode("utf-8"))

        def _serve_static(self, rel_path: str) -> None:
            rel = "index.html" if rel_path in ("", "/") else rel_path.lstrip("/")
            full = (WEB_DIR / rel).resolve()
            if not str(full).startswith(str(WEB_DIR.resolve())) or not full.is_file():
                self.send_error(HTTPStatus.NOT_FOUND, "Not found")
                return
            ctype, _ = mimetypes.guess_type(str(full))
            raw = full.read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", (ctype or "application/octet-stream") + ("; charset=utf-8" if (ctype or "").startswith(("text/", "application/javascript")) else ""))
            self.send_header("Content-Length", str(len(raw)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(raw)

        def do_GET(self) -> None:
            parsed = urlparse(self.path)
            path = parsed.path
            try:
                if path == "/api/devices":
                    self._send_json({"devices": [{k: v for k, v in d.items() if k != "raw_path"} for d in list_devices()]})
                    return
                if path == "/api/state":
                    if not state.device.connected:
                        state.device.open()
                    self._send_json(state.device.read_all())
                    return
                if path == "/api/export/apo":
                    qs = parse_qs(parsed.query)
                    eid = int(qs.get("effect_id", ["0"])[0], 0)
                    if not state.device.connected:
                        state.device.open()
                    entry = state.device.find_effect(eid)
                    st = state.device.read_effect(eid)
                    txt = apo.export_apo_text(proto.EqState.from_dict(st), title=entry.raw_name)
                    safe_name = "".join(c if c.isalnum() or c in "-_" else "_" for c in entry.name) + ".txt"
                    self._send_text(txt, filename=safe_name)
                    return
                if path == "/api/backup":
                    if not state.device.connected:
                        state.device.open()
                    data = state.device.read_all()
                    self._send_text(
                        json.dumps(data, indent=2, ensure_ascii=False),
                        content_type="application/json; charset=utf-8",
                        filename="arylic_dsp_backup.json",
                    )
                    return
                self._serve_static(path)
            except Exception as exc:
                self._send_json({"error": str(exc), "trace": traceback.format_exc(limit=3)}, status=500)

        def do_POST(self) -> None:
            parsed = urlparse(self.path)
            path = parsed.path
            try:
                body = self._read_json()

                if path == "/api/reconnect":
                    state.device.close()
                    info = state.device.open()
                    self._send_json({"connected": True, "device": info, "state": state.device.read_all()})
                    return

                if path == "/api/apo/parse":
                    text = str(body.get("text", ""))
                    self._send_json(apo.parse_apo_text(text))
                    return

                if not state.device.connected:
                    state.device.open()

                if path == "/api/eq":
                    eid = int(body["effect_id"])
                    eq_state = proto.EqState.from_dict(body["state"])
                    updated = state.device.write_eq(eid, eq_state)
                    self._send_json({"ok": True, "effect_id": eid, "state": updated})
                    return

                if path == "/api/user":
                    eid = int(body["effect_id"])
                    enabled = bool(body.get("enabled", True))
                    params_raw = body.get("params", {})
                    param_map = {int(k): int(v) for k, v in params_raw.items()}
                    updated = state.device.write_user_effect(eid, enabled, param_map)
                    self._send_json({"ok": True, "effect_id": eid, "state": updated})
                    return

                if path == "/api/gain":
                    eid = int(body["effect_id"])
                    updated = state.device.write_gain(
                        eid,
                        bool(body.get("enabled", True)),
                        bool(body.get("mute", False)),
                        float(body.get("gain_db", 0.0)),
                    )
                    self._send_json({"ok": True, "effect_id": eid, "state": updated})
                    return

                if path == "/api/delay":
                    eid = int(body["effect_id"])
                    updated = state.device.write_delay(
                        eid,
                        bool(body.get("enabled", False)),
                        int(body.get("delay_l_ms", 0)),
                        int(body.get("delay_r_ms", 0)),
                        bool(body.get("hq", True)),
                    )
                    self._send_json({"ok": True, "effect_id": eid, "state": updated})
                    return

                if path == "/api/virtual_bass":
                    eid = int(body["effect_id"])
                    updated = state.device.write_virtual_bass(
                        eid,
                        bool(body.get("enabled", False)),
                        int(body.get("cutoff_hz", 50)),
                        int(body.get("intensity", 30)),
                        bool(body.get("enhanced", False)),
                    )
                    self._send_json({"ok": True, "effect_id": eid, "state": updated})
                    return

                if path == "/api/param":
                    eid = int(body["effect_id"])
                    selector = int(body["selector"])
                    value = int(body["value"])
                    updated = state.device.write_param_u16(eid, selector, value)
                    self._send_json({"ok": True, "effect_id": eid, "state": updated})
                    return

                if path == "/api/save_flash":
                    res = state.device.save_to_flash()
                    self._send_json(res)
                    return

                if path == "/api/restore":
                    effects = body.get("effects", [])
                    restored = 0
                    for item in effects:
                        eid = int(item["effect_id"])
                        etype = int(item["effect_type"])
                        st = item.get("state", {})
                        if etype == proto.TYPE_EQ:
                            state.device.write_eq(eid, proto.EqState.from_dict(st))
                            restored += 1
                        elif etype == proto.TYPE_GAIN:
                            state.device.write_gain(eid, st.get("enabled", False), st.get("mute", False), st.get("gain_db", 0.0))
                            restored += 1
                        elif etype == proto.TYPE_DELAY:
                            state.device.write_delay(eid, st.get("enabled", False), st.get("delay_l_ms", 0), st.get("delay_r_ms", 0), st.get("hq", True))
                            restored += 1
                        elif etype == proto.TYPE_VIRTUAL_BASS:
                            state.device.write_virtual_bass(eid, st.get("enabled", False), st.get("cutoff_hz", 50), st.get("intensity", 30), st.get("enhanced", False))
                            restored += 1
                        elif etype in proto.USER_EFFECT_TYPES:
                            pmap = {}
                            for p in st.get("params", []):
                                pmap[int(p["selector"])] = int(p["value"]) if p["type"] != "bool" else (1 if p["value"] else 0)
                            state.device.write_user_effect(eid, st.get("enabled", True), pmap)
                            restored += 1
                    self._send_json({"ok": True, "restored": restored, "state": state.device.read_all()})
                    return

                self._send_json({"error": f"Unknown endpoint: {path}"}, status=404)
            except Exception as exc:
                self._send_json({"error": str(exc), "trace": traceback.format_exc(limit=3)}, status=500)

    return Handler


def run_server(host: str = "127.0.0.1", port: int = 8765, open_browser: bool = True) -> None:
    state = DspServerState()
    server = ThreadingHTTPServer((host, port), _make_handler(state))
    url = f"http://{host}:{port}"
    print(f"Arylic DSP Workbench działa pod adresem: {url}")
    print("Naciśnij Ctrl+C, aby zatrzymać.")
    if open_browser:
        import threading
        import webbrowser

        threading.Timer(0.5, lambda: webbrowser.open(url)).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nZatrzymywanie serwera...")
    finally:
        state.device.close()
        server.server_close()
