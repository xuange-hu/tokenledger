"""tokenledger tests: rules, evidence, dual-format consistency, exit gate."""
from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from tokenledger import audit, passes, render_json, render_text  # noqa: E402


def write_trace(tmp_path: Path, rows: list[dict]) -> str:
    path = tmp_path / "trace.jsonl"
    path.write_text("\n".join(json.dumps(r) for r in rows) + "\n", encoding="utf-8")
    return str(path)


def row(**kwargs):
    base = dict(agent="a1", task="t1", model="local-mimo", **{"in": 100, "out": 50},
                ts="2026-01-01T00:00:00", tool="search")
    base.update(kwargs)
    return base


def test_clean_trace_has_note(tmp_path):
    report = audit(write_trace(tmp_path, [row()]))
    assert report.findings == []
    assert any("not proof of safety" in n for n in report.notes)
    assert report.total_cost == 0.0


def test_budget_overrun(tmp_path):
    cfg = tmp_path / "cfg.json"
    cfg.write_text(json.dumps({"budgets": {"t1": 0.0}}), encoding="utf-8")
    report = audit(write_trace(tmp_path, [row(model="gpt-4o")]), str(cfg))
    assert "TL001" in {f.rule for f in report.findings}
    assert report.by_task["t1"] > 0


def test_runaway_loop(tmp_path):
    cfg = tmp_path / "cfg.json"
    cfg.write_text(json.dumps({"runaway_threshold": 3}), encoding="utf-8")
    rows = [row(ts=f"2026-01-01T00:0{i}:00") for i in range(3)]
    report = audit(write_trace(tmp_path, rows), str(cfg))
    assert "TL002" in {f.rule for f in report.findings}


def test_unattributed_call(tmp_path):
    report = audit(write_trace(tmp_path, [row(task=None)]))
    assert "TL003" in {f.rule for f in report.findings}


def test_unknown_model_reported_once(tmp_path):
    report = audit(write_trace(tmp_path, [row(model="mystery"), row(model="mystery")]))
    assert [f.rule for f in report.findings].count("TL004") == 1


def test_oversized_call(tmp_path):
    report = audit(write_trace(tmp_path, [row(**{"in": 200000})]))
    assert "TL005" in {f.rule for f in report.findings}


def test_malformed_line_is_error_not_crash(tmp_path):
    path = tmp_path / "trace.jsonl"
    path.write_text('{"bad":\n' + json.dumps(row()) + "\n", encoding="utf-8")
    report = audit(str(path))
    assert report.errors and report.calls == 1


def test_text_and_json_same_finding_ids(tmp_path):
    report = audit(write_trace(tmp_path, [row(task=None), row(model="mystery")]))
    payload = json.loads(render_json(report))
    text = render_text(report)
    assert [f["rule"] for f in payload["findings"]] == [f.rule for f in report.sorted()]
    for f in report.findings:
        assert f.rule in text


def test_fail_on_gate(tmp_path):
    report = audit(write_trace(tmp_path, [row(model="mystery")]))
    assert passes(report, "none")
    assert not passes(report, "medium")

def test_missing_input_exits_two(tmp_path):
    import importlib
    cli = importlib.import_module("tokenledger.__main__")
    assert cli.main(['--trace', str(tmp_path / "missing-input")]) == 2


def test_mixed_naive_and_aware_timestamps_do_not_crash(tmp_path):
    rows = [row(ts="2026-01-01T00:00:00"), row(ts="2026-01-01T00:00:01Z"), row(ts="2026-01-01T00:00:02+08:00")]
    report = audit(write_trace(tmp_path, rows))
    assert report.calls == 3
    assert report.errors == []


def test_invalid_or_missing_config_is_an_error(tmp_path):
    trace = write_trace(tmp_path, [row()])
    bad = tmp_path / "bad.json"
    bad.write_text("{not json", encoding="utf-8")
    report = audit(trace, str(bad))
    assert report.errors and "invalid config" in report.errors[0]
    missing = audit(trace, str(tmp_path / "nope.json"))
    assert missing.errors and "nope.json" in missing.errors[0]


def test_malformed_config_values_fall_back_to_defaults(tmp_path):
    cfg = tmp_path / "cfg.json"
    cfg.write_text(json.dumps({
        "runaway_threshold": "many",
        "window_seconds": None,
        "token_ceiling": True,
        "prices": ["not", "a", "dict"],
        "budgets": 5,
    }), encoding="utf-8")
    report = audit(write_trace(tmp_path, [row(model="gpt-4o")]), str(cfg))
    assert report.errors == []
    assert report.calls == 1
    assert report.total_cost > 0


def test_non_finite_and_negative_tokens_are_ignored(tmp_path):
    path = tmp_path / "trace.jsonl"
    path.write_text(json.dumps(row(**{"in": float("nan"), "out": -500, "model": "gpt-4o"})) + "\n", encoding="utf-8")
    report = audit(str(path))
    assert report.total_cost == 0.0
    payload = json.loads(render_json(report))
    assert payload["total_cost_usd"] == 0.0
    assert "NaN" not in render_json(report)
