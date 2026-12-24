"""Launch one private loopback-only daemon."""

import argparse
import os
import threading
import webbrowser
from pathlib import Path

import uvicorn

from .app import create_app
from .local import local_provider
from .server import LocalServer


class WorkbenchServer(LocalServer):
    """Never advertise an address (or open another process's page) before binding."""

    def __init__(self, config: uvicorn.Config, auto_open: bool):
        super().__init__(config)
        self.auto_open = auto_open

    async def startup(self, sockets=None) -> None:
        await super().startup(sockets)
        if self.started:
            address = f"http://127.0.0.1:{self.config.port}"
            print(f"Astra 工作台已就绪  {address}  ·  按 Ctrl+C 结束服务", flush=True)
            if self.auto_open:
                threading.Thread(target=webbrowser.open, args=(address,), daemon=True).start()


def main():
    parser = argparse.ArgumentParser(description="Astra · 本机多 Agent 工作台")
    parser.add_argument(
        "--home", type=Path, default=os.environ.get("ASTRA_HOME", "~/.local/share/astra")
    )
    parser.add_argument("--port", type=int, default=int(os.environ.get("ASTRA_PORT", 4783)))
    parser.add_argument("--ollama-url", default=os.environ.get("ASTRA_OLLAMA_URL"))
    parser.add_argument(
        "--auto-ollama",
        action=argparse.BooleanOptionalAction,
        default=False,
        help="没有已运行服务时使用现有本地权重，随工作台退出，不下载模型",
    )
    parser.add_argument("--open", action="store_true", help="就绪后打开浏览器")
    parser.add_argument("--timeout", type=float, default=600)
    parser.add_argument("--parallel", type=int, default=4, choices=range(1, 17))
    args = parser.parse_args()
    if not 1 <= args.port <= 65535 or not 0 < args.timeout <= 86400:
        parser.error("端口或超时无效")
    os.umask(0o077)
    with local_provider(args.ollama_url, auto=args.auto_ollama) as url:
        app = create_app(args.home, url, timeout=args.timeout, parallel=args.parallel)
        config = uvicorn.Config(
            app,
            host="127.0.0.1",
            port=args.port,
            access_log=False,
            proxy_headers=False,
            timeout_graceful_shutdown=3,
            ws="none",
        )
        WorkbenchServer(config, args.open).run()


if __name__ == "__main__":
    main()
