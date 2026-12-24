"""Optional, pinned DeepSeek Harness headless CLI with a fresh local-only profile."""

import json
from collections.abc import Iterator
from pathlib import Path

from .base import Event, RuntimeRequest, usage
from .ollama import endpoint
from .protocols import Protocol

_INSTRUCTIONS = (
    "Follow the current request and its answer format. Astra provides the listed project tools even "
    "when no initial evidence is attached. To use a tool, output one bare JSON object with no commentary. "
    "Astra executes it and returns TOOL RESULTS. Only those results indicate an action has occurred. "
    "Use a completed operation's result to answer directly. For ordinary replies, follow the user's "
    "requested format without any tool envelope."
)
_VERSION = "0.3.0-rc.4"
_PACKAGES = ("dsh", "dsh-base", "dsh-headless", "dsh-tool-registry-native", "dsh-llm-pi-ai")
_ROOT = Path(__file__).resolve().parents[2] / "integrations" / "dsh" / "node_modules"

# The headless profile includes first-party upload, model adapters and native
# tools by default. These IDs come from the two pinned Cordis bundle patches.
_DISABLED = """
    otel session-telemetry-otel session-log-deepseek session-title-llm
    llm-deepseek llm-deepseek-account deepseek-llm-api-extensions
    plugin-package-inventory-deepseek
    deepseek-account deepseek-auth credentials authorization
    plugin-manager tool-plugin-manager agent-instructions hmr settings
    tool-bash tool-pwsh tool-jobs tool-fs tool-fs-search tool-todo
    tool-goal tool-skill tool-agent-team tool-subagent tool-subagent-control
    tool-subagent-fork tool-workflow tool-web web web-search-deepseek
    web-deepseek-api web-fetch-http mcp-resources plan-mode
    skill-filesystem upstream-skills command-feedback
    subagent-spawn-in-process subagent-fork-in-process workflow-ptc ptc-runtime
""".split()


def executable() -> str:
    # No PATH fallback. A different dsh release can change the plugin graph.
    return str(_ROOT / ".bin" / "dsh")


def _check_packages() -> None:
    for package in _PACKAGES:
        try:
            manifest = _ROOT / "@deepseek-ai" / package / "package.json"
            if json.loads(manifest.read_text("utf-8"))["version"] != _VERSION:
                raise ValueError
        except (OSError, ValueError, KeyError, TypeError):
            raise RuntimeError(
                "DeepSeek Harness 版本不符，请运行 npm ci --prefix integrations/dsh"
            ) from None


def build(req: RuntimeRequest, home: Path, env: dict) -> tuple[list[str], tuple[Path, ...]]:
    if req.provider != "local":
        raise RuntimeError("DeepSeek Harness 仅支持本地 Ollama")
    _check_packages()
    provider = {
        "api": "openai-completions",
        "baseURL": endpoint(req.ollama_url) + "/v1",
        "apiKeyEnv": "ASTRA_LOCAL_PROVIDER",
        # Ollama maps reasoning_effort=none to think=false. Explicitly map
        # the provider's "off" value; omitting it can turn reasoning back on.
        "reasoning": "off",
        "compat": {
            "thinkingFormat": "openai",
            "supportsReasoningEffort": True,
            "supportsDeveloperRole": False,
        },
        "models": [
            {
                "id": req.model,
                "contextWindow": 32768,
                "maxTokens": 8192,
                "reasoningEfforts": {"off": "none", "low": "low"},
            }
        ],
        "retryPolicy": {"mode": "normal", "maxRetries": 0},
    }
    patches = [
        *({"id": name, "disabled": True} for name in _DISABLED),
        # Enforced on both tool declaration and execution, even for tools
        # registered indirectly by service plugins.
        {"id": "tool-registry-native", "config": {"allow": []}},
        {"id": "agent-default-model", "config": {"provider": "astra", "model": req.model}},
        {"id": "llm-pi-ai", "config": {"providers": {"astra": provider}}},
        # The CLI normally appends an extra user-role message describing its
        # temporary cwd and sandbox. The services still enforce the policy.
        {"id": "working-directory-context", "config": {"required": False}},
        {
            "id": "system-prompt",
            "config": {"personaPrefix": _INSTRUCTIONS, "includeRuntimeContext": False},
        },
    ]
    patch = home / "astra.patch.yml"
    # JSON is a YAML subset. Keep request data out of executable YAML syntax.
    patch.write_text(json.dumps(patches), encoding="utf-8")
    env.update(
        DSH_HOME=str(home / ".dsh"),
        DSH_TELEMETRY_DISABLED="1",
        DSH_TELEMETRY_MODE="DISABLED",
        DSH_PERMISSION_MODE="read-only",
        ASTRA_LOCAL_PROVIDER="ollama",
    )
    return [
        "--profile",
        "headless",
        "--patch",
        str(patch),
        "--json",
        "--permission-mode",
        "read-only",
        "--approval-policy",
        "never",
        "-",
    ], ()


class Harness(Protocol):
    """Use only the terminal body. Intermediate text can be truncated by dsh."""

    def decode(self, message: dict) -> Iterator[Event]:
        kind = message["type"]
        if kind == "error":
            raise RuntimeError("DeepSeek Harness 执行失败，请检查本地模型和运行配置")
        if kind == "session":
            yield from self.start(kind, message["sessionId"])
        elif not self.session_id:
            raise ValueError
        elif kind in {"tool_call", "tool_result"}:
            raise RuntimeError("DeepSeek Harness 尝试使用原生工具，已中止")
        elif kind == "status":
            phase = message["phase"]
            if phase == "step_start":
                yield {"type": "status", "text": "正在生成回复", "native_event": phase}
            elif phase == "step_end":
                counts = message.get("usage", {})
                if event := usage(phase, counts.get("inputTokens"), counts.get("outputTokens")):
                    yield event
        elif kind == "final":
            yield from self.start(kind, message["sessionId"])
            if (message.get("reason") or {}).get("kind") != "completed" or message.get("truncated"):
                raise RuntimeError("DeepSeek Harness 本轮未完整结束")
            self.done = True
            yield from self.delta(kind, message["text"])
