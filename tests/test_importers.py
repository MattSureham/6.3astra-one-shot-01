import json
import secrets

import pytest

from astra import importers
from astra.importers import parse_history


def _lines(rows):
    return "\n".join(json.dumps(row, ensure_ascii=False) for row in rows)


def _roles(result):
    return [(msg["role"], msg["text"]) for msg in result["records"]]


@pytest.mark.parametrize("style", ["array", "envelope", "jsonl"])
def test_generic_incremental_idempotent_and_original_source(style):
    source = secrets.token_hex(8)
    question = secrets.token_hex(5)
    items = [
        {"id": "u", "role": "user", "content": question, "timestamp": "2026-05-05T11:12:00+08:00"},
        {"role": "assistant", "content": [{"type": "text", "text": "确认"}]},
        {"role": "assistant", "content": [{"type": "text", "text": "确认"}]},
    ]

    def encode():
        if style == "array":
            return json.dumps(items, ensure_ascii=False)
        if style == "jsonl":
            return _lines(items)
        return json.dumps({"session_id": source, "title": "迁移测试", "messages": items}, indent=2)

    data = "\ufeff" + encode()
    first = parse_history(data)
    assert first == parse_history(data, "generic")
    assert first["format"] == "generic"
    assert first["external_id"] == (source if style == "envelope" else "")
    assert first["title"] == ("迁移测试" if style == "envelope" else "")
    assert not first["errors"]
    assert first["skipped"] == 0
    assert _roles(first) == [("user", question), ("assistant", "确认"), ("assistant", "确认")]
    assert first["records"][0]["timestamp"] == "2026-05-05T03:12:00.000000Z"
    assert first["records"][0]["external_id"] == "u"
    assert [row["raw"] for row in first["records"]] == items
    assert [row["line"] for row in first["records"]] == [1, 2, 3]
    assert len({row["external_id"] for row in first["records"]}) == 3
    items.append({"role": "system", "text": "作为引用保存", "id": 0})
    second = parse_history(encode())
    assert second["records"][:-1] == first["records"]
    assert second["records"][-1]["external_id"] == "0"


def test_changed_id_preserved_for_db_conflict_detection():
    rows = [{"id": "same", "role": "assistant", "text": value} for value in ("first", "second")]
    result = parse_history(_lines(rows))
    assert _roles(result) == [("assistant", "first"), ("assistant", "second")]
    assert [row["external_id"] for row in result["records"]] == ["same", "same"]


def test_codex_legacy_and_paginated_mirrors_repeated_new_turns():
    sid = secrets.token_hex(8)
    text = secrets.token_hex(5)
    first = [
        {"type": "session_meta", "payload": {"id": sid, "base_instructions": "SKIP"}},
        {"type": "turn_context", "payload": {"env": "SKIP"}},
        {
            "type": "response_item",
            "payload": {"type": "message", "role": "developer", "content": "SKIP"},
        },
        {
            "type": "response_item",
            "payload": {
                "type": "message",
                "role": "user",
                "content": [{"type": "input_text", "text": "<environment_context>SKIP"}],
            },
        },
        {"type": "event_msg", "payload": {"type": "user_message", "message": text}},
        {
            "type": "response_item",
            "payload": {
                "type": "message",
                "role": "user",
                "content": [{"type": "input_text", "text": text}],
            },
        },
        {"type": "response_item", "payload": {"type": "reasoning", "summary": [{"text": "SKIP"}]}},
        {
            "type": "response_item",
            "payload": {
                "type": "message",
                "role": "assistant",
                "id": "asst1",
                "content": [{"type": "output_text", "text": "answer"}],
            },
        },
        {"type": "event_msg", "payload": {"type": "agent_message", "message": "answer"}},
        {"type": "event_msg", "payload": {"type": "task_complete", "last_agent_message": "answer"}},
    ]
    rest = [
        {"type": "event_msg", "payload": {"type": "task_started"}},
        {
            "type": "response_item",
            "payload": {
                "type": "message",
                "role": "user",
                "id": "u2",
                "content": [{"type": "input_text", "text": text}],
            },
        },
        {
            "type": "event_msg",
            "payload": {
                "type": "item_completed",
                "item": {
                    "type": "UserMessage",
                    "id": "u2-other",
                    "content": [{"type": "text", "text": text}],
                },
            },
        },
        {
            "type": "event_msg",
            "payload": {
                "type": "item_completed",
                "item": {"type": "Reasoning", "id": "r2", "content": [{"type": "Text", "text": "SKIP"}]},
            },
        },
        {
            "type": "event_msg",
            "payload": {
                "type": "item_completed",
                "item": {
                    "type": "AgentMessage",
                    "id": "asst2",
                    "content": [{"type": "Text", "text": "answer"}],
                },
            },
        },
        {
            "type": "response_item",
            "payload": {
                "type": "message",
                "role": "assistant",
                "id": "asst2",
                "content": [{"type": "output_text", "text": "answer"}],
            },
        },
    ]
    parsed = parse_history(_lines(first + rest))
    assert parsed["external_id"] == sid
    assert parsed["format"] == "codex"
    assert not parsed["errors"]
    assert parsed["skipped"] == len(first + rest) - 4
    assert _roles(parsed) == [("user", text), ("assistant", "answer")] * 2
    assert [row["line"] for row in parsed["records"]] == [5, 8, 12, 15]
    assert parsed["records"][:2] == parse_history(_lines(first), "codex")["records"]
    assert "SKIP" not in json.dumps(parsed)


def test_codex_tools_different_representations_and_distinct_calls():
    rows = [
        {
            "type": "response_item",
            "payload": {
                "type": "function_call",
                "name": "read_file",
                "call_id": "1",
                "arguments": '{"path":"src.ts"}',
            },
        },
        {
            "type": "event_msg",
            "payload": {"type": "exec_command_end", "call_id": "1", "aggregated_output": "line one"},
        },
        {
            "type": "response_item",
            "payload": {"type": "function_call_output", "call_id": "1", "output": "exit 0, line one"},
        },
        {
            "type": "response_item",
            "payload": {
                "type": "function_call_output",
                "call_id": "2",
                "output": [{"type": "input_text", "text": "line one"}],
            },
        },
    ]
    result = parse_history(_lines(rows))
    assert _roles(result) == [
        ("tool", 'read_file {"path":"src.ts"}'),
        ("tool", "line one"),
        ("tool", "line one"),
    ]
    assert [item["external_id"] for item in result["records"]] == ["call:1", "result:1", "result:2"]


def test_claude_split_blocks_tools_and_strip_private_blocks():
    sid = secrets.token_hex(12)
    messages = [
        {"type": "file-history-snapshot", "snapshot": "SKIP"},
        {"type": "custom-title", "customTitle": "既有项目", "sessionId": sid},
        {
            "type": "user",
            "sessionId": sid,
            "uuid": "u",
            "timestamp": 1700000000,
            "message": {"role": "user", "content": "请评审"},
        },
        {
            "type": "assistant",
            "sessionId": sid,
            "uuid": "a",
            "timestamp": 1700000000000,
            "message": {
                "role": "assistant",
                "content": [
                    {"type": "thinking", "thinking": "SKIP", "signature": "SKIP"},
                    {"type": "text", "text": "先读文件"},
                    {"type": "tool_use", "id": "tool-1", "name": "read", "input": {"path": "src.ts"}},
                ],
            },
        },
        {
            "type": "user",
            "uuid": "r",
            "sessionId": sid,
            "parentUuid": "a",
            "message": {
                "role": "user",
                "content": [
                    {
                        "type": "tool_result",
                        "tool_use_id": "tool-1",
                        "content": [
                            {"type": "text", "text": "文件内容"},
                            {"type": "image", "source": "SKIP"},
                        ],
                    }
                ],
            },
        },
        {
            "type": "assistant",
            "uuid": "hidden",
            "sessionId": sid,
            "isSidechain": True,
            "message": {"role": "assistant", "content": "SKIP"},
        },
        {
            "type": "assistant",
            "uuid": "answer",
            "sessionId": sid,
            "message": {"role": "assistant", "content": "<think>SKIP</think>\n已完成"},
        },
    ]
    parsed = parse_history(_lines(messages))
    assert parsed["format"] == "claude" and parsed["external_id"] == sid
    assert parsed["title"] == "既有项目"
    assert not parsed["errors"]
    assert _roles(parsed) == [
        ("user", "请评审"),
        ("assistant", "先读文件"),
        ("tool", 'read {"path":"src.ts"}'),
        ("tool", "文件内容"),
        ("assistant", "已完成"),
    ]
    assert [row["external_id"] for row in parsed["records"]] == ["u", "a", "a:tool", "r", "answer"]
    assert parsed["records"][0]["timestamp"] == parsed["records"][1]["timestamp"]
    assert parsed["records"][3]["raw"]["parentUuid"] == "a"
    assert "SKIP" not in json.dumps(parsed)


@pytest.mark.parametrize(
    "bad",
    [
        "{{",
        "[]",
        "",
        "[]oops",
        "true",
        "42",
        "null",
        '{"messages":"not an array"}',
        '{"role":"unsupported","text":"x"}',
        '{"role":"user"}',
        '{"role":"user","text":"\\ud800"}',
        '{"role":"user","text":"x","metadata":NaN}',
        '{"type":"response_item","payload":null}',
        '{"type":"event_msg","payload":{"type":"item_completed"}}',
    ],
)
def test_bad_entries_have_non_sensitive_errors(bad):
    result = parse_history(bad)
    assert result["errors"] and result["errors"][0]["line"] == 1 and not result["records"]
    assert "not an array" not in str(result["errors"])


def test_error_lines_recovery_timestamp_and_partial_append():
    first = '{"role":"user","text":"question","timestamp":"invalid"}'
    last = '{"role":"assistant","text":"answer"}'
    prefix = "oops\n\n" + first + "\n"
    partial = parse_history(prefix + last[:-1])
    assert [e["line"] for e in partial["errors"]] == [1, 3, 4]
    repaired = parse_history(prefix + last)
    assert [e["line"] for e in repaired["errors"]] == [1, 3]
    assert repaired["records"][0] == partial["records"][0]
    assert repaired["records"][0]["timestamp"] == ""
    assert repaired["records"][0]["raw"]["timestamp"] == "invalid"
    assert repaired["records"][1]["line"] == 4


def test_mixed_sessions_fail_closed():
    a, b = secrets.token_hex(4), secrets.token_hex(4)
    result = parse_history(
        _lines(
            [
                {"type": "session_meta", "payload": {"id": a}},
                {"type": "event_msg", "payload": {"type": "user_message", "message": "unrelated"}},
                {"type": "session_meta", "payload": {"id": b}},
                {"type": "event_msg", "payload": {"type": "user_message", "message": "separate"}},
            ]
        )
    )
    assert not result["records"] and result["errors"][0]["line"] == 3


def test_limits_and_no_unknown_format_fallback(monkeypatch):
    with pytest.raises(ValueError):
        parse_history("{}", "guess")
    monkeypatch.setattr(importers, "MAX_ROWS", 3)
    with pytest.raises(ValueError):
        parse_history("x\n" * 5)
    monkeypatch.setattr(importers, "MAX_IMPORT_BYTES", 2)
    with pytest.raises(ValueError):
        parse_history("中文")


def test_invalid_envelope_does_not_detach_nested_messages():
    data = '{\n"session_id":"s", "messages":[\n{"role":"user","content":"must stay inside"}\n]'
    parsed = parse_history(data)
    assert not parsed["records"] and parsed["errors"]


def test_user_code_samples_preserve_literal_tags_and_timestamps():
    data = {"sessionId": "s", "role": "user", "content": "<think>x</think>\nexample"}
    parsed = parse_history("\n\n" + json.dumps(data))
    assert parsed["format"] == "generic"
    assert parsed["records"][0]["line"] == 3
    assert parsed["records"][0]["text"] == data["content"]
    assert parsed["records"][0]["raw"] == data


def test_explicit_authentication_metadata_filtered_from_retained_source():
    marker = secrets.token_hex(16)
    note = {
        "role": "assistant",
        "text": "summary",
        "authorization": marker,
        "metadata": {"Access_Token": marker, "model": "test-model", "apiKey": marker},
    }
    result = parse_history(json.dumps(note))
    assert marker not in json.dumps(result)
    assert result["records"][0]["raw"]["metadata"] == {"model": "test-model"}


def test_private_reasoning_pseudo_tools_and_paired_results_are_not_indexed():
    marker = secrets.token_hex(16)
    rows = [
        {
            "type": "response_item",
            "payload": {
                "type": "function_call",
                "name": "think",
                "arguments": marker,
                "call_id": "private",
            },
        },
        {
            "type": "response_item",
            "payload": {"type": "function_call_output", "call_id": "private", "output": marker},
        },
        {
            "type": "response_item",
            "payload": {
                "type": "function_call",
                "name": "read_file",
                "arguments": "file",
                "call_id": "public",
            },
        },
        {
            "type": "response_item",
            "payload": {
                "type": "function_call_output",
                "call_id": "public",
                "output": "allowed evidence",
            },
        },
    ]
    result = parse_history(_lines(rows))
    assert marker not in json.dumps(result)
    assert result["skipped"] == 2
    assert _roles(result) == [("tool", "read_file file"), ("tool", "allowed evidence")]
