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
