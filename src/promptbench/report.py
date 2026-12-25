"""Text, CSV and HTML output."""

from __future__ import annotations

import csv
import io
import json
from importlib.resources import files
from itertools import pairwise
from typing import Any

from promptbench.compare import compare
from promptbench.runner import Run


def percent(value: float | None) -> str:
    return "unknown" if value is None else f"{value:.1%}"


def change(value: float | None) -> str:
    return "unknown" if value is None else f"{value:+.1%}"


def _number(value: float | None, unit: str = "") -> str:
    return "unknown" if value is None else f"{value:,.0f}{unit}"


def money(value: float | None) -> str:
    return "unknown" if value is None else f"{value:,.6f}".rstrip("0").rstrip(".") or "0"


def summary_rows(run: Run) -> list[tuple[str, str]]:
    s = run["summary"]
    return [
        ("Run", run["id"]),
        ("Prompt", f"{run['prompt']['name']}@{run['prompt']['version']} ({run['prompt']['sha256'][:10]})"),
        ("Model", f"{run['model']['name']} ({run['model']['provider']}, {run['model']['model']})"),
        ("Passed", f"{s['passed']} of {s['cases']} ({percent(s['pass_rate'])})"),
        ("95% interval", f"{percent(s['pass_low'])} to {percent(s['pass_high'])}"),
        ("Failed requests", str(s["errors"])),
        ("Latency", f"median {_number(s['latency_p50'], ' ms')}, 95th percentile {_number(s['latency_p95'], ' ms')}"),
        ("Tokens", f"{_number(s['input_tokens'])} in, {_number(s['output_tokens'])} out"),
        ("Cost", money(s["cost"])),
    ]  # fmt: skip


def table(rows: list[tuple[str, str]]) -> str:
    width = max(len(name) for name, _ in rows)
    return "\n".join(f"{name:<{width}}  {value}" for name, value in rows)


def comparison_rows(result: dict[str, Any]) -> list[tuple[str, str]]:
    def listed(ids: list[str]) -> str:
        return f"{len(ids)}" + (f"  ({', '.join(ids[:8])}{', …' if len(ids) > 8 else ''})" if ids else "")

    return [
        ("A", f"{result['a']['prompt']} on {result['a']['model']}, {result['passed_a']} of {result['cases']} passed"),
        ("B", f"{result['b']['prompt']} on {result['b']['model']}, {result['passed_b']} of {result['cases']} passed"),
        ("Broken in B", listed(result["broken"])),
        ("Fixed in B", listed(result["fixed"])),
        ("Not compared", str(result["not_compared"])),
        ("Median latency", change(result["latency_change"])),
        ("Output tokens", change(result["output_token_change"])),
        ("Cost", change(result["cost_change"])),
    ]


def to_csv(run: Run) -> str:
    """One row per answer. Cells that a spreadsheet would run as a formula are prefixed with an apostrophe."""

    def safe(value: Any) -> Any:
        return f"'{value}" if isinstance(value, str) and value[:1] in ("=", "+", "-", "@", "\t", "\r") else value

    columns = ["case", "repeat", "passed", "error", "latency_ms", "input_tokens", "output_tokens", "cost", "finish", "output"]
    out = io.StringIO()
    writer = csv.writer(out, lineterminator="\n")
    writer.writerow([*columns, "failed_checks"])
    for row in run["results"]:
        failed = "; ".join(f"{c['type']}: {c['detail']}" for c in row["checks"] if not c["passed"])
        writer.writerow([safe(row[c]) for c in columns] + [safe(failed)])
    return out.getvalue()


def _asset(name: str) -> str:
    return files("promptbench").joinpath("web", name).read_text(encoding="utf-8")


def to_html(runs: list[Run]) -> str:
    """The dashboard with its data in one file that works offline."""
    data: dict[str, Any] = {"runs": runs, "comparisons": [compare(a, b) for a, b in pairwise(runs)]}
    text = (
        json.dumps(data, ensure_ascii=False).replace("<", "\\u003c").replace("\u2028", "\\u2028").replace("\u2029", "\\u2029")
    )
    script = _asset("app.js").replace("</script", "<\\/script")
    return (
        '<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width">'
        "<title>PromptBench report</title>"
        f'<style>{_asset("app.css")}</style></head><body><div id="app"></div>'
        f'<script type="application/json" id="data">{text}</script><script type="module">{script}</script></body></html>\n'
    )
