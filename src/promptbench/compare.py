"""Compare two runs case by case."""

from __future__ import annotations

import json
from collections.abc import Sequence
from math import comb
from typing import Any

from promptbench.runner import Run, case_passes


def mcnemar(broken: int, fixed: int) -> float:
    """Exact two-sided McNemar test: how surprising is this split if both prompts were equally good?"""
    total = broken + fixed
    if not total:
        return 1.0
    tail = sum(comb(total, k) for k in range(min(broken, fixed) + 1)) / 2**total
    return min(1.0, 2 * tail)


def _case_key(case: dict[str, Any]) -> str:
    return json.dumps([case["vars"], case["checks"]], sort_keys=True)


def _ratio(a: float | None, b: float | None) -> float | None:
    return b / a - 1 if a and b is not None else None


def compare(a: Run, b: Run) -> dict[str, Any]:
    """Only cases with the same inputs and checks in both runs are compared."""
    before = {case["id"]: case for case in a["cases"]}
    after = {case["id"]: case for case in b["cases"]}
    shared = [i for i in before if i in after and _case_key(before[i]) == _case_key(after[i])]
    pass_a, pass_b = case_passes(a["results"]), case_passes(b["results"])
    errors = {row["case"] for run in (a, b) for row in run["results"] if row["error"]}
    usable = [i for i in shared if i not in errors]
    broken = [i for i in usable if pass_a[i] and not pass_b[i]]
    fixed = [i for i in usable if pass_b[i] and not pass_a[i]]
    x, y = a["summary"], b["summary"]
    return {
        "a": _label(a),
        "b": _label(b),
        "cases": len(usable),
        "not_compared": len(before.keys() | after.keys()) - len(usable),
        "failed_requests": len([i for i in shared if i in errors]),
        "same_model": a["model"] == b["model"],
        "passed_a": sum(pass_a[i] for i in usable),
        "passed_b": sum(pass_b[i] for i in usable),
        "broken": broken,
        "fixed": fixed,
        "p_value": mcnemar(len(broken), len(fixed)),
        "latency_change": _ratio(x["latency_p50"], y["latency_p50"]),
        "cost_change": _ratio(x["cost"], y["cost"]),
        "output_token_change": _ratio(x["output_tokens"], y["output_tokens"]),
    }


def _label(run: Run) -> dict[str, str]:
    prompt = run["prompt"]
    return {"id": run["id"], "prompt": f"{prompt['name']}@{prompt['version']}", "model": run["model"]["name"]}


def regressions(
    result: dict[str, Any], *, max_broken: int = 0, max_latency: float | None = None, max_cost: float | None = None
) -> list[str]:
    """Reasons to reject B. Failed requests count, because an incomplete comparison proves nothing."""
    problems = []
    if not result["cases"]:
        problems.append("no case could be compared")
    if result["failed_requests"]:
        problems.append(f"requests failed for {result['failed_requests']} cases")
    if len(result["broken"]) > max_broken:
        problems.append(f"{len(result['broken'])} cases passed before and fail now")
    for name, key, limit in (("median latency", "latency_change", max_latency), ("cost", "cost_change", max_cost)):
        if limit is None:
            continue
        if result[key] is None:
            problems.append(f"{name} is unknown, so its limit cannot be checked")
        elif result[key] > limit:
            problems.append(f"{name} rose by {result[key]:.0%}, limit {limit:.0%}")
    return problems


def verdict(result: dict[str, Any], names: Sequence[str] = ("A", "B")) -> str:
    """One careful sentence."""
    broken, fixed, p = len(result["broken"]), len(result["fixed"]), result["p_value"]
    if broken == fixed:
        return f"{names[0]} and {names[1]} pass equally many cases."
    better = names[1] if fixed > broken else names[0]
    strength = "The difference is unlikely to be chance" if p < 0.05 else "The difference could be chance"
    return f"{better} passes {abs(fixed - broken)} more of {result['cases']} cases. {strength} (p = {p:.3g})."
