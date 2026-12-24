"""Launch one private loopback-only daemon."""

import argparse
import os
import threading
import time
import webbrowser
from pathlib import Path

import uvicorn

from .app import create_app
from .local import is_ready, local_provider


def open_workbench(url: str) -> None:
    for _ in range(80):
        if is_ready(url, "/api/health"):
            webbrowser.open(url)
            break
        time.sleep(0.15)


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
    address = f"http://127.0.0.1:{args.port}"
    with local_provider(args.ollama_url, auto=args.auto_ollama) as url:
        app = create_app(args.home, url, timeout=args.timeout, parallel=args.parallel)
        print(f"Astra 工作台  {address}  ·  按 Ctrl+C 结束服务", flush=True)
        if args.open:
            threading.Thread(target=open_workbench, args=(address,), daemon=True).start()
        uvicorn.run(
            app,
            host="127.0.0.1",
            port=args.port,
            access_log=False,
            proxy_headers=False,
            timeout_graceful_shutdown=3,
            ws="none",
        )


if __name__ == "__main__":
    main()
