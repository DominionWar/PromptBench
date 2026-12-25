"""Run a prompt over a dataset and record everything needed to repeat it."""

from __future__ import annotations

import math
import random
import secrets
from collections.abc import Callable, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict
from datetime import UTC, datetime
from typing import Any

from promptbench import PromptBenchError, __version__
from promptbench.checks import evaluate
from promptbench.project import Case, Model, Project
from promptbench.prompts import Prompt
from promptbench.providers import HttpProvider, Provider, ProviderError, ReplayProvider

Run = dict[str, Any]
Progress = Callable[[int, int], None]


def open_provider(project: Project, model: Model) -> Provider:
    return ReplayProvider(project.path(model.file)) if model.provider == "replay" else HttpProvider(model)


def cost(model: Model, sent: int | None, received: int | None) -> float | None:
    """Cost in the currency of the configured prices, which are per million tokens. ``None`` when anything is unknown."""
    if sent is None or received is None or model.input_price is None or model.output_price is None:
        return None
    return (sent * model.input_price + received * model.output_price) / 1_000_000


def _ask(provider: Provider, model: Model, prompt: Prompt, case: Case, repeat: int) -> dict[str, Any]:
    system, user = prompt.render(case.vars)
    row: dict[str, Any] = {"case": case.id, "repeat": repeat}
    try:
        answer = provider.ask(case.id, system, user)
    except ProviderError as error:
        return row | {
            "output": "", "error": str(error), "passed": False, "checks": [], "latency_ms": None,
            "input_tokens": None, "output_tokens": None, "cost": None, "finish": "",
        }  # fmt: skip
    checks = evaluate(case.checks, answer.text)
    return row | {
        "output": answer.text, "error": "", "passed": all(c["passed"] for c in checks), "checks": checks,
        "latency_ms": round(answer.latency_ms, 1), "input_tokens": answer.input_tokens, "output_tokens": answer.output_tokens,
        "cost": cost(model, answer.input_tokens, answer.output_tokens), "finish": answer.finish,
    }  # fmt: skip


def execute(
    project: Project,
    prompts: Sequence[Prompt],
    model: Model,
    cases: Sequence[Case],
    *,
    suite: str,
    dataset: dict[str, Any],
    repeat: int = 1,
    workers: int = 4,
    progress: Progress | None = None,
) -> list[Run]:
    """Run each prompt on every case. Several prompts are interleaved in random order, so that a change in server speed
    affects all of them equally."""
    if repeat < 1 or not 1 <= workers <= 64:
        raise PromptBenchError("repeat must be at least 1 and workers between 1 and 64")
    for prompt in prompts:  # Missing variables are found before the first request.
        for case in cases:
            prompt.render(case.vars)
    jobs = [(p, case, r) for r in range(1, repeat + 1) for case in cases for p in range(len(prompts))]
    order = list(range(len(jobs)))
    if len(prompts) > 1:
        random.Random(0).shuffle(order)
    started = datetime.now(UTC)
    results: list[dict[str, Any] | None] = [None] * len(jobs)
    provider = open_provider(project, model)
    try:
        with ThreadPoolExecutor(workers) as pool:
            futures = [(i, pool.submit(_ask, provider, model, prompts[jobs[i][0]], jobs[i][1], jobs[i][2])) for i in order]
            try:
                for done, (index, future) in enumerate(futures, 1):
                    results[index] = future.result()
                    if progress:
                        progress(done, len(jobs))
            except BaseException:
                pool.shutdown(cancel_futures=True)
                raise
    finally:
        provider.close()
    runs = []
    for number, prompt in enumerate(prompts):
        rows = [row for job, row in zip(jobs, results, strict=True) if job[0] == number and row is not None]
        runs.append(
            {
                "format": 1,
                "id": _run_id(started, number),
                "created": started.isoformat(timespec="seconds"),
                "promptbench": __version__,
                "suite": suite,
                "prompt": {**asdict(prompt), "sha256": prompt.sha256},
                "model": _public(model),
                "dataset": dataset,
                "repeat": repeat,
                "workers": workers,
                "cases": [asdict(case) for case in cases],
                "results": rows,
                "summary": summarise(rows, len(cases)),
            }
        )
    return runs


def _run_id(started: datetime, number: int) -> str:
    """Ids sort in the order the runs were started: time to the millisecond, position, then two random digits."""
    return f"{started:%Y%m%d-%H%M%S}-{started.microsecond // 1000:03}{number % 10}{secrets.token_hex(1)}"


def _public(model: Model) -> dict[str, Any]:
    """Settings that explain a result. Addresses and key names stay in the project file."""
    return {k: v for k, v in asdict(model).items() if k not in ("base_url", "key_env", "file") and v is not None}


def case_passes(rows: Sequence[dict[str, Any]]) -> dict[str, bool]:
    """A case passes only if every repeat passed."""
    passed: dict[str, bool] = {}
    for row in rows:
        passed[row["case"]] = passed.get(row["case"], True) and row["passed"]
    return passed


def wilson(passed: int, total: int) -> tuple[float, float]:
    """95% interval for a proportion."""
    if not total:
        return 0.0, 1.0
    z, p = 1.959964, passed / total
    middle = p + z * z / (2 * total)
    spread = z * math.sqrt(p * (1 - p) / total + z * z / (4 * total * total))
    scale = 1 + z * z / total
    return max(0.0, (middle - spread) / scale), min(1.0, (middle + spread) / scale)


def percentile(values: Sequence[float], share: float) -> float | None:
    """Nearest-rank percentile."""
    ordered = sorted(values)
    return ordered[max(0, math.ceil(share * len(ordered)) - 1)] if ordered else None


def _total(rows: Sequence[dict[str, Any]], key: str) -> Any:
    values = [row[key] for row in rows if not row["error"]]
    return None if not values or None in values else sum(values)


def summarise(rows: Sequence[dict[str, Any]], cases: int) -> dict[str, Any]:
    passed = sum(case_passes(rows).values())
    latency = [row["latency_ms"] for row in rows if row["latency_ms"] is not None]
    low, high = wilson(passed, cases)
    return {
        "cases": cases,
        "passed": passed,
        "pass_rate": passed / cases,
        "pass_low": low,
        "pass_high": high,
        "errors": sum(bool(row["error"]) for row in rows),
        "latency_p50": percentile(latency, 0.5),
        "latency_p95": percentile(latency, 0.95),
        "input_tokens": _total(rows, "input_tokens"),
        "output_tokens": _total(rows, "output_tokens"),
        "cost": _total(rows, "cost"),
    }
