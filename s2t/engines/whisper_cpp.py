"""whisper.cpp, through its own whisper-server program.

The program keeps the model loaded between requests. It listens only on this
computer (127.0.0.1) and is stopped by close().
"""

from __future__ import annotations

import http.client
import io
import json
import os
import shutil
import socket
import subprocess
import tempfile
import time
import uuid
import wave

from ..capture import RATE, SAMPLE_BYTES
from ..models import ROOT, SETUP_HINT, WHISPER_CPP
from .base import Engine, EngineError, Segment, Transcript

LOAD_TIMEOUT = 120
CODES = {"english": "en", "persian": "fa"}  # the server answers with full names


def find_server() -> str | None:
    built = ROOT / "vendor/whisper.cpp/build/bin/whisper-server"
    return (os.environ.get("S2T_WHISPER_SERVER") or shutil.which("whisper-server")
            or (str(built) if built.is_file() else None))


class WhisperCpp(Engine):
    name = "whisper.cpp"
    gpu_mb = 1500

    def __init__(self) -> None:
        self._process: subprocess.Popen | None = None
        self._log = None
        self._port = 0

    def problem(self, language: str | None = None) -> str | None:
        server = find_server()
        if server is None:
            return f"whisper-server is not built; {SETUP_HINT} {WHISPER_CPP.key}"
        if not os.access(server, os.X_OK):
            return f"{server} is not a program"
        if not WHISPER_CPP.is_ready():
            return f"model is missing; {SETUP_HINT} {WHISPER_CPP.key}"
        return None

    def load(self, language: str | None) -> None:
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            self._port = probe.getsockname()[1]
        self._log = tempfile.TemporaryFile()
        self._process = subprocess.Popen(
            [find_server(), "--model", str(WHISPER_CPP.path / WHISPER_CPP.files[0]),
             "--host", "127.0.0.1", "--port", str(self._port),
             "--no-language-probabilities"],
            stdin=subprocess.DEVNULL, stdout=self._log, stderr=self._log,
            start_new_session=True,
        )
        deadline = time.monotonic() + LOAD_TIMEOUT
        while time.monotonic() < deadline:
            if self._process.poll() is not None:
                raise EngineError(f"whisper-server stopped: {self._last_log_line()}")
            try:
                if self._request("GET", "/health", timeout=2)[0] == 200:
                    return
            except (OSError, http.client.HTTPException):
                pass  # not listening yet
            time.sleep(0.1)
        raise EngineError("whisper-server did not finish loading the model")

    def _last_log_line(self) -> str:
        self._log.seek(0)
        lines = self._log.read().decode(errors="replace").strip().splitlines()
        return lines[-1] if lines else "no message"

    def _request(self, method: str, path: str, body: bytes | None = None,
                 headers: dict | None = None, timeout: float | None = None):
        # http.client ignores proxy settings, so audio cannot leave the computer.
        connection = http.client.HTTPConnection("127.0.0.1", self._port, timeout=timeout)
        try:
            connection.request(method, path, body, headers or {})
            response = connection.getresponse()
            return response.status, response.read()
        finally:
            connection.close()

    def transcribe(self, pcm: bytes, language: str | None) -> list[Transcript]:
        audio = io.BytesIO()
        with wave.open(audio, "wb") as out:
            out.setnchannels(1)
            out.setsampwidth(SAMPLE_BYTES)
            out.setframerate(RATE)
            out.writeframes(pcm)

        boundary = uuid.uuid4().hex
        body = b""
        for name, value in (("language", language or "auto"),
                            ("response_format", "verbose_json")):
            body += (f'--{boundary}\r\nContent-Disposition: form-data; name="{name}"'
                     f"\r\n\r\n{value}\r\n").encode()
        body += (f'--{boundary}\r\nContent-Disposition: form-data; name="file"; '
                 'filename="audio.wav"\r\nContent-Type: audio/wav\r\n\r\n').encode()
        body += audio.getvalue() + f"\r\n--{boundary}--\r\n".encode()
        try:
            status, answer = self._request("POST", "/inference", body, {
                "Content-Type": f"multipart/form-data; boundary={boundary}"})
        except (OSError, http.client.HTTPException) as exc:
            raise EngineError(f"whisper-server failed: {self._last_log_line()}") from exc
        if status != 200:
            raise EngineError(f"whisper-server error {status}: {answer[:200].decode(errors='replace')}")

        result = json.loads(answer)
        found = [Segment(s["start"], s["end"], s["text"].strip()) for s in result["segments"]]
        detected = result.get("language", "unknown")
        return [Transcript(self.name, CODES.get(detected, detected),
                           [s for s in found if s.text])]

    def live(self, key: int, pcm: bytes, language: str | None,
             final: bool) -> list[Transcript]:
        # Very short audio is refused, so fill it up with silence.
        pcm = pcm.ljust(RATE * SAMPLE_BYTES * 11 // 10, b"\0")
        found = self.transcribe(pcm, language)
        if language is None and found[0].language not in ("en", "fa"):
            # Short Persian speech is easily taken for Arabic or Urdu.
            found = self.transcribe(pcm, "fa")
        return found

    def close(self) -> None:
        if self._process is not None:
            self._process.terminate()
            try:
                self._process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                self._process.kill()
                self._process.wait()
            self._process = None
        if self._log is not None:
            self._log.close()
            self._log = None
