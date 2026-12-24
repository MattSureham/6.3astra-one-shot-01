"""Check the benchmark's corpus generation, scoring and gates without timing assertions."""

import random

from scripts.benchmark import GATES, corpus, make_cases, status, summarize


def test_corpus_repeats_without_giving_answers_away():
    seed = random.SystemRandom().getrandbits(96)
    cases = make_cases(seed)
    rows, mix = corpus(seed, cases, 1200)
    assert (rows, mix) == corpus(seed, make_cases(seed), 1200)
    assert rows != corpus(seed + 1, make_cases(seed + 1), 1200)[0]
    assert len({r["id"] for r in rows}) == len(rows) == 1200
    assert len({r["text"] for r in rows}) < len(rows)
    assert len({case.label for case in cases}) == 32
    assert mix["historical_target"] == 16
    assert all(value not in case.question for case in cases for value in case.values.values())


def test_failed_relevance_or_leak_or_delay_fails():
    rows = [
        {"ranks": {"history": 1}, "issues": []},
        {"ranks": {"task": 7, "history": None, "decision": 2}, "issues": ["private"]},
    ]
    summary = summarize(rows)
    assert summary["top1"] == summary["all_targets"] == 0.5
    assert summary["recall_at_5"] == (1 + 1 / 3) / 2
    assert summary["recall"] == (1 + 2 / 3) / 2
    failures = status(
        {
            "total": summary,
            "by_group": {"history": summary},
            "warm": {"p95_ms": GATES["warm_p95_ms"] + 1},
        }
    )
    assert set(failures) == {
        "history.recall_at_5",
        "integrity",
        "top1",
        "recall",
        "recall_at_5",
        "warm_p95_ms",
    }
