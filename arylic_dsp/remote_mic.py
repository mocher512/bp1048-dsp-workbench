"""Zero-dependency HTTPS wireless microphone server for iPhone 16 (Safari) -> PC / Android."""

from __future__ import annotations

import json
import socket
import ssl
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable
from urllib.parse import parse_qs, urlparse

import numpy as np

CERTS_DIR = Path(__file__).resolve().parent / "certs"
CERT_FILE = CERTS_DIR / "lan_mic.crt"
KEY_FILE = CERTS_DIR / "lan_mic.key"

SAFARI_HTML = """<!doctype html>
<html lang="pl">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1, maximum-scale=1, user-scalable=no">
<title>BP1048 — Mikrofon iPhone 16</title>
<style>
  :root { color-scheme: dark; }
  body {
    margin: 0; padding: 20px; font-family: -apple-system, BlinkMacSystemFont, sans-serif;
    background: #090A0E; color: #F5F7FA; text-align: center;
  }
  .card {
    max-width: 420px; margin: 16px auto; padding: 20px;
    background: #141720; border: 1px solid #262C3B; border-radius: 16px;
  }
  h1 { font-size: 20px; margin: 0 0 8px 0; }
  p { font-size: 13px; color: #9BA3B5; line-height: 1.45; }
  button {
    width: 100%; padding: 14px 18px; border: 0; border-radius: 12px;
    font-size: 16px; font-weight: 700; color: #fff; background: #0A84FF;
    margin-top: 12px; cursor: pointer;
  }
  button:disabled { opacity: 0.5; }
  .status {
    margin-top: 16px; padding: 12px; border-radius: 12px;
    background: #0E1017; border: 1px solid #262C3B; font-size: 14px; font-weight: 600;
  }
  .rec { background: #3A1218; border-color: #FF453A; color: #FF8A80; }
  .ok { background: #102B1C; border-color: #30D158; color: #7EE79A; }
  .meter-wrap {
    margin-top: 14px; height: 12px; background: #0B0D13; border-radius: 99px; overflow: hidden;
    border: 1px solid #262C3B;
  }
  .meter { height: 100%; width: 0%; background: linear-gradient(90deg, #30D158, #FFD60A, #FF453A); transition: width 60ms linear; }
</style>
</head>
<body>
<div class="card">
  <h1>BP1048 — Bezprzewodowy Mikrofon</h1>
  <p>Skieruj <b>dolny mikrofon iPhone'a 16</b> w stronę głośników (lub zataczaj nim powolne ósemki w trybie MMM).</p>
  <button id="btnStart">Połącz mikrofon iPhone 16</button>
  <div class="meter-wrap"><div id="meter" class="meter"></div></div>
  <div id="status" class="status">Kliknij przycisk powyżej, aby udostępnić mikrofon (bez AGC / odszumiania).</div>
</div>
<script>
let audioCtx = null;
let stream = null;
let proc = null;
let recording = false;
let recBuffers = [];
let recTargetSamples = 0;
let recGotSamples = 0;
let activeJobId = 0;
let polling = false;

const statusEl = document.getElementById('status');
const meterEl = document.getElementById('meter');
const btnStart = document.getElementById('btnStart');

function setStatus(txt, cls='') {
  statusEl.textContent = txt;
  statusEl.className = 'status ' + cls;
}

btnStart.addEventListener('click', async () => {
  try {
    if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia) {
      setStatus('Brak dostępu do getUserMedia — upewnij się, że strona jest otwarta przez HTTPS.', 'rec');
      return;
    }
    btnStart.disabled = true;
    stream = await navigator.mediaDevices.getUserMedia({
      audio: {
        echoCancellation: false,
        noiseSuppression: false,
        autoGainControl: false,
        channelCount: 1,
        sampleRate: 48000
      }
    });
    const AC = window.AudioContext || window.webkitAudioContext;
    audioCtx = new AC({ sampleRate: 48000 });
    await audioCtx.resume();
    const src = audioCtx.createMediaStreamSource(stream);
    proc = audioCtx.createScriptProcessor(4096, 1, 1);
    const silentGain = audioCtx.createGain();
    silentGain.gain.value = 0.0;

    proc.onaudioprocess = (ev) => {
      const ch = ev.inputBuffer.getChannelData(0);
      let sum = 0;
      for (let i = 0; i < ch.length; i++) sum += ch[i] * ch[i];
      const rms = Math.sqrt(sum / ch.length);
      const pct = Math.min(100, Math.max(2, Math.round((20 * Math.log10(rms + 1e-6) + 60) * 1.6)));
      meterEl.style.width = pct + '%';

      if (recording) {
        const copy = new Float32Array(ch.length);
        copy.set(ch);
        recBuffers.push(copy);
        recGotSamples += copy.length;
        if (recGotSamples >= recTargetSamples) {
          finishRecording();
        }
      }
    };
    src.connect(proc);
    proc.connect(silentGain);
    silentGain.connect(audioCtx.destination);

    setStatus('Połączono (' + audioCtx.sampleRate + ' Hz). Gotowy — kliknij pomiar w aplikacji BP1048!', 'ok');
    if (!polling) {
      polling = true;
      pollLoop();
    }
  } catch (err) {
    btnStart.disabled = false;
    setStatus('Błąd mikrofonu: ' + err, 'rec');
  }
});

async function finishRecording() {
  recording = false;
  const total = recGotSamples;
  const merged = new Float32Array(total);
  let off = 0;
  for (const b of recBuffers) {
    merged.set(b, off);
    off += b.length;
  }
  recBuffers = [];
  setStatus('Wysyłanie pomiaru (' + (total / audioCtx.sampleRate).toFixed(1) + ' s)...', '');
  try {
    await fetch('/upload?id=' + activeJobId + '&sr=' + audioCtx.sampleRate, {
      method: 'POST',
      headers: { 'Content-Type': 'application/octet-stream' },
      body: merged.buffer
    });
    setStatus('Wysłano pomiar! Gotowy na kolejny kanał.', 'ok');
  } catch (err) {
    setStatus('Błąd wysyłania: ' + err, 'rec');
  }
}

async function pollLoop() {
  while (polling) {
    try {
      const resp = await fetch('/poll?sr=' + (audioCtx ? audioCtx.sampleRate : 0), { cache: 'no-store' });
      const data = await resp.json();
      if (data.job_id && data.job_id !== activeJobId && !recording) {
        activeJobId = data.job_id;
        recBuffers = [];
        recGotSamples = 0;
        recTargetSamples = Math.ceil((data.duration_s + 0.6) * audioCtx.sampleRate);
        if (audioCtx.state === 'suspended') await audioCtx.resume();
        recording = true;
        setStatus('NAGRYWANIE (' + data.label + ', ' + data.duration_s + ' s)...', 'rec');
        await fetch('/started?id=' + activeJobId, { method: 'POST' });
      }
    } catch (e) {
      // retry silently
    }
    await new Promise(r => setTimeout(r, 220));
  }
}
</script>
</body>
</html>
"""


def get_local_ip() -> str:
    """Best-effort LAN/hotspot IPv4 address for display in the UI."""
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("8.8.8.8", 80))
        ip = s.getsockname()[0]
        s.close()
        return ip
    except Exception:
        try:
            return socket.gethostbyname(socket.gethostname())
        except Exception:
            return "127.0.0.1"


class RemoteMicServer:
    """Background HTTPS server that receives lossless Float32 audio from iPhone 16 Safari."""

    def __init__(self, port: int = 8766) -> None:
        self.port = port
        self._httpd: ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None
        self._lock = threading.Lock()
        self._last_seen: float = 0.0
        self._client_sr: int = 48000
        self._job_id: int = 0
        self._job_duration: float = 0.0
        self._job_label: str = ""
        self._started_ev = threading.Event()
        self._done_ev = threading.Event()
        self._audio_samples: np.ndarray | None = None
        self._audio_sr: int = 48000

    @property
    def running(self) -> bool:
        return self._httpd is not None

    @property
    def client_connected(self) -> bool:
        return (time.time() - self._last_seen) < 3.5

    @property
    def url(self) -> str:
        return f"https://{get_local_ip()}:{self.port}"

    def start(self) -> str:
        if self._httpd is not None:
            return self.url

        srv_ref = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, format: str, *args: Any) -> None:
                return

            def do_GET(self) -> None:
                parsed = urlparse(self.path)
                if parsed.path in ("/", "/index.html"):
                    body = SAFARI_HTML.encode("utf-8")
                    self.send_response(200)
                    self.send_header("Content-Type", "text/html; charset=utf-8")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                    return

                if parsed.path == "/poll":
                    qs = parse_qs(parsed.query)
                    with srv_ref._lock:
                        srv_ref._last_seen = time.time()
                        try:
                            sr = int(qs.get("sr", ["0"])[0])
                            if sr > 0:
                                srv_ref._client_sr = sr
                        except ValueError:
                            pass
                        payload = {
                            "job_id": srv_ref._job_id,
                            "duration_s": srv_ref._job_duration,
                            "label": srv_ref._job_label,
                        }
                    body = json.dumps(payload).encode("utf-8")
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Cache-Control", "no-store")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                    return

                self.send_response(404)
                self.end_headers()

            def do_POST(self) -> None:
                parsed = urlparse(self.path)
                qs = parse_qs(parsed.query)
                if parsed.path == "/started":
                    jid = int(qs.get("id", ["0"])[0])
                    with srv_ref._lock:
                        if jid == srv_ref._job_id:
                            srv_ref._started_ev.set()
                    self.send_response(200)
                    self.end_headers()
                    return

                if parsed.path == "/upload":
                    jid = int(qs.get("id", ["0"])[0])
                    sr = int(qs.get("sr", ["48000"])[0])
                    length = int(self.headers.get("Content-Length", "0"))
                    raw = self.rfile.read(length)
                    n_floats = len(raw) // 4
                    arr = np.frombuffer(raw[: n_floats * 4], dtype="<f4").copy()
                    with srv_ref._lock:
                        if jid == srv_ref._job_id:
                            srv_ref._audio_samples = arr
                            srv_ref._audio_sr = sr
                            srv_ref._done_ev.set()
                    self.send_response(200)
                    self.end_headers()
                    return

                self.send_response(404)
                self.end_headers()

        httpd = ThreadingHTTPServer(("0.0.0.0", self.port), Handler)
        if CERT_FILE.exists() and KEY_FILE.exists():
            ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            ctx.load_cert_chain(certfile=str(CERT_FILE), keyfile=str(KEY_FILE))
            httpd.socket = ctx.wrap_socket(httpd.socket, server_side=True)

        self._httpd = httpd
        self._thread = threading.Thread(target=httpd.serve_forever, daemon=True)
        self._thread.start()
        return self.url

    def stop(self) -> None:
        if self._httpd is not None:
            try:
                self._httpd.shutdown()
                self._httpd.server_close()
            except Exception:
                pass
            self._httpd = None

    def record_with_playback(
        self,
        duration_s: float,
        label: str,
        playback_fn: Callable[[], None],
        target_fs: int = 48000,
    ) -> np.ndarray:
        """Trigger iPhone Safari recording, play test audio once started, and return Float32 audio."""
        if not self.running:
            self.start()
        if not self.client_connected:
            raise RuntimeError(
                f"iPhone nie jest połączony! Otwórz {self.url} w Safari na iPhonie 16 i kliknij 'Połącz mikrofon'."
            )

        with self._lock:
            self._job_id += 1
            self._job_duration = float(duration_s)
            self._job_label = label
            self._audio_samples = None
            self._started_ev.clear()
            self._done_ev.clear()

        if not self._started_ev.wait(timeout=6.0):
            raise RuntimeError("iPhone nie potwierdził startu nagrywania (sprawdź ekran Safari).")

        # Brief pre-roll so iPhone buffer is actively capturing before audio begins
        time.sleep(0.18)
        playback_fn()

        if not self._done_ev.wait(timeout=duration_s + 12.0):
            raise RuntimeError("Timeout oczekiwania na przesłanie nagrania z iPhone'a.")

        with self._lock:
            samples = self._audio_samples
            sr = self._audio_sr

        if samples is None or len(samples) < 1024:
            raise RuntimeError("Otrzymano puste nagranie z iPhone'a.")

        # Resample linearly to target_fs if Safari captured at e.g. 44100 Hz
        if sr != target_fs and sr > 0:
            n_out = int(round(len(samples) * (target_fs / sr)))
            x_old = np.linspace(0.0, 1.0, len(samples), dtype=np.float64)
            x_new = np.linspace(0.0, 1.0, n_out, dtype=np.float64)
            samples = np.interp(x_new, x_old, samples).astype(np.float32)

        return samples
