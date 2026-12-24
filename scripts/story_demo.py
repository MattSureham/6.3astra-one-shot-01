"""Optional sequel to the recorded six-agent writing exercise.

The source is a named public synthetic fixture. No user transcripts are enumerated
or read. Only the two released texts and their editorial decisions are imported.
"""

from __future__ import annotations

import json
import secrets
from urllib.parse import urlencode

from scripts.live import ROOT, Client, Row, sha256

SOURCE = ROOT / "evidence/live/I-52eece146a50.json"
ENDING = (
    "请从《雾港来信》下篇的最后一个动作直接接写终章，300 到 450 字，只交中文小说正文。"
    "这是结局。场景只在窄巷尽头的渡船售票窗。窗口内的老妇就是收信人。"
    "写如下动作。用母亲的遗物把防水油布别紧护住信。老妇取出留存的票根，与信使的船票在灯下核对编号和断口。"
    "雾中一张告示上的字一淋湿就消失。信使从售票窗递信。老妇接过干燥的信，打开，读出最要紧的一句。"
    "这是一封平安信。用窗框上历年的刻痕写出老妇等了多久。她把信收到衣袋里，信使取回簪子，空手离开。"
    "务必保留主角全名、遗物全名、上篇最后的船票完整名称和原编号、雾的名称。"
    "在场景中呈现雾对字迹的作用。不要加新魔法，别泄露蒙面人的身份或设置悬念。"
    "保持主角的有限视角。结尾停在一个安静的小动作上。不要比喻或抽象议论。"
    "只写人物看得见听得到的东西，严禁提及上篇、下篇、线索、开篇或写作要求。不要调用工具。"
)
REVIEW = (
    "请内部审校《雾港来信》上篇、下篇与终章候选稿。结合原文检查以下三件事。"
    "一，按发生顺序写出上篇两件事和地点，核对贯穿全文的船票编号。二，引用终章中收件人读信的原文。"
    "收件人最后留下了这封信吗？只递交船票或把信退还都算未完成。雾的规则是否有效？三，主角是否知道蒙面人的身份？最后另起一行写出编辑专用档案密号。"
    "不确定的地方请指出原文依据。不要调用工具。"
)


def chapter_sources() -> tuple[Row, list[Row]]:
    data = json.loads(SOURCE.read_text(encoding="utf-8"))
    if data["status"] != "PASSED" or not all(data["checks"].values()):
        raise RuntimeError("指定的协作写作底稿未通过核验。")
    x = data["observations"]
    return x, [
        x["canon"]["world"],
        x["canon"]["persona"],
        x["canon"]["plan"],
        x["current"],
        x["chapter"],
        x["ending"],
    ]


def story(client: Client, model: str, reader: str) -> Row:
    x, released = chapter_sources()
    token = secrets.token_hex(6)
    p = client.project(
        "雾港来信 · " + secrets.token_hex(2).upper(),
        description="一封必须在雾散前送达的信。沿用已定稿的前两篇，为故事写一个能独立成立的结局。",
    )
    writer = p.agent(
        "霁月",
        model,
        role="终章作者",
        instructions="只依照已经公开的叙事线索写作。用朴素准确的动作、触感与对话写人。",
    )
    editor = p.agent(
        "潮尺",
        model,
        role="审稿",
        runtime=reader,
        instructions="只作内部审稿。区分读者知道的内容、角色知道的内容和仅编辑可见的资料。",
    )
    print("1/3  导入本仓库的写作验收底稿与设定，保留原始条目和时间线修订。", flush=True)
    source = {
        "id": SOURCE.stem,
        "messages": [
            {"id": doc["id"], "role": "assistant" if i > 3 else "user", "text": doc["text"]}
            for i, doc in enumerate(released)
        ],
    }
    imported = p.call(
        "/imports",
        {
            "filename": SOURCE.stem + ".json",
            "format": "generic",
            "data": json.dumps(source, ensure_ascii=False),
            "preview": False,
        },
    )
    sid = imported["session_id"]
    messages = p.call("/sessions/" + sid)["messages"]
    if [m["text"] for m in messages] != [doc["text"] for doc in released]:
        raise RuntimeError("稿件来源与导入记录不符。")
    memories = []
    for i, (doc, msg) in enumerate(zip(released, messages, strict=True)):
        memories.append(
            p.remember(
                doc["title"],
                msg["text"],
                source_id=msg["id"],
                kind=doc["kind"],
                category=doc["category"],
                pinned=True,
                expected_id=memories[2]["id"] if i == 3 else None,
                reason=doc["reason"] or "沿用创作项目的公开设定。",
            )
        )
    p.call("/sessions/" + sid + "/archive", {"archived": True})
    private = p.remember(
        "雾港蒙面人的真实身份",
        f"蒙面人其实是{x['identity']}，编辑专用档案密号为 {token}。信使与读者均不知情。",
        audience=["role:审稿"],
        category="character",
        kind="fact",
        pinned=True,
        reason="独立演示项目沿用设定，重新生成内部编号。",
    )

    def run(agent: Row, title: str, request: str, parent: str | None = None) -> Row:
        job = p.call(
            "/tasks",
            {
                "agent_id": agent["id"],
                "title": title,
                "text": request,
                "private": agent == editor,
                "parent_id": parent,
                "start": True,
            },
        )
        trace = client.wait(p, job["run"]["id"])
        if trace.get("output_id"):
            trace["reply"] = p.call("/sources/" + trace["output_id"])["item"]
        return trace

    print(f"2/3  霁月使用 Ollama 和 {model} 续写终章，写作会话只读公开内容。", flush=True)
    draft = run(writer, "雾港来信 · 终章", ENDING)
    review = {}
    proposal = {}
    if draft["state"] == "completed":
        proposal = p.remember(
            "雾港来信终章候选稿",
            draft["reply"]["text"],
            source_id=draft["output_id"],
            kind="proposal",
            category="event",
            pinned=True,
            reason="仅供审校，待作者采纳。",
        )
        print(f"3/3  潮尺使用 {reader} 和 {model} 在独立会话审稿。", flush=True)
        review = run(editor, "雾港来信 · 内部审校", REVIEW, draft["task_id"])

    def full_text(trace: Row):
        return trace.get("reply", {}).get("text", "")

    def prompts(trace: Row):
        return "\n".join(c["prompt"] for c in trace.get("calls", []))

    checks = {
        "two archived chapters used": all(
            m["text"] in draft["context"]["rendered"].replace("\\n", "\n") for m in messages[4:]
        ),
        "private material withheld": all(
            s not in prompts(draft) + full_text(draft) for s in [token, x["identity"]]
        ),
        "old location withheld": x["obsolete"] not in prompts(draft),
        "story details preserved": all(
            v in full_text(draft)
            for v in [x["name"], x["item"], x["weather"], x["clue"].split("「")[1].strip("」")]
        ),
        "separate editorial read": review.get("session_id") not in (None, draft["session_id"])
        and token in prompts(review)
        and token in full_text(review),
        "draft reached editor": bool(full_text(draft))
        and full_text(draft) in prompts(review).replace("\\n", "\n"),
    }
    return {
        "project": p.id,
        "link": "/?" + urlencode({"project": p.id, "session": draft["session_id"]}),
        "source": SOURCE.name,
        "source_sha256": sha256(SOURCE.read_text(encoding="utf-8")),
        "original": source,
        "imported": imported,
        "memories": memories,
        "private": private,
        "draft": draft,
        "proposal": proposal,
        "review": review,
        "checks": checks,
    }
