"""tokenledger - LLM agent token/cost governance ledger.

Zero dependency. Reads JSONL agent traces, attributes spend per task and agent,
detects runaway tool loops and budget overruns. Every finding carries the trace
line number and the raw line as evidence.
"""
from __future__ import annotations

import json
import math
import os
from collections import deque
from dataclasses import dataclass, field
from datetime import datetime, timezone

SEVERITIES = ("critical", "high", "medium", "low", "info")
SEV_ORDER = {s: i for i, s in enumerate(SEVERITIES)}

DEFAULT_PRICES: dict[str, tuple[float, float]] = {
    "gpt-4o": (2.5, 10.0),
    "gpt-4o-mini": (0.15, 0.6),
    "claude-sonnet": (3.0, 15.0),
    "deepseek-v3": (0.27, 1.10),
    "local-mimo": (0.0, 0.0),
}


@dataclass(frozen=True)
class Rule:
    id: str
    title: str
    severity: str
    why: str


RULES: tuple[Rule, ...] = (
    Rule("TL001", "budget overrun", "critical", "task spend exceeded its configured budget"),
    Rule("TL002", "runaway tool loop", "high", "same agent+tool repeated inside a short window"),
    Rule("TL003", "unattributed call", "medium", "trace entry has no task attribution"),
    Rule("TL004", "unknown model price", "medium", "no price entry; cost cannot be computed"),
    Rule("TL005", "oversized single call", "high", "single call exceeds the token ceiling"),
)
RULE_BY_ID = {r.id: r for r in RULES}


@dataclass(frozen=True)
class Finding:
    source: str
    line: int
    rule: str
    title: str
    severity: str
    why: str
    evidence: str

    def as_dict(self) -> dict:
        return {
            "source": self.source, "line": self.line, "rule": self.rule,
            "title": self.title, "severity": self.severity, "why": self.why,
            "evidence": self.evidence,
        }


@dataclass
class Report:
    findings: list[Finding] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    calls: int = 0
    total_cost: float = 0.0
    by_task: dict[str, float] = field(default_factory=dict)
    by_agent: dict[str, float] = field(default_factory=dict)

    def sorted(self) -> list[Finding]:
        return sorted(self.findings, key=lambda f: (SEV_ORDER[f.severity], f.source, f.line))

    def counts(self) -> dict[str, int]:
        out: dict[str, int] = {}
        for f in self.findings:
            out[f.severity] = out.get(f.severity, 0) + 1
        return out

    def as_dict(self) -> dict:
        return {
            "findings": [f.as_dict() for f in self.sorted()],
            "finding_count": len(self.findings),
            "counts": self.counts(),
            "calls": self.calls,
            "total_cost_usd": round(self.total_cost, 6),
            "by_task": {k: round(v, 6) for k, v in sorted(self.by_task.items())},
            "by_agent": {k: round(v, 6) for k, v in sorted(self.by_agent.items())},
            "notes": self.notes,
            "errors": self.errors,
        }


def _as_float(value: object) -> float:
    try:
        number = float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return 0.0
    return number if math.isfinite(number) else 0.0


def _as_int(value: object, default: int, minimum: int) -> int:
    if isinstance(value, bool):
        return default
    try:
        number = int(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return default
    return number if number >= minimum else default


def _parse_ts(value: object) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def load_config(path: str | None) -> dict:
    """Load optional JSON config. No path means no config; a bad path raises."""
    if not path:
        return {}
    with open(path, encoding="utf-8") as fh:
        data = json.load(fh)
    if not isinstance(data, dict):
        raise ValueError("config must be a JSON object")
    return data


def audit(trace_path: str, config_path: str | None = None) -> Report:
    """Audit one JSONL trace file. Absence of findings is not proof of safety."""
    report = Report()
    try:
        cfg = load_config(config_path)
    except OSError as exc:
        report.errors.append(f"{config_path}: {exc}")
        return report
    except ValueError as exc:
        report.errors.append(f"{config_path}: invalid config: {exc}")
        return report
    prices = dict(DEFAULT_PRICES)
    raw_prices = cfg.get("prices") if isinstance(cfg.get("prices"), dict) else {}
    for name, pair in raw_prices.items():
        if isinstance(pair, (list, tuple)) and len(pair) == 2:
            prices[str(name)] = (_as_float(pair[0]), _as_float(pair[1]))
    raw_budgets = cfg.get("budgets") if isinstance(cfg.get("budgets"), dict) else {}
    budgets = {str(k): _as_float(v) for k, v in raw_budgets.items()}
    threshold = _as_int(cfg.get("runaway_threshold", 10), 10, 1)
    window = _as_int(cfg.get("window_seconds", 300), 300, 0)
    ceiling = _as_int(cfg.get("token_ceiling", 100000), 100000, 0)

    recent: dict[tuple[str, str], deque] = {}
    no_ts_counts: dict[tuple[str, str], int] = {}
    try:
        fh = open(trace_path, encoding="utf-8")
    except OSError as exc:
        report.errors.append(f"{trace_path}: {exc}")
        return report

    rel = os.path.basename(trace_path)
    seen_unknown = False
    with fh:
        for lineno, raw in enumerate(fh, 1):
            text = raw.strip()
            if not text:
                continue
            try:
                entry = json.loads(text)
            except ValueError as exc:
                report.errors.append(f"{rel}:{lineno}: invalid JSON: {exc}")
                continue
            if not isinstance(entry, dict):
                report.errors.append(f"{rel}:{lineno}: expected JSON object")
                continue
            report.calls += 1
            agent = str(entry.get("agent") or "unknown")
            tool = str(entry.get("tool") or "none")
            task = entry.get("task")
            model = str(entry.get("model") or "unknown")

            def add(rule_id: str, evidence: str = text[:200]) -> None:
                rule = RULE_BY_ID[rule_id]
                report.findings.append(Finding(rel, lineno, rule.id, rule.title,
                                               rule.severity, rule.why, evidence))

            if not task:
                add("TL003")
            if model not in prices:
                if not seen_unknown:
                    add("TL004")
                    seen_unknown = True
            tin = max(0.0, _as_float(entry.get("in")))
            tout = max(0.0, _as_float(entry.get("out")))
            if tin + tout > ceiling:
                add("TL005")
            pin, pout = prices.get(model, (0.0, 0.0))
            cost = (tin * pin + tout * pout) / 1_000_000.0
            report.total_cost += cost
            report.by_agent[agent] = report.by_agent.get(agent, 0.0) + cost
            if task:
                key = str(task)
                report.by_task[key] = report.by_task.get(key, 0.0) + cost
                if key in budgets and report.by_task[key] > budgets[key]:
                    add("TL001", f"task={key} spend={report.by_task[key]:.6f} budget={budgets[key]:.6f}")

            ts = _parse_ts(entry.get("ts"))
            qkey = (agent, tool)
            if ts is not None:
                dq = recent.setdefault(qkey, deque())
                dq.append(ts)
                while dq and (ts - dq[0]).total_seconds() > window:
                    dq.popleft()
                if len(dq) >= threshold:
                    add("TL002", f"agent={agent} tool={tool} calls={len(dq)} window={window}s")
            else:
                no_ts_counts[qkey] = no_ts_counts.get(qkey, 0) + 1
                if no_ts_counts[qkey] >= threshold:
                    add("TL002", f"agent={agent} tool={tool} calls={no_ts_counts[qkey]} (no timestamp)")

    if not report.findings:
        report.notes.append("no budget breach or runaway loop detected; absence of findings is not proof of safety")
    report.notes.append("prices are indicative defaults; override with config.prices for your billing reality")
    if report.errors:
        report.notes.append(f"{len(report.errors)} malformed line(s) skipped; see errors")
    return report


def render_text(report: Report) -> str:
    lines = [
        "tokenledger report",
        f"  calls       : {report.calls}",
        f"  total cost  : ${report.total_cost:.6f}",
    ]
    for task, cost in sorted(report.by_task.items()):
        lines.append(f"  task {task}: ${cost:.6f}")
    for f in report.sorted():
        lines.append(f"  [{f.severity:<8}] {f.rule} {f.source}:{f.line} {f.title}")
        lines.append(f"             evidence: {f.evidence}")
    for n in report.notes:
        lines.append(f"  note: {n}")
    for e in report.errors:
        lines.append(f"  error: {e}")
    return "\n".join(lines)


def render_json(report: Report) -> str:
    return json.dumps(report.as_dict(), indent=2, ensure_ascii=False)


def passes(report: Report, fail_on: str | None) -> bool:
    if not fail_on or fail_on == "none":
        return True
    order = {s: i for i, s in enumerate(SEVERITIES)}
    limit = order.get(fail_on, len(SEVERITIES))
    return all(order[f.severity] > limit for f in report.findings)
