"""Preserve the lifetime of resources owned by the CLI around Uvicorn."""

import signal
import threading
from collections.abc import Iterator
from contextlib import contextmanager

import uvicorn


class LocalServer(uvicorn.Server):
    @contextmanager
    def capture_signals(self) -> Iterator[None]:
        # Uvicorn installs its own handlers, then replays the received signals
        # *after* graceful shutdown. Replaying SIG_DFL would kill us before the
        # surrounding local_provider context has reaped its child. Suppress only
        # that replay. Preserve custom handlers (including asyncio's SIGINT).
        default_term = (
            threading.current_thread() is threading.main_thread()
            and signal.getsignal(signal.SIGTERM) == signal.SIG_DFL
        )
        if default_term:
            signal.signal(signal.SIGTERM, signal.SIG_IGN)
        try:
            with super().capture_signals():
                yield
        finally:
            if default_term:
                signal.signal(signal.SIGTERM, signal.SIG_DFL)
