"""Rules that decide whether an answer passes."""

from __future__ import annotations

import json
import re
from collections.abc import Callable, Mapping, Sequence
from typing import Any

from jsonschema import Draft202012Validator
from jsonschema.exceptions import SchemaError
from referencing import Registry

from promptbench import PromptBenchError

Check = Mapping[str, Any]
_FENCE = re.compile(r"^```(?:json)?\s*\n(.*?)\n?```$", re.DOTALL)


def _fold(check: Check, text: str) -> str:
    return text.casefold() if check.get("ignore_case") else text


def _equals(check: Check, output: str) -> str:
    return "" if _fold(check, output.strip()) == _fold(check, str(check["value"]).strip()) else f"expected {check['value']!r}"


def _contains(check: Check, output: str) -> str:
    return "" if _fold(check, str(check["value"])) in _fold(check, output) else f"missing {check['value']!r}"


def _not_contains(check: Check, output: str) -> str:
    return f"contains {check['value']!r}" if _fold(check, str(check["value"])) in _fold(check, output) else ""


def _regex(check: Check, output: str) -> str:
    flags = re.IGNORECASE if check.get("ignore_case") else 0
    return "" if re.search(str(check["value"]), output, flags) else f"no match for {check['value']!r}"


def _max_chars(check: Check, output: str) -> str:
    return "" if len(output) <= int(check["value"]) else f"{len(output)} characters, limit {check['value']}"


def _decode(check: Check, output: str) -> Any:
    text = output.strip()
    if check.get("allow_fence") and (match := _FENCE.match(text)):
        text = match[1]

    def constant(name: str) -> None:
        raise ValueError(f"{name} is not valid JSON")

    return json.loads(text, parse_constant=constant)


def _json(check: Check, output: str) -> str:
    try:
        value = _decode(check, output)
    except (ValueError, RecursionError) as error:
        return f"not valid JSON: {error}"
    if "schema" not in check:
        return ""
    # An empty registry means that a schema can never cause a download.
    validator = Draft202012Validator(check["schema"], registry=Registry())
    errors = sorted(validator.iter_errors(value), key=lambda e: list(map(str, e.absolute_path)))
    return "; ".join(f"{e.json_path}: {e.message}" for e in errors[:3])


def _json_field(check: Check, output: str) -> str:
    try:
        value = _decode(check, output)
    except (ValueError, RecursionError) as error:
        return f"not valid JSON: {error}"
    for part in str(check["path"]).split("."):
        if isinstance(value, dict) and part in value:
            value = value[part]
        elif isinstance(value, list) and part.isdigit() and int(part) < len(value):
            value = value[int(part)]
        else:
            return f"no field {check['path']}"
    wanted = check["value"]
    same = value == wanted and isinstance(value, bool) == isinstance(wanted, bool)
    return "" if same else f"{check['path']} is {json.dumps(value, ensure_ascii=False)[:80]}"


# Name: (function, required keys, optional keys)
_RULES: dict[str, tuple[Callable[[Check, str], str], set[str], set[str]]] = {
    "equals": (_equals, {"value"}, {"ignore_case"}),
    "contains": (_contains, {"value"}, {"ignore_case"}),
    "not_contains": (_not_contains, {"value"}, {"ignore_case"}),
    "regex": (_regex, {"value"}, {"ignore_case"}),
    "max_chars": (_max_chars, {"value"}, set()),
    "json": (_json, set(), {"schema", "allow_fence"}),
    "json_field": (_json_field, {"path", "value"}, {"allow_fence"}),
}


def validate(check: Any, where: str) -> dict[str, Any]:
    """Reject mistakes in a rule before any request is paid for."""
    if not isinstance(check, dict) or check.get("type") not in _RULES:
        raise PromptBenchError(f"{where}: a check needs a 'type': {', '.join(_RULES)}")
    _, required, optional = _RULES[check["type"]]
    if missing := required - check.keys():
        raise PromptBenchError(f"{where}: check {check['type']!r} needs {', '.join(sorted(missing))}")
    if unknown := check.keys() - required - optional - {"type"}:
        raise PromptBenchError(f"{where}: check {check['type']!r} does not know {', '.join(sorted(unknown))}")
    try:
        if check["type"] == "regex":
            re.compile(str(check["value"]))
        if check["type"] == "max_chars" and int(check["value"]) < 0:
            raise ValueError("the limit is negative")
        if "schema" in check:
            Draft202012Validator.check_schema(check["schema"])
    except (re.error, SchemaError, TypeError, ValueError) as error:
        raise PromptBenchError(f"{where}: check {check['type']!r}: {str(error).splitlines()[0]}") from None
    return check


def evaluate(checks: Sequence[Check], output: str) -> list[dict[str, Any]]:
    """Return one ``{type, passed, detail}`` per rule."""
    results = []
    for check in checks:
        detail = _RULES[check["type"]][0](check, output)
        results.append({"type": check["type"], "passed": not detail, "detail": detail[:300]})
    return results
