"""Prompt files with immutable, hash-locked versions.

``prompts/NAME/draft.toml`` is the working copy. Saving copies it to ``v1.toml``, ``v2.toml`` and so on, and records the
hash in ``versions.json``, so a result always refers to one exact text.
"""

from __future__ import annotations

import difflib
import hashlib
import json
import re
import tomllib
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

from promptbench import PromptBenchError

_NAME = re.compile(r"[a-z0-9][a-z0-9_-]{0,63}")
_PLACEHOLDER = re.compile(r"\{\{\s*([A-Za-z_][A-Za-z0-9_]*)\s*\}\}")


@dataclass(frozen=True)
class Prompt:
    name: str
    version: str
    system: str
    user: str

    @property
    def sha256(self) -> str:
        text = json.dumps([self.system, self.user], ensure_ascii=False)
        return hashlib.sha256(text.encode()).hexdigest()

    @property
    def variables(self) -> set[str]:
        return set(_PLACEHOLDER.findall(self.system + self.user))

    def render(self, values: Mapping[str, str]) -> tuple[str, str]:
        """Fill the placeholders once. Values are never treated as templates."""
        if missing := self.variables - values.keys():
            raise PromptBenchError(f"{self.name}@{self.version} needs a value for {', '.join(sorted(missing))}")

        def fill(text: str) -> str:
            return _PLACEHOLDER.sub(lambda match: values[match[1]], text)

        return fill(self.system), fill(self.user)


def parse(path: Path, name: str, version: str) -> Prompt:
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise PromptBenchError(f"prompt not found: {name}@{version}") from None
    except (tomllib.TOMLDecodeError, UnicodeDecodeError) as error:
        raise PromptBenchError(f"{path.name} of prompt {name}: {error}") from None
    if unknown := data.keys() - {"system", "user"}:
        raise PromptBenchError(f"{path.name} of prompt {name}: unknown key {', '.join(sorted(unknown))}")
    system, user = data.get("system", ""), data.get("user", "")
    if not isinstance(system, str) or not isinstance(user, str) or not user.strip():
        raise PromptBenchError(f"{path.name} of prompt {name}: 'user' must be a non-empty string and 'system' a string")
    return Prompt(name, version, system, user)


class Library:
    def __init__(self, folder: Path) -> None:
        self.folder = folder

    def _home(self, name: str) -> Path:
        if not _NAME.fullmatch(name):
            raise PromptBenchError(f"invalid prompt name {name!r}: use lowercase letters, digits, - and _")
        return self.folder / name

    def _lock(self, name: str) -> dict[str, str]:
        path = self._home(name) / "versions.json"
        if not path.exists():
            return {}
        data = json.loads(path.read_text(encoding="utf-8"))
        return {str(key): str(value) for key, value in data.items()}

    def names(self) -> list[str]:
        if not self.folder.is_dir():
            return []
        return sorted(p.name for p in self.folder.iterdir() if p.is_dir() and _NAME.fullmatch(p.name))

    def versions(self, name: str) -> list[str]:
        return sorted(self._lock(name), key=lambda version: int(version[1:]))

    def load(self, reference: str) -> Prompt:
        """Load ``name``, ``name@v2`` or ``name@draft``. Without a version, the newest saved one."""
        name, _, version = reference.partition("@")
        home = self._home(name)
        if not home.is_dir():
            raise PromptBenchError(f"prompt not found: {name}")
        if not version:
            saved = self.versions(name)
            if not saved:
                raise PromptBenchError(
                    f"{name} has no saved version; run 'promptbench prompts save {name}' or use {name}@draft"
                )
            version = saved[-1]
        if version == "draft":
            return parse(home / "draft.toml", name, version)
        expected = self._lock(name).get(version)
        if expected is None:
            raise PromptBenchError(f"prompt not found: {name}@{version}")
        prompt = parse(home / f"{version}.toml", name, version)
        if prompt.sha256 != expected:
            raise PromptBenchError(
                f"{name}@{version} was edited after it was saved; restore it and save the change as a new version"
            )
        return prompt

    def save(self, name: str) -> Prompt:
        home = self._home(name)
        draft = parse(home / "draft.toml", name, "draft")
        lock = self._lock(name)
        for version, digest in lock.items():
            if digest == draft.sha256:
                raise PromptBenchError(f"the draft of {name} is identical to {version}")
        version = f"v{max((int(v[1:]) for v in lock), default=0) + 1}"
        target = home / f"{version}.toml"
        with target.open("xb") as file:  # Never replaces a file.
            file.write((home / "draft.toml").read_bytes())
        lock[version] = draft.sha256
        (home / "versions.json").write_text(json.dumps(lock, indent=2) + "\n", encoding="utf-8", newline="\n")
        return Prompt(name, version, draft.system, draft.user)


def diff(a: Prompt, b: Prompt) -> str:
    def lines(prompt: Prompt) -> list[str]:
        return [*(f"system: {x}" for x in prompt.system.splitlines()), *(f"user: {x}" for x in prompt.user.splitlines())]

    left, right = f"{a.name}@{a.version}", f"{b.name}@{b.version}"
    return "\n".join(difflib.unified_diff(lines(a), lines(b), left, right, lineterm=""))
