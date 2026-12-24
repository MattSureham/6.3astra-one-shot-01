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


def test_published_scale_evidence_is_recomputable():
    """Verify even a failed baseline without running the old application version.

    Check the corpus hashes, shipped prompt text, selected IDs, rank metrics,
    latency percentiles and pass/fail decisions, independently from their labels.
    """
    import json
    from pathlib import Path

    from astra.db import encode
    from astra.items import digest
    from astra.retrieval import estimate
    from scripts.benchmark import ARCHIVES, BUDGET, REPLAYS, SIZES, latency

    reports = sorted((Path(__file__).parents[1] / "evidence" / "scale").glob("*.json"))
    assert reports
    for path in reports:
        report = json.loads(path.read_text(encoding="utf-8"))
        seed = int(report["seed"], 16)
        cases = make_cases(seed)
        assert report["gates"] == GATES and report["model_calls"] == 0
        for trial, size in zip(report["trials"], SIZES, strict=True):
            dataset = trial["dataset"]
            data, mix = corpus(seed, cases, size)
            assert dataset["mix"] == mix
            assert dataset["messages"] == size
            for i, archive in enumerate(dataset["archives"]):
                expected = encode(
                    {
                        "id": archive["filename"],
                        "title": f"Review {i + 1}",
                        "messages": data[i::ARCHIVES],
                    }
                )
                assert digest(expected) == archive["sha256"]
            queries, samples = trial["queries"], trial["samples"]
            assert len(dataset["archives"]) == ARCHIVES
            assert len({q["session_id"] for q in queries.values()}) == len(cases)
            assert len(samples) == (REPLAYS + 1) * len(cases)
            for case in cases:
                row = queries[case.label]
                assert row["question"] == case.question
                assert set(row["gold"]) == set(case.sources)
                selected = [s for s in samples if s["case"] == case.label]
                assert [s["pass"] for s in selected] == list(range(REPLAYS + 1))
                for sample in selected:
                    evidence = sample.get("changed_evidence", row)
                    prompt = evidence["prompt"]
                    assert case.question in prompt
                    packet_lines = [s for s in prompt.splitlines() if s.startswith('{"source":')]
                    packet = [json.loads(s) for s in packet_lines]
                    assert len(packet) == sample["count"]
                    assert [i["source"] for i in packet] == [r["id"] for r in evidence["selected"]]
                    assert all(i["session_id"] != row["session_id"] for i in evidence["selected"])
                    assert estimate("\n".join(packet_lines)) == sample["used"] <= BUDGET
                    for kind, gold in row["gold"].items():
                        assert gold["value"] == case.values[kind] and gold["value"] in gold["text"]
                        rank = next(
                            (
                                i
                                for i, item in enumerate(packet, 1)
                                if item["source"] == gold["id"] and gold["value"] in item["content"]
                            ),
                            None,
                        )
                        assert sample["ranks"][kind] == rank
                        if rank is not None:
                            assert evidence["selected"][rank - 1]["session_id"] == gold["session_id"]
                    assert all(
                        e["value"] not in prompt and e["id"] not in prompt for e in row["excluded"]
                    )
            metrics = trial["metrics"]
            assert metrics["total"] == summarize(samples)
            if "macro_precision" in metrics:
                from statistics import mean

                assert metrics["macro_precision"] == mean(
                    sum(i is not None for i in s["ranks"].values()) / max(1, s["count"]) for s in samples
                )
                assert metrics["mean_tokens"] == mean(s["used"] for s in samples)
            assert metrics["warm"] == latency([s["ms"] for s in samples if s["pass"]])
            assert metrics["first_pass"] == latency([s["ms"] for s in samples if not s["pass"]])
            assert trial["failures"] == status(metrics)
        assert report["status"] == ("FAILED" if report["trials"][-1]["failures"] else "PASSED")
