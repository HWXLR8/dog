#!/usr/bin/env python3
import json
import os
import pty
import re
import socket
import tempfile
import threading
import time
from pathlib import Path

import pyte

REPO = Path(__file__).parent.parent
BINARY = REPO / "dog"


class FakeModelServer:
    def __init__(self, responses=None):
        self.responses = list(responses) if responses else []
        self.requests = []
        self.port = 0
        self._server = None
        self._thread = None
        self._running = False

    def start(self):
        self._server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self._server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self._server.bind(("127.0.0.1", 0))
        self.port = self._server.getsockname()[1]
        self._server.listen(10)
        self._running = True
        self._thread = threading.Thread(target=self._serve, daemon=True)
        self._thread.start()
        return self

    def stop(self):
        self._running = False
        if self._server:
            self._server.close()

    @property
    def base_url(self):
        return f"http://127.0.0.1:{self.port}/v1"

    def _serve(self):
        while self._running:
            try:
                conn, _ = self._server.accept()
            except OSError:
                break
            threading.Thread(target=self._handle, args=(conn,), daemon=True).start()

    def _read_request(self, conn):
        conn.settimeout(5)
        head = b""
        while b"\r\n\r\n" not in head:
            chunk = conn.recv(4096)
            if not chunk:
                break
            head += chunk
        text = head.decode("latin-1", "replace")
        idx = text.find("\r\n\r\n")
        header_part, rest = text[:idx], text[idx + 4:] if idx >= 0 else ("", text)
        headers = {
            k.lower(): v.strip()
            for k, v in (
                line.split(":", 1) for line in header_part.split("\r\n") if ":" in line
            )
        }
        body = rest.encode("latin-1")
        try:
            if headers.get("transfer-encoding", "").lower() == "chunked":
                body = self._read_chunked(conn, body)
            else:
                length = int(headers.get("content-length", 0) or 0)
                while len(body) < length:
                    chunk = conn.recv(4096)
                    if not chunk:
                        break
                    body += chunk
        except (socket.timeout, OSError):
            pass
        body = body[: int(headers.get("content-length", 0) or 0)] if not headers.get("transfer-encoding") else body
        try:
            return json.loads(body.decode("utf-8", "replace"))
        except (json.JSONDecodeError, UnicodeDecodeError):
            return {"_raw": body.decode("latin-1", "replace")}

    def _read_chunked(self, conn, initial):
        body = initial
        out = b""
        while True:
            while b"\r\n" not in body:
                c = conn.recv(4096)
                if not c:
                    return out
                body += c
            line, _, body = body.partition(b"\r\n")
            size = int(line.split(b";")[0], 16)
            if size == 0:
                return out
            while len(body) < size + 2:
                c = conn.recv(4096)
                if not c:
                    break
                body += c
            out += body[:size]
            body = body[size + 2 :]

    def _handle(self, conn):
        try:
            self.requests.append(self._read_request(conn))
            resp = self._next_response()
            conn.sendall(
                b"HTTP/1.1 200 OK\r\nContent-Type: text/event-stream\r\nConnection: close\r\n\r\n"
            )
            self._stream_response(conn, resp)
        except (BrokenPipeError, ConnectionResetError, OSError):
            pass
        finally:
            conn.close()

    def _next_response(self):
        if self.responses:
            return self.responses.pop(0)
        return {"content": "ok", "delay": 0.05}

    def _stream_response(self, conn, resp):
        import time as _t

        delay = resp.get("delay", 0.05)
        reasoning = resp.get("reasoning", [])
        if isinstance(reasoning, str):
            reasoning = [reasoning]
        content = resp.get("content", [])
        if isinstance(content, str):
            content = [content]
        tool_calls = resp.get("tool_calls", [])
        usage = resp.get("usage", {"prompt_tokens": 42, "completion_tokens": 10, "total_tokens": 52})

        for i, r in enumerate(reasoning):
            chunk = {"choices": [{"delta": {"reasoning_content": r}, "index": 0}]}
            conn.sendall(b"data: " + json.dumps(chunk).encode() + b"\n\n")
            _t.sleep(delay)

        for i, c in enumerate(content):
            chunk = {"choices": [{"delta": {"content": c}, "index": 0}]}
            conn.sendall(b"data: " + json.dumps(chunk).encode() + b"\n\n")
            _t.sleep(delay)

        if tool_calls:
            tc_obj = {"choices": [{"delta": {"tool_calls": tool_calls}, "index": 0}]}
            conn.sendall(b"data: " + json.dumps(tc_obj).encode() + b"\n\n")
            _t.sleep(delay)

        final = {"choices": [{"delta": {}, "index": 0}], "usage": usage}
        conn.sendall(b"data: " + json.dumps(final).encode() + b"\n\n")
        conn.sendall(b"data: [DONE]\n\n")


class DogHarness:
    def __init__(
        self,
        rows=24,
        cols=80,
        model_responses=None,
        binary=None,
        config_overrides=None,
        start_delay=1.0,
    ):
        self.rows = rows
        self.cols = cols
        self._model_responses = model_responses or []
        self._binary = binary or str(BINARY)
        self._config_overrides = config_overrides or {}
        self._start_delay = start_delay
        self.screen = None
        self.server = None
        self.process = None
        self._fd = None
        self._raw = bytearray()
        self._config_path = None

    def __enter__(self):
        self.server = FakeModelServer(self._model_responses).start()
        cfg = {
            "model": {
                "base_url": self.server.base_url,
                "api_key": "test",
                "model": "test-model",
                "context_window": 100000,
            }
        }
        cfg.update(self._config_overrides)
        fd, path = tempfile.mkstemp(suffix=".json", prefix="dogtest_")
        os.write(fd, json.dumps(cfg).encode())
        os.close(fd)
        self._config_path = path

        pid, self._fd = pty.fork()
        if pid == 0:
            env = dict(os.environ)
            env["TERM"] = "xterm-256color"
            env["NO_COLOR"] = ""
            env["OPENAI_BASE_URL"] = self.server.base_url
            env["OPENAI_API_KEY"] = "test"
            env["OPENAI_MODEL"] = "test-model"
            os.execve(self._binary, [self._binary, "-c", self._config_path], env)

        self.process = pid
        os.set_blocking(self._fd, False)
        try:
            import fcntl, termios, struct
            fcntl.ioctl(self._fd, termios.TIOCSWINSZ, struct.pack("HHHH", self.rows, self.cols, 0, 0))
        except OSError:
            pass

        self.screen = pyte.Screen(self.cols, self.rows)
        self._stream = pyte.Stream(self.screen)
        self._drain(timeout=self._start_delay)

        return self

    def __exit__(self, *exc):
        try:
            if self._fd is not None:
                os.close(self._fd)
        except OSError:
            pass
        if self.process and self.process > 0:
            try:
                os.kill(self.process, 15)
            except OSError:
                pass
            try:
                os.waitpid(self.process, 0)
            except ChildProcessError:
                pass
        if self.server:
            self.server.stop()
        if self._config_path and os.path.exists(self._config_path):
            os.unlink(self._config_path)

    def _drain(self, timeout=0.5):
        total = 0
        t0 = time.time()
        while time.time() - t0 < timeout:
            try:
                data = os.read(self._fd, 65536)
                if data:
                    self._raw += data
                    total += len(data)
                    try:
                        self._stream.feed(data.decode("utf-8", "replace"))
                    except Exception:
                        pass
                    continue
            except (BlockingIOError, OSError):
                pass
            time.sleep(0.02)
        return total

    def _drain_until_idle(self, idle=0.15):
        t0 = time.time()
        last_change = t0
        while True:
            try:
                data = os.read(self._fd, 65536)
                if data:
                    self._raw += data
                    self._stream.feed(data.decode("utf-8", "replace"))
                    last_change = time.time()
            except (BlockingIOError, OSError):
                pass
            if time.time() - last_change > idle:
                return
            if time.time() - t0 > 30:
                return
            time.sleep(0.02)

    def send(self, text: str, enter=True, delay=0.05):
        for ch in text:
            os.write(self._fd, ch.encode())
            time.sleep(delay)
        if enter:
            os.write(self._fd, b"\r")
        self._drain(0.2)

    def key(self, byte: int):
        os.write(self._fd, bytes([byte]))
        self._drain(0.2)

    def ctrl_c(self):
        self.key(0x03)

    def ctrl_o(self):
        self.key(0x0f)

    def ctrl_l(self):
        self.key(0x0c)

    def screen_text(self) -> str:
        return "\n".join(self.screen.display)

    def screen_rows(self) -> list:
        return list(self.screen.display)

    def bottom_bar(self) -> str:
        return self.screen.display[-1]

    def transcript(self) -> list:
        rows = []
        for i, line in enumerate(self.screen.display[:-2]):  # exclude rules+bar
            if line.strip():
                rows.append(line.strip())
        return rows

    def raw_bytes(self) -> bytes:
        return bytes(self._raw)

    def save_raw(self, path="/tmp/debug.bin"):
        with open(path, "wb") as f:
            f.write(self._raw)
        print(f"raw bytes saved to {path}")

    def wait_for(self, pattern: str, timeout=10.0):
        deadline = time.time() + timeout
        while time.time() < deadline:
            self._drain(0.1)
            text = self.screen_text()
            if re.search(pattern, text):
                return True
            time.sleep(0.05)
        raise TimeoutError(
            f"Pattern {pattern!r} not found within {timeout}s.\n"
            f"Screen was:\n{self.screen_text()}"
        )

    def wait_for_idle(self, idle=0.3):
        last = self.screen_text()
        deadline = time.time() + 10
        while time.time() < deadline:
            self._drain(0.1)
            new = self.screen_text()
            if new == last:
                return
            last = new
            time.sleep(0.05)

    def assert_in_screen(self, text: str):
        self._drain(0.3)
        screen = self.screen_text()
        if text not in screen:
            raise AssertionError(
                f"{text!r} not found on screen.\n--- Screen ---\n{screen}"
            )

    def assert_in_bottom(self, text: str):
        self._drain(0.3)
        bar = self.bottom_bar()
        if text not in bar:
            raise AssertionError(
                f"{text!r} not in bottom bar.\n--- Bottom bar ---\n{bar}\n"
                f"--- Full screen ---\n{self.screen_text()}"
            )

    def screen_has(self, pattern: str) -> bool:
        self._drain(0.3)
        return re.search(pattern, self.screen_text()) is not None

    def assert_not_in_screen(self, text: str):
        self._drain(0.3)
        screen = self.screen_text()
        if text in screen:
            raise AssertionError(
                f"{text!r} unexpectedly found on screen.\n--- Screen ---\n{screen}"
            )
