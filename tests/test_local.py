"""Launcher selection must not download models or silently change endpoints."""

import pytest

from astra import local


def test_explicit_endpoint_skips_detection_and_rejects_non_loopback(monkeypatch):
    monkeypatch.setattr(local, "is_ready", lambda _: pytest.fail("unexpected detection"))
    with local.local_provider("http://localhost:12345", auto=True) as url:
        assert url == "http://127.0.0.1:12345"
    with local.local_provider(auto=False) as url:
        assert url == local.DEFAULT_URL
    with pytest.raises(RuntimeError), local.local_provider("https://example.test:1234"):
        pytest.fail("unreachable")


@pytest.mark.parametrize("ready", [True, False])
def test_default_is_reused_or_left_offline_with_no_models(monkeypatch, tmp_path, ready):
    monkeypatch.setattr(local, "is_ready", lambda _: ready)
    monkeypatch.setenv("OLLAMA_MODELS", str(tmp_path))
    monkeypatch.setattr(
        local.subprocess, "Popen", lambda *args, **kwargs: pytest.fail("unexpected child")
    )
    with local.local_provider(auto=True) as url:
        assert url == local.DEFAULT_URL


def test_daemon_ready_message_follows_binding_and_port_collision_is_safe(tmp_path):
    import socket

    import pytest

    from scripts.live import Service

    service = Service(tmp_path, "http://127.0.0.1:1")
    with socket.socket() as busy:
        busy.bind(("127.0.0.1", 0))
        busy.listen()
        busy.setblocking(False)
        port = busy.getsockname()[1]
        with pytest.raises(RuntimeError, match="could not start"):
            service.start(port=port)
        assert not service.starts
        assert "Astra 工作台已就绪" not in (tmp_path / "service-0.log").read_text()
        with pytest.raises(BlockingIOError):
            busy.accept()
    with service:
        assert len(service.starts) == 1
        assert service.client.call("/health")["ok"]
        assert "Astra 工作台已就绪  " + service.client.url in (tmp_path / "service-0.log").read_text()


def test_term_reaps_a_slow_companion_before_launcher_exits(tmp_path):
    import os
    import re
    import shlex
    import signal
    import subprocess
    import sys
    import time

    from scripts.install_check import bound

    # The slow HTTP child deliberately retains its listening socket after TERM.
    # Exercise process cleanup deterministically, without a model or real CLI.
    (tmp_path / "manifests").mkdir()
    fake = tmp_path / "ollama"
    server = tmp_path / "slow.py"
    server.write_text(
        """import os, signal, time
from http.server import BaseHTTPRequestHandler, HTTPServer
class Version(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.end_headers()
        self.wfile.write(b'{"version":"test"}')
def stop(*_):
    time.sleep(.45)
    raise SystemExit(0)
signal.signal(signal.SIGTERM, stop)
HTTPServer(('127.0.0.1', int(os.environ['OLLAMA_HOST'].split(':')[1])), Version).serve_forever()
"""
    )
    fake.write_text("#!/bin/sh\nexec " + shlex.join([sys.executable, str(server)]) + "\n")
    fake.chmod(0o700)
    port = local.free_port()
    log = tmp_path / "boot.log"
    with log.open("wb") as file:
        process = subprocess.Popen(
            [
                sys.executable,
                "-c",
                "from astra import local; local.DEFAULT_URL='http://127.0.0.1:1'; "
                "from astra.__main__ import main; main()",
                "--home",
                str(tmp_path / "store"),
                "--auto-ollama",
                "--port",
                str(port),
            ],
            env={**os.environ, "OLLAMA_MODELS": str(tmp_path), "PATH": str(tmp_path)},
            stdout=file,
            stderr=subprocess.STDOUT,
        )
        try:
            deadline = time.monotonic() + 15
            while "Astra 工作台已就绪" not in log.read_text() and process.poll() is None:
                assert time.monotonic() < deadline, log.read_text()
                time.sleep(0.03)
            match = re.search(r"本机 Ollama 已就绪 http://127.0.0.1:(\d+)", log.read_text())
            assert match, log.read_text()
            companion = int(match.group(1))
            assert bound(companion) and bound(port)
            process.send_signal(signal.SIGTERM)
            assert process.wait(8) == 0, log.read_text()
            assert not bound(port) and not bound(companion)
        finally:
            if process.poll() is None:
                process.kill()
                process.wait()
