"""Start an isolated workbench and demonstrate a genuine cross-session handoff."""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import secrets
import webbrowser
from pathlib import Path
from urllib.parse import urlencode

import httpx
import uvicorn

from astra.app import create_app
from astra.local import local_provider
from astra.server import LocalServer
from scripts.live import ROOT, Client, Row, Unavailable, clean_copy, tool_results
from scripts.story_demo import story


def log(text: str):
    print(text, flush=True)


def choose(info: list[Row], model: str | None, runtime: str | None) -> tuple[str, str]:
    """Use installed, non-cloud weights only. Never silently swap an explicit choice."""
    available = {r["id"]: r["models"] for r in info if r["available"]}
    local = available.get("ollama", [])
    if not local:
        raise Unavailable("未发现已安装的本地模型。请检查 Ollama，演示未运行。")
    if not model:
        model = "qwen3.5:9b" if "qwen3.5:9b" in local else local[0]
    if model not in local:
        raise Unavailable("指定的本地模型不可用，演示未运行。")
    options = ("codex", "claude", "opencode", "ollama")
    if not runtime:
        runtime = next(r for r in options if model in available.get(r, []))
    if model not in available.get(runtime, []):
        raise Unavailable("指定的本地运行时不可用，演示未运行。")
    return model, runtime


def walkthrough(client: Client, model: str | None, runtime: str | None, auto_open: bool) -> bool:
    model, receiver = choose(client.call("/runtimes"), model, runtime)
    tag = secrets.token_hex(5)
    project = client.project(
        "潮汐笔记 · " + tag[:4].upper(),
        description="为海岸调查队设计离线优先的笔记工具。断网时可记录采样结果，联网后应保留两人同时编辑的内容。",
    )
    lead = project.agent(
        "Atlas",
        model,
        role="架构师",
        orchestrator=True,
        instructions="维护技术方案、依据与取舍。只把已核实信息当作事实。",
    )
    dev = project.agent(
        "Nova",
        model,
        runtime=receiver,
        role="开发工程师",
        instructions="根据可核对的团队资料给出简洁的中文建议，明确提案和决定的区别。",
    )
    qa = project.agent("Echo", model, role="测试工程师", instructions="复核并发、异常与恢复路径。")
    producer = project.session(lead, "离线合并协议")
    consumer = project.session(dev, "同步模块交接")
    project.session(qa, "质量检查")
    parent = project.call(
        "/tasks",
        {
            "agent_id": lead["id"],
            "title": "交付离线同步模块",
            "text": "梳理协议、客户端接入和回归验收。",
        },
    )
    project.call(
        "/tasks",
        {
            "agent_id": qa["id"],
            "parent_id": parent["id"],
            "title": "验证断网与重复提交",
            "text": "在两台设备离线修改同一条笔记后恢复网络，验证修改不会丢失。",
        },
    )
    project.remember(
        "失败尝试 · 时间戳覆盖",
        "仅保留最新时间戳会丢弃另一台设备的未同步内容。不要覆盖冲突记录。",
        kind="fact",
        category="failure",
        reason="本地示例中的现场复盘。",
    )

    def show(session):
        url = client.url + "/?" + urlencode({"project": project.id, "session": session["id"]})
        log("  " + url)
        if auto_open:
            webbrowser.open(url)

    log(f"项目已创建。Atlas 使用 Ollama，Nova 使用 {receiver}，模型均为本地 {model}。")
    log("1/2  Atlas 正在提交一条新提案。")
    title = "潮汐笔记离线合并协议"
    proposal = f"离线合并协议代号为 {tag}。并发修改保留两个版本，由用户选择或合并。"
    origin = project.run(
        producer,
        "请使用一次 remember 工具记录项目提案。"
        f"用精确标题「{title}」，逐字记录内容「{proposal}」，kind 设为 proposal，category 设为 decision。"
        "收到工具成功结果后，用一句中文确认，并明确这仍是提案。",
    )
    results = [m["result"] for m in tool_results(origin, "remember") if m["ok"]]
    if origin["state"] != "completed" or not results:
        log("Atlas 没有成功完成提案。请在工作台查看真实记录。" + origin["error"])
        show(producer)
        return False
    chosen = results[0]["id"]
    claim = next(v for v in project.call("/memory/" + chosen) if v["id"] == chosen)
    if tag not in claim["text"] or claim["agent_id"] != lead["id"] or claim["kind"] != "proposal":
        log("模型没有按要求记录随机代号或提案性质。可在记忆页核对与修订，未计为演示成功。")
        show(producer)
        return False
    log(f"  提案已保存，随机代号 {tag}。只有项目所有者可以核实为决定。")
    log("2/2  Nova 正在独立会话中检索并回答。")
    query = (
        "接手潮汐笔记离线合并协议。请先从团队提案中准确引用协议代号，再给出两条具体的客户端接入建议。"
        "用中文说明如何避免之前失败的做法。无需调用工具。"
    )
    result = project.run(consumer, query)
    ctx = result["context"]
    matched = any(
        i["id"] == chosen and i["cross_session"] and tag in i["text"] for i in ctx.get("items", [])
    )
    ok = bool(
        matched
        and result["state"] == "completed"
        and tag not in query
        and tag in result["calls"][0]["prompt"]
        and tag in result["calls"][-1]["output"]
        and result["session_id"] != origin["session_id"]
        and result["agent_id"] != origin["agent_id"]
    )
    if ok:
        log(
            f"交接成功。实际注入约 {ctx['used']} / {ctx['budget']} tokens。打开右上角的「检查器」核对来源。"
        )
    else:
        log("交接未通过。请检查真实提示、工具记录与回答。" + result["error"])
    show(consumer)
    return ok


def sequel(
    client: Client, model: str | None, runtime: str | None, auto_open: bool, report: Path | None = None
) -> bool:
    model, reader = choose(client.call("/runtimes"), model, runtime or "ollama")
    result = story(client, model, reader)
    url = client.url + result["link"]
    ok = all(result["checks"].values())
    log(
        "写作与审校线索核对成功。请阅读候选稿，决定是否采用。"
        if ok
        else "有线索未通过核对。请检查作者会话与审校记录。" + str(result["checks"])
    )
    log("  " + url)
    if auto_open:
        webbrowser.open(url)
    if report:
        # This is an owner export, including the private editorial record.
        with report.open("x", encoding="utf-8") as out:
            out.write(json.dumps(clean_copy(result), ensure_ascii=False, indent=2) + "\n")
        log("已保存本次演示的内部原始记录，包含审稿范围的内容。")
    return ok


async def serve(args):
    base = f"http://127.0.0.1:{args.port}"
    with local_provider(args.ollama_url, auto=True) as provider:
        app = create_app(ROOT / ".runtime/demo", provider, timeout=240)
        server = LocalServer(
            uvicorn.Config(
                app,
                host="127.0.0.1",
                port=args.port,
                access_log=False,
                ws="none",
                proxy_headers=False,
                timeout_graceful_shutdown=3,
            )
        )
        service = asyncio.create_task(server.serve())
        while not server.started:
            if service.done():
                return await service
            await asyncio.sleep(0.05)
        log("演示工作台已启动  " + base + "  ·  Ctrl+C 结束服务")
        client = Client(base)
        try:
            try:
                if args.story:
                    await asyncio.to_thread(
                        sequel, client, args.model, args.reader, args.open, args.story_report
                    )
                else:
                    await asyncio.to_thread(walkthrough, client, args.model, args.reader, args.open)
            except (Unavailable, RuntimeError, OSError, httpx.HTTPError) as exc:
                log("演示未完成。" + str(exc))
            finally:
                client.close()
            await service
        finally:
            if not service.done():
                server.should_exit = True
                await service


def main():
    parser = argparse.ArgumentParser(description="运行真实本机交接示例。每次启动创建一个独立演示项目。")
    parser.add_argument("--model", help="本机已有模型的完整标签")
    parser.add_argument("--story", action="store_true", help="载入合成写作项目，独立续写终章并审校")
    parser.add_argument(
        "--story-report", type=Path, help="把本次写作示例的完整记录另存为新文件，包含审稿信息"
    )
    parser.add_argument("--reader", choices=["ollama", "codex", "claude", "opencode", "dsh"])
    parser.add_argument("--open", action="store_true", help="演示结束后打开浏览器")
    parser.add_argument("--port", type=int, default=4784)
    parser.add_argument("--ollama-url", default=os.environ.get("ASTRA_OLLAMA_URL"))
    args = parser.parse_args()
    if not 1 <= args.port <= 65535:
        parser.error("端口无效")
    if args.story_report and (
        not args.story or args.story_report.exists() or not args.story_report.parent.is_dir()
    ):
        parser.error("--story-report 需与 --story 同用，请提供已有目录内的全新文件名")
    try:
        asyncio.run(serve(args))
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
