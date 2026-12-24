"""Exercise the compiled UI with Chrome and a real loopback-only model in disposable storage."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import secrets
import tempfile
import time
import traceback
from pathlib import Path
from urllib.parse import urlparse

from playwright.sync_api import Browser, Page, expect, sync_playwright

from scripts.live import ROOT, Project, Row, Service, clean_copy, environment


def exercise(page: Page, daemon: Service, out: Path, report: Row) -> None:
    steps = report["steps"]
    page.set_default_timeout(7000)
    by = page.locator
    label = page.get_by_label
    dialog = by("dialog[open]")

    def check(title, outcome, **values):
        steps.append(dict(title=title, passed=bool(outcome), **values))
        print("ok" if outcome else "FAIL", title, flush=True)
        if not outcome:
            raise AssertionError(title)

    def button(name, root=page):
        return root.get_by_role("button", name=name, exact=True)

    def choose(member: str):
        by(".agent-identity").filter(has_text=member).click()
        expect(by(".breadcrumb button")).to_have_text(member)

    def nav(text: str):
        by(".sidebar .nav-item").filter(has_text=text).click()

    def close():
        page.keyboard.press("Escape")
        expect(dialog).to_have_count(0)

    def screen(name):
        # Never capture machine filesystem paths, even if run by another user.
        page.mouse.move(1, 1)
        page.wait_for_timeout(220)
        expect(by(".toast")).to_have_count(0, timeout=7000)
        width = page.evaluate("() => [document.documentElement.scrollWidth, window.innerWidth]")
        if width[0] > width[1]:
            raise AssertionError(("horizontal overflow", name, width))
        png = page.screenshot(
            path=out / (name + ".png"), animations="disabled", mask=[by(".right-panel .hint.path")]
        )
        report["screens"][name] = {
            "viewport": page.viewport_size,
            "sha256": hashlib.sha256(png).hexdigest(),
        }

    def post(text):
        label("发送消息", exact=True).fill(text)
        button("发送").click()
        button("中断运行").wait_for(timeout=20000)

    def state():
        return project.call("/state")

    page.goto(daemon.client.url)
    expect(page.get_by_text("创建你的项目", exact=True)).to_be_visible()
    expect(by("body")).to_contain_text("默认使用 Ollama", timeout=30000)
    screen("welcome")
    project_name = "星港 · 离线工作台"
    goal = "弱网下仍能访问自己的笔记。首次登录验证身份，重新联网时同步变更并检查设备撤销状态。"
    label("项目名称").fill(project_name)
    label("项目目标").fill(goal)
    page.get_by_text("软件开发").click()
    button("创建项目").click()
    expect(by(".agent-identity")).to_have_count(3)
    expect(by(".breadcrumb button")).to_have_text("Atlas")
    project = Project(daemon.client, daemon.client.call("/projects")[0])
    snapshot = state()
    agents = {a["name"]: a for a in snapshot["agents"]}
    agent_ids = {k: a["id"] for k, a in agents.items()}
    sid = {
        k: next(s["id"] for s in snapshot["sessions"] if s["agent_id"] == v)
        for k, v in agent_ids.items()
    }
    check(
        "new project and three real independent sessions",
        len(set(sid.values())) == 3
        and agents["Atlas"]["orchestrator"]
        and agents["Nova"]["access"] == "review"
        and all(a["provider"] == "local" and a["runtime"] == "ollama" for a in agents.values())
        and snapshot["memory"][0]["text"] == goal,
        project=project.id,
        sessions=sid,
        model=agents["Atlas"]["model"],
    )
    screen("workspace")
    atlas_link = page.url
    choose("Nova")
    nova_link = page.url
    label("发送消息", exact=True).fill("草稿保留测试")
    choose("Atlas")
    expect(label("发送消息", exact=True)).to_have_value("")
    choose("Nova")
    expect(label("发送消息", exact=True)).to_have_value("草稿保留测试")
    label("发送消息", exact=True).clear()
    second = page.context.new_page()
    second.set_default_timeout(7000)
    second.goto(atlas_link)
    expect(second.locator(".breadcrumb button")).to_have_text("Atlas")
    page.reload()
    expect(by(".breadcrumb button")).to_have_text("Nova")
    check(
        "tab-specific deep link and unsent drafts",
        sid["Atlas"] in second.url and sid["Nova"] in nova_link == page.url,
    )
    # Two actual browser windows use the same durable backend.
    token, revised = secrets.token_hex(6), secrets.token_hex(6)
    topic = "星港离线交接标记"
    button("记录知识", second).click()
    second.get_by_label("知识标题").fill(topic)
    second.get_by_label("知识性质").select_option("decision")
    second.get_by_label("分类").select_option("decision")
    second.get_by_placeholder("记录结论及必要的证据…").fill("离线交接只使用标记 " + token + "。")
    second.get_by_label("决策依据").fill("与移动端约定的首版协议。")
    second.get_by_text("置顶项目上下文", exact=True).click()
    button("保存记忆", second).click()
    expect(by(".right-panel")).to_contain_text(token)
    check(
        "second tab received the other tab's memory update",
        token in by(".right-panel").inner_text(),
        old=token,
        new=revised,
    )
    second.close()
    button("检查器").click()
    button("模拟检索").click()
    label("预览检索词").fill("星港离线交接标记")
    button("预览结果").click()
    expect(by(".inspector")).to_contain_text(token)
    check(
        "scoped context preview is read only", not project.call("/sessions/" + sid["Nova"])["messages"]
    )
    button("实际注入").click()
    label("消息工具范围").select_option("answer")
    expect(button("仅回答时不读取文件")).to_be_disabled()
    post("请给出星港离线交接标记的精确值，并用两条简短建议说明如何在弱网下同步笔记。不调用工具。")
    expect(by(".message:not(.from-user) .message-text")).to_contain_text(token, timeout=260000)
    expect(button("发送")).to_be_visible()
    expect(by(".meter i").first).to_be_visible()
    run_id = next(s["last_run_id"] for s in state()["sessions"] if s["id"] == sid["Nova"])
    trace = project.call("/runs/" + run_id)
    report["reader"] = trace
    check(
        "answer-only mode uses selected evidence with tools disabled",
        trace["config"]["tool_scope"] == "answer"
        and len(trace["calls"]) == 1
        and not any(e["kind"].startswith("tool.") for e in trace["events"]),
    )
    check(
        "answer used retrieved evidence and matched inspector",
        token in trace["calls"][0]["prompt"]
        and token in trace["calls"][-1]["output"]
        and token not in trace["context"]["query"]
        and len(trace["context"]["items"]) == by(".meter i").count()
        and trace["context"]["used"] <= trace["context"]["budget"],
        run=run_id,
        used=trace["context"]["used"],
        budget=trace["context"]["budget"],
    )
    screen("inspector")
    button("原始提示").click()
    expect(dialog.locator("pre").first).to_have_text(trace["calls"][0]["prompt"])
    button("执行记录", dialog).click()
    expect(dialog.locator(".event-track")).to_be_visible()
    expect(dialog).to_contain_text("仅回答")
    check(
        "actual prompts, outputs and event journal", dialog.locator(".event-track details").count() > 1
    )
    close()
    nav("项目记忆")
    by(".knowledge-name").filter(has_text=topic).click()
    button("编辑或核实", dialog).click()
    page.get_by_placeholder("记录结论及必要的证据…").fill("离线交接只使用标记 " + revised + "。")
    label("修订原因").fill("旧版会和设备编号混淆，更新协议。")
    button("保存新版本").click()
    expect(dialog).to_have_count(0)
    by(".knowledge-name").filter(has_text=topic).click()
    expect(by(".revision.active")).to_contain_text(revised)
    expect(by(".revision.superseded")).to_contain_text(token)
    check("revision and retirement shown", "更新协议" in by(".revision.superseded").inner_text())
    screen("versions")
    close()
    nav("会话工作台")
    button("检查器").click()
    expect(by(".evidence-row.expired").first).to_contain_text("现在已失效")
    button("模拟检索").click()
    label("预览检索词").fill(topic)
    button("预览结果").click()
    expect(by(".inspector")).to_contain_text(revised)
    check("retired evidence only in prior snapshots", token not in by(".inspector").inner_text())
    button("共享上下文").click()
    # User sees the proposal before approving a real model call.
    fname = "release-" + secrets.token_hex(3) + ".txt"
    content = secrets.token_hex(6)
    label("消息工具范围").select_option("workspace")
    post(
        f'Use the write tool once to create the new file "{fname}" with exact text "{content}". After approval reply SAVED. No other tools.'
    )
    button("审查变更").first.wait_for(timeout=250000)
    button("审查变更").first.click()
    expect(dialog.locator(".diff")).to_contain_text(content)
    pending = state()["approvals"][0]
    item = project.call("/approvals/" + pending["id"])
    target = project.workspace / fname
    button("核对当前文件", dialog).click()
    expect(dialog.locator(".disk-check")).to_contain_text("当前文件不存在")
    comparison = project.call("/approvals/" + pending["id"] + "/check")
    check(
        "on-disk comparison before approval is read only",
        not target.exists()
        and comparison["state"] == "pending"
        and comparison["matches_baseline"]
        and not comparison["matches_proposal"],
        comparison=comparison,
    )
    check(
        "fresh diff before any file change",
        not target.exists() and item["payload"]["path"] == fname and item["payload"]["text"] == content,
        pending=item,
    )
    screen("review")
    button("批准并写入").click()
    expect(button("发送")).to_be_visible(timeout=260000)
    receipt = by(".run-buttons").filter(has_text="已批准写入 1 次")
    expect(receipt).to_be_visible()
    button("检查器").click()
    feedback = by(".cost-line").filter(has_text=fname)
    expect(feedback).to_be_visible()
    checksum = hashlib.sha256(target.read_bytes()).hexdigest()
    expect(feedback).to_contain_text(checksum[:12])
    completed = project.call("/runs/" + item["run_id"])
    report["writer"] = completed
    check(
        "workspace mode writes with approval and preserves project knowledge",
        completed["config"]["tool_scope"] == "workspace"
        and [e["data"]["tool"] for e in completed["events"] if e["kind"] == "tool.request"] == ["write"]
        and not any(e["kind"] == "memory.active" for e in completed["events"]),
    )
    check(
        "visible write receipt, tool tokens and file checksum",
        completed["approvals"][0]["result"]["file"]["sha256"] == checksum
        and completed["calls"][-1]["usage"]["astra"]["feedback"] > 0
        and completed["state"] == "completed",
    )
    feedback.scroll_into_view_if_needed()
    screen("tool-costs")
    button("已批准写入 1 次", receipt).click()
    entry = dialog.locator(".event-track details").filter(has_text="已批准")
    entry.locator("summary").click()
    button("查看审批", entry).click()
    button("核对当前文件", dialog).click()
    expect(dialog.locator(".disk-check")).to_contain_text("当前内容与提案一致")
    expect(dialog.locator(".disk-check")).to_contain_text(checksum)
    comparison = project.call("/approvals/" + pending["id"] + "/check")
    check(
        "historical approval can be matched to the file without a new write",
        comparison["state"] == "approved"
        and comparison["matches_proposal"]
        and checksum == comparison["current_sha256"] == comparison["proposed_sha256"]
        and not comparison["matches_baseline"],
        comparison=comparison,
    )
    screen("disk-check")
    close()
    button("文件").click()
    by(".file-row").filter(has_text=fname).click()
    expect(by(".file-body")).to_have_text(content)
    check(
        "approval installed precisely the proposed file",
        target.read_text() == content,
        approval=project.call("/approvals/" + pending["id"]),
    )
    # Communication, archive/restore and additional runtime/model settings.
    button("成员间通信").click()
    label("发件人").select_option(agent_ids["Nova"])
    label("收件人").select_option(agent_ids["Echo"])
    label("消息内容").fill("离线交接已经实现，请复核 " + fname)
    button("发送并打开会话").click()
    expect(by(".from-peer")).to_contain_text(fname)
    check("mailbox delivered to selected agent", sid["Echo"] in page.url)
    button("重命名或归档会话").click()
    button("归档会话").click()
    button("确认归档").click()
    expect(button("恢复")).to_be_visible()
    button("恢复").click()
    expect(label("发送消息", exact=True)).to_be_visible()
    check("archived and restored with the same message", fname in by(".from-peer").inner_text())
    button("添加 Agent").click()
    page.get_by_placeholder("Agent 名称").fill("Iris")
    page.get_by_placeholder("职责、工作方式和输出要求…").fill("核对发布记录并注明来源。")
    dialog.get_by_label("运行时").select_option("codex")
    dialog.get_by_label("模型", exact=True).select_option(agents["Atlas"]["model"])
    dialog.get_by_label("工作区权限").select_option("none")
    dialog.get_by_label("初始上下文预算").fill("1600")
    screen("agent")
    button("创建并开始会话").click()
    expect(by(".breadcrumb button")).to_have_text("Iris")
    iris = next(a for a in state()["agents"] if a["name"] == "Iris")
    check(
        "created agent with own CLI, visibility and budget",
        iris["runtime"] == "codex" and iris["access"] == "none" and iris["budget"] == 1600,
    )
    nav("任务")
    button("新建任务").click()
    label("任务标题").fill("离线身份验证")
    label("任务详情").fill("核对协议与撤销规则，整理测试结论。")
    label("任务工具范围").select_option("read")
    dialog.get_by_label("负责人").select_option(agent_ids["Atlas"])
    button("创建任务").click()
    by("h3").filter(has_text="离线身份验证").click()
    button("添加子任务").click()
    label("任务标题").fill("设备丢失后的离线撤销")
    dialog.get_by_label("负责人").select_option(agent_ids["Nova"])
    label("任务工具范围").select_option("workspace")
    label("交付文件").fill(fname)
    expect(label("任务工具范围").locator("option[value=read]")).to_be_disabled()
    screen("task-scope")
    button("创建任务").click()
    by("h3").filter(has_text="设备丢失后的离线撤销").click()
    expect(dialog).to_contain_text(fname)
    button("手动验收").click()
    expect(by(".task-parent")).to_contain_text("离线身份验证")
    tasks = project.call("/tasks")
    child = next(t for t in tasks if t["parent_id"])
    check(
        "task levels retain independent owner-selected tool scopes",
        child["metadata"]["tool_scope"] == "workspace"
        and next(t for t in tasks if not t["parent_id"])["metadata"]["tool_scope"] == "read",
    )
    check(
        "task tree and manual completion",
        child["state"] == "done"
        and child["metadata"]["deliverable"] == fname
        and child["parent_id"] == next(t["id"] for t in tasks if not t["parent_id"]),
        tasks=tasks,
    )
    screen("tasks")
    label("搜索任务").fill("设备丢失")
    expect(by(".task-card")).to_have_count(1)
    check("filtered task still links to its parent", "离线身份验证" in by(".task-parent").inner_text())
    label("搜索任务").clear()
    expect(by(".task-card")).to_have_count(2)
    nav("导入历史")
    import_id, history = secrets.token_hex(6), secrets.token_hex(6)
    file = {
        "name": "field-log.json",
        "mimeType": "application/json",
        "buffer": json.dumps(
            {
                "id": import_id,
                "messages": [
                    {"id": "m1", "role": "user", "text": "离线交接之前有过什么问题？"},
                    {"id": "m2", "role": "assistant", "text": "重放失败的工单是 " + history + "。"},
                ],
            }
        ).encode(),
    }
    label("选择会话文件").set_input_files(file)
    button("预览导入").click()
    expect(by(".import-review")).to_contain_text(history)
    check("preview does not create an import", not any(s["imported"] for s in state()["sessions"]))
    button("导入 2 条").click()
    expect(by(".message-text").last).to_contain_text(history)
    imported = next(s for s in state()["sessions"] if s["imported"])
    check(
        "read-only imported transcript",
        imported["message_count"] == 2 and not label("发送消息", exact=True).count(),
    )
    button("归档历史").click()
    button("确认归档").click()
    expect(button("恢复历史")).to_be_visible()
    archived = project.call("/sessions/" + imported["id"])
    check(
        "import can be archived without losing evidence",
        archived["session"]["archived"] and history in archived["messages"][-1]["text"],
    )
    button("恢复历史").click()
    expect(button("归档历史")).to_be_visible()
    nav("跨会话搜索")
    label("检索项目历史").fill(history)
    button("展开筛选").click()
    label("按会话过滤").select_option(imported["id"])
    by('input[type="date"]').first.fill("2001-01-01")
    expect(by(".search-row")).to_have_count(1)
    by(".search-row .result-link").filter(has_text=history).click()
    expect(dialog.locator(".source-text")).to_contain_text(history)
    check(
        "history filters and original record",
        "field-log.json" in dialog.inner_text(),
        historical=history,
    )
    close()
    page.goto(nova_link)
    expect(by(".run-buttons").filter(has_text="已批准写入 1 次")).to_be_visible()
    expect(label("消息工具范围")).to_have_value("workspace")
    # A non-pinned owner term has no lexical overlap with its English alias.
    # Check the stored record and the reason actually shown in the inspector.
    canonical, alias = "移动端归档集" + secrets.token_hex(2), "Zenith" + secrets.token_hex(3)
    button("共享上下文").click()
    button("记录知识").click()
    label("知识标题").fill(canonical)
    label("知识性质").select_option("fact")
    label("分类").select_option("term")
    label("术语别名").fill(alias)
    page.get_by_placeholder("记录结论及必要的证据…").fill("指已校验的离线笔记集合。")
    button("保存记忆").click()
    expect(by(".right-panel")).to_contain_text(canonical)
    term = next(m for m in state()["memory"] if m["title"] == canonical)
    button("检查器").click()
    button("模拟检索").click()
    label("预览检索词").fill(alias)
    button("预览结果").click()
    row = by(".inspector .evidence-row").filter(has_text=canonical)
    expect(row).to_have_count(1)
    if row.locator(".evidence-name").get_attribute("aria-expanded") != "true":
        row.locator(".evidence-name").click()
    expect(row.locator(".evidence-body")).to_contain_text("术语别名 · " + alias)
    check(
        "user-confirmed term located and explained through a project alias",
        term["metadata"]["aliases"] == [alias] and alias not in term["text"] and not term["pinned"],
        record=term,
        reason=row.locator(".reason").inner_text(),
    )
    screen("glossary")
    button("实际注入").click()
    button("项目与运行时设置").click()
    dialog.locator(".setting-line").filter(has_text="外观").click()
    close()
    expect(by("html")).to_have_attribute("data-theme", "dark")
    screen("dark")
    button("项目与运行时设置").click()
    dialog.locator(".setting-line").filter(has_text="外观").click()
    close()
    page.set_viewport_size({"width": 390, "height": 844})
    expect(button("展开导航")).to_be_visible()
    page.wait_for_function(
        "() => { const t = document.querySelector('.thread'); return t && t.scrollHeight - t.scrollTop - t.clientHeight < 3 }"
    )
    screen("mobile")
    button("展开侧栏").click()
    expect(by(".right-panel")).to_be_visible()
    button("共享上下文").click()
    expect(by(".right-panel")).to_contain_text(revised)
    screen("mobile-context")
    page.keyboard.press("Escape")
    button("展开导航").click()
    choose("Atlas")
    expect(label("发送消息", exact=True)).to_be_visible()
    check(
        "dark theme, phone viewport and drawers", page.evaluate("() => document.body.scrollWidth <= 390")
    )
    page.set_viewport_size({"width": 1440, "height": 900})
    # Reconnect EventSource without a reload. Same URL, same data, new process.
    port = urlparse(daemon.client.url).port
    daemon.stop()
    expect(by(".local-bar")).not_to_contain_text("已连接", timeout=18000)
    project.client = daemon.start(port=port)
    expect(by(".local-bar")).to_contain_text("已连接", timeout=20000)
    expect(by(".right-panel")).to_contain_text(revised)
    check(
        "reconnected after daemon restart",
        len(state()["agents"]) == 4
        and daemon.starts[0]["server_pid"] != daemon.starts[-1]["server_pid"],
    )
    check("no browser errors", not report["errors"], errors=report["errors"])


def run(browser: Browser, daemon: Service, out: Path, report: Row):
    context = browser.new_context(
        viewport={"width": 1440, "height": 900}, locale="zh-CN", color_scheme="light"
    )
    page = context.new_page()
    context.on("weberror", lambda e: report["errors"].append(str(e.error)))
    context.on(
        "response",
        lambda r: report["errors"].append([r.status, urlparse(r.url).path]) if r.status >= 400 else None,
    )
    try:
        exercise(page, daemon, out, report)
    finally:
        if report["errors"]:
            print(report["errors"])
        if not report["steps"] or report["steps"][-1]["title"] != "no browser errors":
            print(page.locator("body").inner_text()[-1250:])
            error_dir = ROOT / ".lab"
            error_dir.mkdir(exist_ok=True)
            page.screenshot(path=error_dir / "browser-error.png")
        context.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, default=Path(".lab/browser"))
    parser.add_argument("--channel", default="chrome")
    parser.add_argument(
        "--ollama-url", default=os.environ.get("ASTRA_OLLAMA_URL", "http://127.0.0.1:11434")
    )
    args = parser.parse_args()
    if not (ROOT / "web/dist/index.html").exists():
        parser.error("run ./start --build-only before the browser test")
    args.out.mkdir(parents=True, exist_ok=True)
    report = dict(
        environment=environment(), started=time.time(), steps=[], screens={}, errors=[], status="FAILED"
    )
    with tempfile.TemporaryDirectory(prefix="astra-browser-") as raw:
        daemon = Service(Path(raw), args.ollama_url, frozen=False)
        report["servers"] = daemon.starts
        try:
            with daemon, sync_playwright() as pw:
                browser = pw.chromium.launch(channel=args.channel or None, headless=True)
                report["browser"] = browser.version
                run(browser, daemon, args.out, report)
                browser.close()
                report["database"] = daemon.integrity()
            report["status"] = "PASSED"
        except Exception as e:
            traceback.print_exc()
            report["problem"] = str(e)[:2000]
        finally:
            report["elapsed_seconds"] = round(time.time() - report["started"], 3)
            (args.out / "results.json").write_text(
                json.dumps(clean_copy(report), indent=2, ensure_ascii=False) + "\n"
            )
    print(report["status"])
    raise SystemExit(report["status"] != "PASSED")


if __name__ == "__main__":
    main()
