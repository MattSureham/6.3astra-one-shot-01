"""Opt-in, loopback-only inspection of real CLI requests to Ollama."""

import http.client
import json
import os
import threading
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit

from astra.runtimes import ollama


@contextmanager
def inspect_wire(log, sentinel):
    """Forward requests without replaying or fabricating any model data."""
    upstream = urlsplit(ollama.endpoint(os.environ["ASTRA_TEST_OLLAMA_URL"]))
    model = os.getenv("ASTRA_TEST_OLLAMA_MODEL", "qwen3.5:2b")

    class Relay(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def forward(self):
            path = urlsplit(self.path).path
            if (self.command, path) not in {
                ("GET", "/api/tags"),
                ("GET", "/api/version"),
                ("POST", "/api/chat"),
                ("POST", "/v1/responses"),
                ("POST", "/v1/messages"),
                ("POST", "/v1/chat/completions"),
            }:
                self.send_error(403)
                return
            size = int(self.headers.get("Content-Length", 0))
            if not 0 <= size <= 2**21 or (self.command == "POST" and not size):
                self.send_error(400)
                return
            body = self.rfile.read(size)
            if body:
                data = json.loads(body)
                tools = [
                    t.get("name") or t.get("function", {}).get("name") or t["type"]
                    for t in data.get("tools", [])
                ]
                messages = data.get("input", data.get("messages", []))
                entry = {
                    "path": path,
                    "bytes": len(body),
                    "model": data["model"],
                    "tools": tools,
                    "has_prompt": log["prompt"] in body.decode(),
                    "has_canary": sentinel in body.decode(),
                    "message_count": len(messages),
                    "assistant_turns": sum(m.get("role") == "assistant" for m in messages),
                }
                log["requests"].append(entry)
                if data["model"] != model or entry["has_canary"] or set(tools) - {"request_user_input"}:
                    self.send_error(403)
                    return

            conn = http.client.HTTPConnection(upstream.hostname, upstream.port, timeout=180)
            try:
                conn.request(self.command, self.path, body, headers={"Content-Type": "application/json"})
                response = conn.getresponse()
                self.send_response(response.status)
                self.send_header("Content-Type", response.getheader("Content-Type"))
                self.end_headers()
                while chunk := response.read1(65536):
                    self.wfile.write(chunk)
            finally:
                conn.close()

        do_POST = do_GET = forward

    with ThreadingHTTPServer(("127.0.0.1", 0), Relay) as server:
        thread = threading.Thread(target=server.serve_forever, args=(0.05,), daemon=True)
        thread.start()
        try:
            yield f"http://127.0.0.1:{server.server_port}"
        finally:
            server.shutdown()
            thread.join()
