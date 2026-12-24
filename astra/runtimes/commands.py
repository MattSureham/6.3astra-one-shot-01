"""Command builders. Each process gets fresh storage and a prompt via stdin."""

import json
import os
import sys
from pathlib import Path

from .base import RuntimeRequest
from .ollama import endpoint

INSTRUCTIONS = (
    "You are a project agent. Follow the task and project protocol supplied in the prompt. "
    "Use the project protocol for tool requests. Do not use native commands or external tools."
)


def environment(home: Path) -> dict[str, str]:
    # In particular, do not inherit nested-agent flags, hooks, session handles,
    # proxies, preload options, API credentials or tracing endpoints.
    (home / "tmp").mkdir()
    return {
        "PATH": os.environ.get("PATH", os.defpath),
        "HOME": str(home),
        "TMPDIR": str(home / "tmp"),
        "LANG": "en_US.UTF-8",
        "NO_PROXY": "127.0.0.1,localhost,::1",
        "no_proxy": "127.0.0.1,localhost,::1",
        "NO_COLOR": "1",
        "GIT_CEILING_DIRECTORIES": str(home),
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_CONFIG_GLOBAL": "/dev/null",
        "XDG_CACHE_HOME": str(home / ".cache"),
        "XDG_CONFIG_HOME": str(home / ".config"),
        "XDG_DATA_HOME": str(home / ".local" / "share"),
        "XDG_STATE_HOME": str(home / ".local" / "state"),
    }


def inherit(env: dict, *keys: str) -> None:
    env.update({key: os.environ[key] for key in keys if key in os.environ})


def sandbox(home: Path, local_url: str | None, write_paths: tuple[Path, ...] = ()) -> list[str]:
    """macOS Seatbelt for subprocess side effects in addition to CLI policy."""
    if sys.platform != "darwin":
        return []
    args = ["/usr/bin/sandbox-exec"]
    rules = ["(version 1)", "(allow default)", "(deny file-write*)"]
    allowed = ['(literal "/dev/null")']
    for number, directory in enumerate((home, *write_paths)):
        name = f"ASTRA_SCOPE_{number}"
        args.extend(["-D", f"{name}={directory.resolve()}"])
        allowed.append(f'(subpath (param "{name}"))')
    rules.append(f"(allow file-write* {' '.join(allowed)})")
    if local_url is not None:
        port = int(endpoint(local_url).rsplit(":", 1)[-1])
        rules.extend(
            ["(deny network-outbound)", f'(allow network-outbound (remote tcp "localhost:{port}"))']
        )
    return [*args, "-p", " ".join(rules)]


def codex(req: RuntimeRequest, home: Path, env: dict) -> tuple[list[str], tuple[Path, ...]]:
    instructions = home / "instructions.txt"
    instructions.write_text(INSTRUCTIONS, encoding="utf-8")
    args = [
        "exec",
        "--json",
        "--ephemeral",
        "--skip-git-repo-check",
        "--ignore-user-config",
        "--sandbox",
        "read-only",
        "--model",
        req.model,
    ]
    config = [
        "project_doc_max_bytes=0",
        'web_search="disabled"',
        'approval_policy="never"',
        f"model_instructions_file={json.dumps(str(instructions), ensure_ascii=False)}",
        "check_for_update_on_startup=false",
        "analytics.enabled=false",
        "feedback.enabled=false",
        "mcp_servers={}",
    ]
    write_paths = ()
    if req.provider == "local":
        codex_home = home / ".codex"
        codex_home.mkdir()
        # Explicit provider instead of --oss to avoid CLIs trying to pull a missing tag.
        config.extend(
            [
                'model_provider="astra-local"',
                'model_providers.astra-local={name="Astra Local",'
                f'base_url="{endpoint(req.ollama_url)}/v1",wire_api="responses",'
                "requires_openai_auth=false,request_max_retries=0,stream_max_retries=0}",
            ]
        )
    else:
        inherit(env, "CODEX_API_KEY", "OPENAI_API_KEY", "OPENAI_BASE_URL")
        # A blank/relative CODEX_HOME must never grant the daemon's working
        # directory to a subprocess. Environment-key mode needs no exception.
        if env.get("CODEX_API_KEY") or env.get("OPENAI_API_KEY"):
            codex_home = home / ".codex"
            codex_home.mkdir()
        else:
            state = Path(os.environ.get("CODEX_HOME", Path.home() / ".codex")).expanduser()
            if not state.is_absolute():
                raise RuntimeError("CODEX_HOME 必须为 Codex 专用目录的绝对路径")
            codex_home = state.resolve()
            protected = [Path.home().resolve(), Path.cwd().resolve(), home.resolve()]
            if codex_home.name not in {".codex", "codex"} or any(
                codex_home == path
                or codex_home in path.parents
                or (
                    codex_home.exists()
                    and any(codex_home.samefile(p) for p in (path, *path.parents) if p.exists())
                )
                for path in protected
            ):
                raise RuntimeError("配置登录仅支持独立的 .codex 或 codex 状态目录")
            write_paths = (codex_home,)
    env["CODEX_HOME"] = str(codex_home)
    for setting in config:
        args.extend(["-c", setting])
    for feature in (
        "shell_tool",
        "shell_snapshot",
        "multi_agent",
        "hooks",
        "apps",
        "browser_use",
        "computer_use",
        "image_generation",
        "plugins",
        "js_repl",
        "skill_mcp_dependency_install",
        "view_image",
        "unbounded_connection_retries",
        "workspace_dependencies",
        "goals",
        "code_mode",
        "multi_agent_v2",
    ):
        args.extend(["--disable", feature])
    return [*args, "-"], write_paths


def claude(req: RuntimeRequest, home: Path, env: dict) -> tuple[list[str], tuple[Path, ...]]:
    args = [
        "-p",
        "--verbose",
        "--model",
        req.model,
        "--no-session-persistence",
        "--disable-slash-commands",
        "--permission-mode",
        "dontAsk",
        "--no-chrome",
        "--tools",
        "",
        "--strict-mcp-config",
        "--system-prompt",
        INSTRUCTIONS,
        "--output-format",
        "stream-json",
        "--include-partial-messages",
    ]
    env.update(
        CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC="1",
        CLAUDE_CODE_DISABLE_GIT_INSTRUCTIONS="1",
        DISABLE_AUTOUPDATER="1",
        CLAUDE_CONFIG_DIR=str(home / ".claude"),
    )
    if req.provider == "local":
        # Keep local tool turns responsive on models that otherwise spend the
        # entire deadline in extended thinking. No change to configured accounts.
        env.update(
            ANTHROPIC_BASE_URL=endpoint(req.ollama_url),
            ANTHROPIC_API_KEY="ollama",
            MAX_THINKING_TOKENS="0",
        )
        args.append("--bare")
    else:
        inherit(
            env,
            "ANTHROPIC_API_KEY",
            "ANTHROPIC_AUTH_TOKEN",
            "ANTHROPIC_BASE_URL",
            "CLAUDE_CODE_OAUTH_TOKEN",
        )
        # An explicit CLAUDE_CONFIG_DIR also namespaces the Keychain entry.
        # Keep HOME disposable. Only opt into the default Keychain namespace
        # when the user selected configured mode without an auth override.
        if not any(
            env.get(key)
            for key in (
                "ANTHROPIC_API_KEY",
                "ANTHROPIC_AUTH_TOKEN",
                "CLAUDE_CODE_OAUTH_TOKEN",
                "ANTHROPIC_BASE_URL",
            )
        ):
            env.pop("CLAUDE_CONFIG_DIR")
        # Prevent user and project hooks or plugins from running side effects.
        args.extend(
            ["--setting-sources", "", "--settings", '{"disableAllHooks":true,"autoMemoryEnabled":false}']
        )
    return args, ()


def opencode(req: RuntimeRequest, home: Path, env: dict) -> tuple[list[str], tuple[Path, ...]]:
    env.update(
        OPENCODE_DISABLE_PROJECT_CONFIG="1",
        OPENCODE_DISABLE_EXTERNAL_SKILLS="1",
        OPENCODE_DISABLE_CLAUDE_CODE="1",
        OPENCODE_DISABLE_AUTOUPDATE="1",
        OPENCODE_DISABLE_MODELS_FETCH="1",
        OPENCODE_DISABLE_DEFAULT_PLUGINS="1",
        OPENCODE_DB=str(home / "state.db"),
    )
    config = {
        "permission": {"*": "deny"},
        "autoupdate": False,
        "snapshot": False,
        "share": "disabled",
        "agent": {"astra": {"mode": "primary", "prompt": INSTRUCTIONS, "permission": {"*": "deny"}}},
    }
    if req.provider == "local":
        provider = "astra"
        model = f"{provider}/{req.model}"
        config["provider"] = {
            provider: {
                "npm": "@ai-sdk/openai-compatible",
                "name": "Local Ollama",
                "options": {"baseURL": endpoint(req.ollama_url) + "/v1"},
                "models": {req.model: {"name": req.model}},
            }
        }
    else:
        provider, sep, _ = req.model.partition("/")
        if not sep:
            raise RuntimeError("OpenCode 需要 provider/model 格式的模型 ID")
        model = req.model
        # Only allow keys for the selected provider. Keep the database, logs,
        # settings and plugin discovery rooted in the disposable home.
        keys = {
            "anthropic": ("ANTHROPIC_API_KEY",),
            "openai": ("OPENAI_API_KEY",),
            "google": ("GOOGLE_GENERATIVE_AI_API_KEY", "GEMINI_API_KEY"),
        }
        inherit(env, *keys.get(provider, (f"{provider.upper().replace('-', '_')}_API_KEY",)))
        if inline := os.environ.get("OPENCODE_AUTH_CONTENT"):
            try:
                auth = json.loads(inline)
            except ValueError:
                raise RuntimeError("OpenCode 认证环境变量格式错误") from None
            if isinstance(auth, dict) and isinstance(auth.get(provider), dict):
                env["OPENCODE_AUTH_CONTENT"] = json.dumps({provider: auth[provider]})
    config.update(model=model, small_model=model, enabled_providers=[provider])
    env["OPENCODE_CONFIG_CONTENT"] = json.dumps(config)
    return ["run", "--format", "json", "--pure", "--agent", "astra", "-m", model, "--title", "Astra"], ()
