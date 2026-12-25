"""The project folder: configuration, prompts, datasets and saved runs."""

from __future__ import annotations

import hashlib
import json
import math
import os
import re
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from promptbench import PromptBenchError
from promptbench.checks import validate
from promptbench.prompts import Library

PROVIDERS = ("openai", "anthropic", "gemini", "ollama", "replay")
_RUN_ID = re.compile(r"[0-9]{8}-[0-9]{6}-[a-z0-9]{6}")


@dataclass(frozen=True)
class Model:
    name: str
    provider: str
    model: str
    base_url: str = ""
    key_env: str = ""
    max_tokens: int = 512
    temperature: float | None = None
    timeout: float = 120.0
    input_price: float | None = None
    output_price: float | None = None
    file: str = ""


@dataclass(frozen=True)
class Case:
    id: str
    vars: dict[str, str]
    checks: list[dict[str, Any]] = field(default_factory=list)


@dataclass(frozen=True)
class Suite:
    name: str
    prompt: str
    dataset: str
    model: str
    checks: list[dict[str, Any]]


def _model(name: str, data: Any) -> Model:
    where = f"models.{name}"
    if not isinstance(data, dict):
        raise PromptBenchError(f"{where} must be a table")
    allowed = {key for key in Model.__dataclass_fields__ if key != "name"}
    for key in data:
        if re.search(r"(api_?key|token|secret|password)$", key, re.IGNORECASE):
            raise PromptBenchError(
                f"{where}.{key}: do not store keys in the project; name an environment variable with key_env"
            )
    if unknown := data.keys() - allowed:
        raise PromptBenchError(f"{where}: unknown setting {', '.join(sorted(unknown))}")
    if data.get("provider") not in PROVIDERS:
        raise PromptBenchError(f"{where}: provider must be one of {', '.join(PROVIDERS)}")
    if not isinstance(data.get("model"), str) or not data["model"]:
        raise PromptBenchError(f"{where}: 'model' is missing")
    for key in ("max_tokens", "temperature", "timeout", "input_price", "output_price"):
        value = data.get(key, 0)
        if isinstance(value, bool) or not isinstance(value, int | float) or not math.isfinite(value) or value < 0:
            raise PromptBenchError(f"{where}.{key} must be a number that is not negative")
    if data["provider"] == "anthropic" and "temperature" in data:
        raise PromptBenchError(f"{where}: the current Anthropic Messages API does not accept temperature; remove it")
    if data["provider"] == "replay" and not data.get("file"):
        raise PromptBenchError(f"{where}: the replay provider needs 'file'")
    return Model(name=name, **data)


class Project:
    def __init__(self, root: Path) -> None:
        self.root = Path(os.path.abspath(root))
        path = self.root / "promptbench.toml"
        try:
            data = tomllib.loads(path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            raise PromptBenchError("no promptbench.toml here; run 'promptbench init' or pass --project") from None
        except (tomllib.TOMLDecodeError, UnicodeDecodeError) as error:
            raise PromptBenchError(f"promptbench.toml: {error}") from None
        if unknown := data.keys() - {"models", "suites"}:
            raise PromptBenchError(f"promptbench.toml: unknown section {', '.join(sorted(unknown))}")
        self.models = {name: _model(name, value) for name, value in data.get("models", {}).items()}
        self.suites = {name: self._suite(name, value) for name, value in data.get("suites", {}).items()}
        self.library = Library(self.root / "prompts")
        self.runs = self.root / "runs"

    def _suite(self, name: str, data: Any) -> Suite:
        where = f"suites.{name}"
        if not isinstance(data, dict) or not {"prompt", "dataset", "model"} <= data.keys():
            raise PromptBenchError(f"{where} needs 'prompt', 'dataset' and 'model'")
        if unknown := data.keys() - {"prompt", "dataset", "model", "checks"}:
            raise PromptBenchError(f"{where}: unknown setting {', '.join(sorted(unknown))}")
        if data["model"] not in self.models:
            raise PromptBenchError(f"{where}: model {data['model']!r} is not defined")
        checks = [validate(check, where) for check in data.get("checks", [])]
        return Suite(name, str(data["prompt"]), str(data["dataset"]), str(data["model"]), checks)

    def path(self, relative: str) -> Path:
        """Resolve a configured file and keep it inside the project."""
        # Compared as text: resolving a short drive letter can exceed the Windows path limit.
        path = Path(os.path.normpath(self.root / relative))
        if not path.is_relative_to(self.root):
            raise PromptBenchError(f"{relative} is outside the project folder")
        return path

    def suite(self, name: str) -> Suite:
        if name not in self.suites:
            raise PromptBenchError(f"suite {name!r} is not defined; available: {', '.join(self.suites) or 'none'}")
        return self.suites[name]

    def model(self, name: str) -> Model:
        if name not in self.models:
            raise PromptBenchError(f"model {name!r} is not defined; available: {', '.join(self.models) or 'none'}")
        return self.models[name]

    def cases(self, suite: Suite) -> tuple[list[Case], str]:
        """Read a JSON Lines dataset and return its cases and hash."""
        path = self.path(suite.dataset)
        try:
            raw = path.read_bytes()
        except OSError:
            raise PromptBenchError(f"cannot read dataset {suite.dataset}") from None
        cases: list[Case] = []
        seen: set[str] = set()
        for number, line in enumerate(raw.decode("utf-8-sig").splitlines(), 1):
            if not line.strip():
                continue
            where = f"{path.name}:{number}"
            try:
                data = json.loads(line)
            except json.JSONDecodeError as error:
                raise PromptBenchError(f"{where}: {error}") from None
            if not isinstance(data, dict) or not isinstance(data.get("vars"), dict) or not str(data.get("id", "")):
                raise PromptBenchError(f"{where}: a case needs 'id' and 'vars'")
            if unknown := data.keys() - {"id", "vars", "checks"}:
                raise PromptBenchError(f"{where}: unknown field {', '.join(sorted(unknown))}")
            case_id = str(data["id"])
            if case_id in seen:
                raise PromptBenchError(f"{where}: case {case_id!r} appears twice")
            seen.add(case_id)
            checks = [validate(check, where) for check in data.get("checks", [])]
            if not checks and not suite.checks:
                raise PromptBenchError(f"{where}: no checks in the case or in the suite, so nothing would be tested")
            cases.append(Case(case_id, {str(k): str(v) for k, v in data["vars"].items()}, [*suite.checks, *checks]))
        if not cases:
            raise PromptBenchError(f"dataset {suite.dataset} is empty")
        return cases, hashlib.sha256(raw).hexdigest()

    def save_run(self, run: dict[str, Any]) -> Path:
        self.runs.mkdir(exist_ok=True)
        path = self.runs / f"{run['id']}.json"
        with path.open("x", encoding="utf-8", newline="\n") as file:
            json.dump(run, file, ensure_ascii=False, indent=1)
            file.write("\n")
        return path

    def run_ids(self) -> list[str]:
        """Newest first."""
        return sorted((p.stem for p in self.runs.glob("*.json") if _RUN_ID.fullmatch(p.stem)), reverse=True)

    def load_run(self, run_id: str) -> dict[str, Any]:
        """Load a run by id, by a unique beginning of it, or ``latest``."""
        ids = self.run_ids()
        found = ids[:1] if run_id == "latest" else [i for i in ids if i.startswith(run_id)] if run_id else []
        if len(found) != 1:
            raise PromptBenchError(f"run {run_id!r} {'is ambiguous' if found else 'was not found'}")
        data: dict[str, Any] = json.loads((self.runs / f"{found[0]}.json").read_text(encoding="utf-8"))
        if data.get("format") != 1:
            raise PromptBenchError(f"run {found[0]} was written by an unsupported version")
        return data
