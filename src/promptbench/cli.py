"""Command line interface."""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from promptbench import PromptBenchError, __version__
from promptbench.checks import validate
from promptbench.compare import compare, regressions, verdict
from promptbench.project import Case, Project
from promptbench.prompts import Prompt, diff
from promptbench.report import comparison_rows, percent, summary_rows, table, to_csv, to_html
from promptbench.runner import Run, execute
from promptbench.server import make_server

_CONFIG = """\
# Keys are never stored here. Name an environment variable with key_env instead.

[models.recorded]            # Answers from a file: free, offline and repeatable.
provider = "replay"
model = "recorded"
file = "datasets/recorded.jsonl"

# [models.local]
# provider = "ollama"        # openai, anthropic, gemini, ollama or replay
# model = "MODEL_NAME"
# temperature = 0

[suites.sentiment]
prompt = "sentiment"
dataset = "datasets/sentiment.jsonl"
model = "recorded"
checks = [{ type = "json", schema = { type = "object", required = ["label"] } }]
"""
_DRAFT = '''\
system = "You label customer messages."
user = """
Reply with JSON only: {"label": "positive"} or {"label": "negative"}.

Message: {{ message }}
"""
'''
_CASES = [("late", "The parcel came two weeks late.", "negative"), ("thanks", "Great service, thank you!", "positive")]


def _progress(done: int, total: int) -> None:
    if sys.stderr.isatty():
        print(f"\r{done} of {total}", end="\n" if done == total else "", file=sys.stderr, flush=True)


def _write(text: str, out: Path | None) -> None:
    if out is None:
        sys.stdout.write(text if text.endswith("\n") else text + "\n")
    else:
        out.write_text(text, encoding="utf-8", newline="\n")
        print(f"Wrote {out}")


def cmd_init(args: argparse.Namespace) -> int:
    root: Path = args.project
    if (root / "promptbench.toml").exists():
        raise PromptBenchError("this folder already has a promptbench.toml")
    cases = [
        json.dumps({"id": i, "vars": {"message": text}, "checks": [{"type": "json_field", "path": "label", "value": label}]})
        for i, text, label in _CASES
    ]
    recorded = [json.dumps({"id": i, "output": json.dumps({"label": label})}) for i, _, label in _CASES]
    for name, text in {
        "promptbench.toml": _CONFIG,
        "prompts/sentiment/draft.toml": _DRAFT,
        "datasets/sentiment.jsonl": "\n".join(cases) + "\n",
        "datasets/recorded.jsonl": "\n".join(recorded) + "\n",
    }.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("x", encoding="utf-8", newline="\n") as file:
            file.write(text)
    Project(root).library.save("sentiment")
    print("Created an example project. Try: promptbench run sentiment")
    return 0


def cmd_prompts(args: argparse.Namespace) -> int:
    library = Project(args.project).library
    if args.action == "save":
        prompt = library.save(args.name)
        print(f"Saved {prompt.name}@{prompt.version} ({prompt.sha256[:10]})")
    elif args.action == "diff":
        print(diff(library.load(args.a), library.load(args.b)) or "The two versions are identical.")
    else:
        for name in library.names():
            print(f"{name:<24} {', '.join(library.versions(name)) or 'draft only'}")
    return 0


def _execute(args: argparse.Namespace, project: Project, prompts: list[Prompt]) -> list[Run]:
    suite = project.suite(args.suite)
    cases, digest = project.cases(suite)
    runs = execute(
        project, prompts, project.model(args.model or suite.model), cases[: args.limit], suite=suite.name,
        dataset={"path": suite.dataset, "sha256": digest}, repeat=args.repeat, workers=args.workers, progress=_progress,
    )  # fmt: skip
    for run in runs:
        project.save_run(run)
    return runs


def cmd_run(args: argparse.Namespace) -> int:
    project = Project(args.project)
    prompt = project.library.load(args.prompt or project.suite(args.suite).prompt)
    run = _execute(args, project, [prompt])[0]
    print(table(summary_rows(run)))
    return _threshold(run, args.min_pass)


def _threshold(run: Run, minimum: float | None) -> int:
    if run["summary"]["errors"]:
        first = next(row["error"] for row in run["results"] if row["error"])
        print(f"\nRequests failed. First reason: {first}")
        return 1
    if minimum is not None and run["summary"]["pass_rate"] < minimum:
        print(f"\nBelow the required pass rate of {percent(minimum)}")
        return 1
    return 0


def _compare(args: argparse.Namespace, a: Run, b: Run) -> int:
    result = compare(a, b)
    problems = regressions(result, max_broken=args.max_broken, max_latency=args.max_latency, max_cost=args.max_cost)
    if args.json:
        _write(json.dumps({**result, "regressions": problems}, indent=2, ensure_ascii=False), None)
    else:
        print(table(comparison_rows(result)))
        print(f"\n{verdict(result)}")
        if not result["same_model"]:
            print("Note: the two runs used different models or settings.")
        for problem in problems:
            print(f"Regression: {problem}")
    return 1 if problems else 0


def cmd_ab(args: argparse.Namespace) -> int:
    project = Project(args.project)
    a, b = _execute(args, project, [project.library.load(args.a), project.library.load(args.b)])
    print(f"Runs {a['id']} and {b['id']}\n")
    return _compare(args, a, b)


def cmd_compare(args: argparse.Namespace) -> int:
    project = Project(args.project)
    return _compare(args, project.load_run(args.a), project.load_run(args.b))


def cmd_rerun(args: argparse.Namespace) -> int:
    """Repeat a run from its own record: same prompt text, cases and checks, even if the files have changed."""
    project = Project(args.project)
    old = project.load_run(args.run)
    # The model comes from the project file, so that a run file received from others cannot redirect a key.
    model = project.model(old["model"]["name"])
    prompt = Prompt(*(old["prompt"][key] for key in ("name", "version", "system", "user")))
    cases = [Case(c["id"], c["vars"], [validate(x, f"run {old['id']}") for x in c["checks"]]) for c in old["cases"]]
    new = execute(
        project, [prompt], model, cases, suite=old["suite"], dataset=old["dataset"], repeat=old["repeat"],
        workers=old["workers"], progress=_progress,
    )[0]  # fmt: skip
    project.save_run(new)
    print(f"Run {new['id']} repeats {old['id']}\n")
    return _compare(args, old, new)


def cmd_runs(args: argparse.Namespace) -> int:
    project = Project(args.project)
    for run_id in project.run_ids()[: args.limit]:
        run = project.load_run(run_id)
        prompt, s = f"{run['prompt']['name']}@{run['prompt']['version']}", run["summary"]
        print(f"{run_id}  {run['suite']:<16} {prompt:<22} {run['model']['name']:<14} {s['passed']:>4}/{s['cases']:<4}")
    return 0


def cmd_show(args: argparse.Namespace) -> int:
    run = Project(args.project).load_run(args.run)
    print(table(summary_rows(run)))
    failed = [row for row in run["results"] if not row["passed"]]
    for row in failed[: args.limit]:
        reasons = [row["error"]] if row["error"] else [f"{c['type']}: {c['detail']}" for c in row["checks"] if not c["passed"]]
        print(f"\n{row['case']} (repeat {row['repeat']})\n  {'; '.join(reasons)}\n  {row['output'][:200]!r}")
    return 0


def cmd_report(args: argparse.Namespace) -> int:
    project = Project(args.project)
    runs = [project.load_run(i) for i in args.runs]
    kind = args.format or (args.out.suffix.lstrip(".") if args.out else "")
    if kind == "html":
        text = to_html(runs)
    elif kind == "json":
        text = json.dumps(runs, ensure_ascii=False, indent=1)
    elif kind == "csv":
        if len(runs) != 1:
            raise PromptBenchError("CSV holds one run")
        text = to_csv(runs[0])
    else:
        raise PromptBenchError("choose --format html, json or csv")
    _write(text, args.out)
    return 0


def cmd_dashboard(args: argparse.Namespace) -> int:
    server = make_server(Project(args.project), args.port)
    print(f"Dashboard: http://127.0.0.1:{server.server_port}  (Ctrl+C stops it)", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


def _share(text: str) -> float:
    value = float(text)
    if not 0 <= value <= 1:
        raise argparse.ArgumentTypeError("expected a number from 0 to 1")
    return value


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="promptbench", description="Version, test and compare prompts.")
    parser.add_argument("--version", action="version", version=f"PromptBench {__version__}")
    parser.add_argument("--project", type=Path, default=Path("."), help="project folder (default: this folder)")
    commands = parser.add_subparsers(dest="command", required=True)

    def add(name: str, function: Any, text: str) -> argparse.ArgumentParser:
        command = commands.add_parser(name, help=text, description=text)
        command.set_defaults(function=function)
        return command

    def running(command: argparse.ArgumentParser) -> None:
        command.add_argument("suite")
        command.add_argument("--model", help="use another model from promptbench.toml")
        command.add_argument("--repeat", type=int, default=1, help="ask every case this many times")
        command.add_argument("--workers", type=int, default=4, help="requests at the same time")
        command.add_argument("--limit", type=int, help="use only the first cases")

    def limits(command: argparse.ArgumentParser) -> None:
        command.add_argument("--max-broken", type=int, default=0, help="cases that may stop passing (default 0)")
        command.add_argument("--max-latency", type=float, metavar="SHARE", help="allowed rise of the median, such as 0.2")
        command.add_argument("--max-cost", type=float, metavar="SHARE", help="allowed rise of the cost, such as 0.1")
        command.add_argument("--json", action="store_true")

    add("init", cmd_init, "create an example project that works offline")
    prompts = add("prompts", cmd_prompts, "list, save and compare prompt versions").add_subparsers(dest="action", required=True)
    prompts.add_parser("list")
    prompts.add_parser("save", help="turn the draft into a new version").add_argument("name")
    command = prompts.add_parser("diff")
    command.add_argument("a", metavar="NAME@vA")
    command.add_argument("b", metavar="NAME@vB")
    command = add("run", cmd_run, "run a suite")
    running(command)
    command.add_argument("--prompt", metavar="NAME@vN", help="use another prompt version, or NAME@draft")
    command.add_argument("--min-pass", type=_share, metavar="SHARE", help="exit with 1 below this pass rate, such as 0.9")
    command = add("ab", cmd_ab, "run two prompt versions side by side and compare them")
    running(command)
    command.add_argument("--a", required=True, metavar="NAME@vA")
    command.add_argument("--b", required=True, metavar="NAME@vB")
    limits(command)
    command = add("compare", cmd_compare, "compare two saved runs")
    command.add_argument("a")
    command.add_argument("b")
    limits(command)
    command = add("rerun", cmd_rerun, "repeat a saved run and compare the results")
    command.add_argument("run")
    limits(command)
    add("runs", cmd_runs, "list saved runs").add_argument("--limit", type=int, default=20)
    command = add("show", cmd_show, "show one run and its failures")
    command.add_argument("run", nargs="?", default="latest")
    command.add_argument("--limit", type=int, default=10)
    command = add("report", cmd_report, "export runs as HTML, JSON or CSV")
    command.add_argument("runs", nargs="+")
    command.add_argument("--format", choices=("html", "json", "csv"))
    command.add_argument("--out", type=Path)
    command = add("dashboard", cmd_dashboard, "open the interactive dashboard on this computer")
    command.add_argument("--port", type=int, default=8790)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    args = build_parser().parse_args(argv)
    try:
        return int(args.function(args))
    except (PromptBenchError, OSError) as error:
        print(f"error: {error}", file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        print("stopped; nothing was saved", file=sys.stderr)
        return 130
