"""Launch one private loopback-only daemon."""

import argparse
import os
from pathlib import Path

import uvicorn

from .app import create_app


def main():
    parser = argparse.ArgumentParser(description="Astra · 本机多 Agent 工作台")
    parser.add_argument(
        "--home", type=Path, default=os.environ.get("ASTRA_HOME", "~/.local/share/astra")
    )
    parser.add_argument("--port", type=int, default=int(os.environ.get("ASTRA_PORT", 4783)))
    parser.add_argument(
        "--ollama-url", default=os.environ.get("ASTRA_OLLAMA_URL", "http://127.0.0.1:11434")
    )
    parser.add_argument("--timeout", type=float, default=600)
    parser.add_argument("--parallel", type=int, default=4, choices=range(1, 17))
    args = parser.parse_args()
    os.umask(0o077)
    app = create_app(args.home, args.ollama_url, timeout=args.timeout, parallel=args.parallel)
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
