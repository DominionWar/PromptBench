import csv
import io
import json
import threading
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import httpx
import pytest

from promptbench import PromptBenchError
from promptbench.checks import evaluate, validate
from promptbench.cli import main
from promptbench.compare import compare, mcnemar, regressions, verdict
from promptbench.project import Model, Project
from promptbench.prompts import Library
from promptbench.providers import HttpProvider, ProviderError
from promptbench.report import to_csv, to_html
from promptbench.runner import cost, execute, percentile, wilson
from promptbench.server import make_server


@pytest.fixture
def folder(tmp_path):
    assert main(["--project", str(tmp_path), "init"]) == 0
    return tmp_path


def draft(root: Path, user: str, name: str = "sentiment") -> None:
    (root / "prompts" / name / "draft.toml").write_text(f"user = {json.dumps(user)}\n", encoding="utf-8")


def passes(check, output):
    return evaluate([validate({**check}, "test")], output)[0]["passed"]


# Prompts


def test_saved_versions_are_locked(folder):
    library = Library(folder / "prompts")
    with pytest.raises(PromptBenchError, match="identical to v1"):
        library.save("sentiment")
    draft(folder, "New {{message}}")
    assert library.save("sentiment").version == "v2"
    assert library.load("sentiment").version == "v2"
    assert library.load("sentiment@v1").system
    path = folder / "prompts/sentiment/v1.toml"
    path.write_text(path.read_text(encoding="utf-8").replace("label", "tag"), encoding="utf-8")
    with pytest.raises(PromptBenchError, match="was edited after it was saved"):
        library.load("sentiment@v1")


def test_values_are_not_templates(folder):
    draft(folder, "{{ a }} and {{b}}")
    prompt = Library(folder / "prompts").load("sentiment@draft")
    assert prompt.render({"a": "{{b}}", "b": "\\1 {x}", "unused": ""})[1] == "{{b}} and \\1 {x}"
    with pytest.raises(PromptBenchError, match="needs a value for b"):
        prompt.render({"a": "1"})


@pytest.mark.parametrize("name", ["../x", "A", "", "a/b", "sentiment@v9", "sentiment@../v1", "missing"])
def test_bad_references(folder, name):
    with pytest.raises(PromptBenchError):
        Library(folder / "prompts").load(name)


# Checks


@pytest.mark.parametrize(
    ("check", "good", "bad"),
    [
        ({"type": "equals", "value": "Yes"}, " Yes\n", "yes"),
        ({"type": "equals", "value": "straße", "ignore_case": True}, "STRASSE", "x"),
        ({"type": "contains", "value": "مرحبا"}, "قال مرحبا", "قال"),
        ({"type": "not_contains", "value": "sorry"}, "ok", "so sorry"),
        ({"type": "regex", "value": r"^\d{4}$"}, "2026", "26"),
        ({"type": "max_chars", "value": 3}, "abc", "abcd"),
        ({"type": "json"}, '{"a": [1]}', "{'a': 1}"),
        ({"type": "json"}, "1", "NaN"),
        ({"type": "json", "allow_fence": True}, '```json\n{"a": 1}\n```', "```json\nx\n```"),
        ({"type": "json", "schema": {"type": "object", "required": ["n"]}}, '{"n": 1}', '{"m": 1}'),
        ({"type": "json_field", "path": "a.1.b", "value": 2}, '{"a": [0, {"b": 2}]}', '{"a": [0]}'),
        ({"type": "json_field", "path": "ok", "value": True}, '{"ok": true}', '{"ok": 1}'),
    ],
)
def test_checks(check, good, bad):
    assert passes(check, good)
    assert not passes(check, bad)


@pytest.mark.parametrize(
    "check",
    [
        {"type": "magic"}, {"type": "contains"}, {"type": "contains", "value": "a", "ignorecase": True},
        {"type": "regex", "value": "("}, {"type": "json", "schema": {"type": "nothing"}}, {"type": "max_chars", "value": "x"},
        "text",
    ],
)  # fmt: skip
def test_invalid_checks_are_found_early(check):
    with pytest.raises(PromptBenchError):
        validate(check, "test")


def test_schema_references_are_never_downloaded():
    check = validate({"type": "json", "schema": {"$ref": "http://127.0.0.1:9/schema"}}, "test")
    with pytest.raises(Exception, match="Unresolvable"):
        evaluate([check], "{}")


# Project


@pytest.mark.parametrize(
    ("text", "message"),
    [
        ('[models.m]\nprovider="openai"\nmodel="x"\napi_key="abc"', "do not store keys"),
        ('[models.m]\nprovider="other"\nmodel="x"', "provider must be"),
        ('[models.m]\nprovider="openai"\nmodel="x"\nmax_tokens=true', "must be a number"),
        ('[models.m]\nprovider="anthropic"\nmodel="x"\ntemperature=0', "does not accept temperature"),
        ('[suites.s]\nprompt="p"\ndataset="d"\nmodel="none"', "is not defined"),
        ("[oops]", "unknown section"),
        ("[", "promptbench.toml"),
    ],
)
def test_configuration_errors(tmp_path, text, message):
    (tmp_path / "promptbench.toml").write_text(text, encoding="utf-8")
    with pytest.raises(PromptBenchError, match=message):
        Project(tmp_path)


def test_files_stay_inside_the_project(folder):
    with pytest.raises(PromptBenchError, match="outside"):
        Project(folder).path("../secret.jsonl")
    with pytest.raises(PromptBenchError, match="outside"):
        Project(folder).path(str(folder.parent / "secret.jsonl"))


@pytest.mark.parametrize(
    "line", ["{", "[]", '{"id": "a"}', '{"id":"late","vars":{},"checks":[]}\n' * 2, '{"id":"a","vars":{},"x":1}']
)
def test_dataset_errors(folder, line):
    (folder / "datasets/sentiment.jsonl").write_text(line, encoding="utf-8")
    project = Project(folder)
    with pytest.raises(PromptBenchError):
        project.cases(project.suite("sentiment"))


# Providers

ANSWERS = {
    "openai": {
        "choices": [{"message": {"content": "hi"}, "finish_reason": "stop"}],
        "usage": {"prompt_tokens": 7, "completion_tokens": 2},
    },
    "anthropic": {
        "content": [{"type": "thinking"}, {"type": "text", "text": "hi"}],
        "usage": {"input_tokens": 7, "output_tokens": 2},
    },
    "gemini": {
        "candidates": [{"content": {"parts": [{"text": "x", "thought": True}, {"text": "hi"}]}}],
        "usageMetadata": {"promptTokenCount": 7, "candidatesTokenCount": 1, "thoughtsTokenCount": 1},
    },
    "ollama": {"message": {"content": "hi"}, "prompt_eval_count": 7, "eval_count": 2},
}  # fmt: skip


@pytest.mark.parametrize("name", ANSWERS)
def test_adapters(monkeypatch, name):
    sent = []

    def handle(request):
        sent.append(request)
        return httpx.Response(200, json=ANSWERS[name])

    monkeypatch.setenv("TEST_KEY", "sk-secret")
    provider = HttpProvider(Model("m", name, "some/model", key_env="TEST_KEY"), transport=httpx.MockTransport(handle))
    answer = provider.ask("c", "be brief", "hello")
    assert (answer.text, answer.input_tokens, answer.output_tokens) == ("hi", 7, 2)
    body = json.loads(sent[0].content)
    assert "be brief" in json.dumps(body) and "hello" in json.dumps(body)
    assert "sk-secret" in str(sent[0].headers.raw) and "sk-secret" not in str(sent[0].url)
    if name == "anthropic":
        assert sent[0].headers["anthropic-version"] == "2026-10-21" and "temperature" not in body
    if name == "gemini":
        assert "/models/some%2Fmodel:generateContent" in str(sent[0].url)


def flaky(statuses, seen):
    def handle(request):
        status = statuses[min(len(seen), len(statuses) - 1)]
        seen.append(status)
        return httpx.Response(status, json=ANSWERS["openai"], headers={"retry-after": "0"})

    return httpx.MockTransport(handle)


@pytest.mark.parametrize(("statuses", "calls", "works"), [([429, 503, 200], 3, True), ([400], 1, False), ([500], 4, False)])
def test_retries(statuses, calls, works):
    seen = []
    provider = HttpProvider(Model("m", "openai", "x", base_url="http://127.0.0.1:1/v1"), transport=flaky(statuses, seen))
    if works:
        assert provider.ask("c", "", "q").text == "hi"
    else:
        with pytest.raises(ProviderError, match="HTTP"):
            provider.ask("c", "", "q")
    assert len(seen) == calls


def test_keys_stay_private(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "sk-secret")
    requests = []

    def handle(request):
        requests.append(request)
        return httpx.Response(401, text="bad key sk-secret")

    transport = httpx.MockTransport(handle)
    HttpProvider(Model("m", "openai", "x", base_url="https://other.example/v1"), transport=transport)._client.get(
        "https://other.example"
    )
    assert "authorization" not in requests[0].headers  # The official key is not sent to another address.
    with pytest.raises(ProviderError) as error:
        HttpProvider(Model("m", "openai", "x"), transport=transport).ask("c", "", "q")
    assert "sk-secret" not in str(error.value) and "[key]" in str(error.value)
    for url in ("http://example.com/v1", "file:///x", "https://user:pw@example.com"):
        with pytest.raises(PromptBenchError):
            HttpProvider(Model("m", "openai", "x", base_url=url))
    monkeypatch.delenv("OPENAI_API_KEY")
    with pytest.raises(PromptBenchError, match="OPENAI_API_KEY"):
        HttpProvider(Model("m", "openai", "x"))


def test_unexpected_response_is_an_error():
    transport = httpx.MockTransport(lambda request: httpx.Response(200, json={"choices": []}))
    with pytest.raises(ProviderError, match="unexpected response"):
        HttpProvider(Model("m", "ollama", "x"), transport=transport).ask("c", "", "q")


# Statistics


def test_statistics():
    assert mcnemar(0, 0) == 1 and mcnemar(1, 9) == pytest.approx(0.021484375) and mcnemar(5, 5) == 1
    assert wilson(8, 10) == pytest.approx((0.4901625, 0.9433178), abs=1e-6)
    assert [percentile([4, 1, 3, 2], q) for q in (0.5, 0.95)] == [2, 4] and percentile([], 0.5) is None
    priced = Model("m", "openai", "x", input_price=2, output_price=10)
    assert cost(priced, 1000, 100) == pytest.approx(0.003)
    assert cost(priced, None, 100) is None and cost(Model("m", "openai", "x"), 1, 1) is None


def recorded(folder, answers, version="v1"):
    lines = [json.dumps({"id": i, "output": text}) for i, text in answers.items()]
    (folder / "datasets/recorded.jsonl").write_text("\n".join(lines), encoding="utf-8")
    project = Project(folder)
    suite = project.suite("sentiment")
    cases, digest = project.cases(suite)
    prompt = project.library.load(f"sentiment@{version}")
    return execute(project, [prompt], project.model("recorded"), cases, suite="sentiment", dataset={"sha256": digest})[0]


NEGATIVE, POSITIVE = '{"label": "negative"}', '{"label": "positive"}'


def test_compare_finds_regressions(folder):
    good = recorded(folder, {"late": NEGATIVE, "thanks": POSITIVE})
    bad = recorded(folder, {"late": POSITIVE, "thanks": POSITIVE})
    missing = recorded(folder, {"late": NEGATIVE})
    result = compare(good, bad)
    assert (result["broken"], result["fixed"], result["cases"]) == (["late"], [], 2)
    assert regressions(result) == ["1 cases passed before and fail now"] and not regressions(result, max_broken=1)
    assert "could be chance" in verdict(result) and verdict(result).startswith("A passes 1 more")
    assert not regressions(compare(bad, good))
    assert "requests failed for 1 cases" in regressions(compare(good, missing))
    assert "cost is unknown" in regressions(compare(good, good), max_cost=0.1)[0]
    changed = json.loads(json.dumps(good))
    changed["cases"][0]["vars"]["message"] = "different"
    assert compare(good, changed)["cases"] == 1


def test_a_case_passes_only_when_every_repeat_does():
    from promptbench.runner import summarise

    row = {"case": "a", "error": "", "latency_ms": 1.0, "input_tokens": 1, "output_tokens": None, "cost": None}
    summary = summarise([{**row, "passed": True}, {**row, "passed": False}], 1)
    assert summary["passed"] == 0 and summary["input_tokens"] == 2 and summary["output_tokens"] is None


# Reports and dashboard


def test_ids_sort_by_start(folder):
    ids = [recorded(folder, {"late": NEGATIVE, "thanks": POSITIVE})["id"] for _ in range(5)]
    assert ids == sorted(ids)


def test_reports_escape_model_output(folder):
    run = recorded(folder, {"late": "</script><script>alert(1)</script>", "thanks": "=HYPERLINK(1)"})
    page = to_html([run])
    assert "<script>alert(1)" not in page and page.count("</script>") == 2
    data = page.split('id="data">')[1].split("</script>")[0]
    assert json.loads(data)["runs"][0]["results"][0]["output"].startswith("</script>")
    rows = list(csv.DictReader(io.StringIO(to_csv(run))))
    assert rows[1]["output"] == "'=HYPERLINK(1)"


def test_dashboard_is_local_and_read_only(folder):
    project = Project(folder)
    run = recorded(folder, {"late": NEGATIVE, "thanks": POSITIVE})
    project.save_run(run)
    server = make_server(project)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{server.server_port}"

    def get(path, **headers):
        try:
            with urllib.request.urlopen(urllib.request.Request(base + path, headers=headers)) as response:
                return response.status, response.read(), response.headers
        except urllib.error.HTTPError as error:
            return error.code, error.read(), error.headers

    try:
        assert server.server_address[0] == "127.0.0.1"
        assert json.loads(get("/api/runs")[1])[0]["id"] == run["id"]
        assert json.loads(get(f"/api/run?id={run['id']}")[1]) == run
        assert json.loads(get(f"/api/compare?a={run['id']}&b={run['id']}")[1])["comparison"]["broken"] == []
        assert json.loads(get("/api/prompts")[1])[0]["versions"][0]["version"] == "v1"
        status, page, headers = get("/")
        assert status == 200 and b"app.js" in page and "script-src 'self'" in headers["Content-Security-Policy"]
        assert get("/", Host="evil.example")[0] == 403
        for path in ("/../promptbench.toml", "/api/run?id=..%2Fx", "/api/run", "/nothing"):
            assert get(path)[0] == 404
        with pytest.raises(urllib.error.HTTPError, match="501"):
            urllib.request.urlopen(urllib.request.Request(base + "/api/runs", method="POST"))
    finally:
        server.shutdown()
        server.server_close()


# Command line


class FakeModel(BaseHTTPRequestHandler):
    """An OpenAI-compatible server whose answers depend on the prompt."""

    def do_POST(self):
        text = json.loads(self.rfile.read(int(self.headers["content-length"])))["messages"][-1]["content"]
        label = "negative" if "late" in text and "careless" not in text else "positive"
        answer = {
            "choices": [{"message": {"content": json.dumps({"label": label})}}],
            "usage": {"prompt_tokens": 10, "completion_tokens": 5},
        }
        body = json.dumps(answer).encode()
        self.send_response(200)
        self.send_header("content-length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


@pytest.fixture
def live(folder):
    server = ThreadingHTTPServer(("127.0.0.1", 0), FakeModel)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    with (folder / "promptbench.toml").open("a", encoding="utf-8") as file:
        file.write(
            f'\n[models.live]\nprovider="openai"\nmodel="fake"\nbase_url="http://127.0.0.1:{server.server_port}/v1"\n'
            "input_price=1.0\noutput_price=2.0\n"
        )
    yield folder
    server.shutdown()
    server.server_close()


def test_whole_workflow(live, capsys):
    def cli(*args):
        code = main(["--project", str(live), *args])
        return code, capsys.readouterr().out

    assert cli("run", "sentiment", "--model", "live", "--repeat", "2", "--min-pass", "1")[0] == 0
    run = Project(live).load_run("latest")
    assert run["summary"]["input_tokens"] == 40 and run["summary"]["cost"] == pytest.approx(4 * 20e-6)
    assert "127.0.0.1" not in json.dumps(run)  # Saved runs do not reveal addresses.
    draft(live, "Be careless. {{message}}")
    assert "v2" in cli("prompts", "save", "sentiment")[1]
    assert "+user: Be careless" in cli("prompts", "diff", "sentiment@v1", "sentiment@v2")[1]
    code, out = cli("ab", "sentiment", "--model", "live", "--a", "sentiment@v1", "--b", "sentiment@v2")
    assert code == 1 and "Regression: 1 cases passed before and fail now" in out
    ids = Project(live).run_ids()
    assert len(ids) == 3
    code, out = cli("rerun", run["id"])
    assert code == 0 and "pass equally many" in out
    assert cli("run", "sentiment", "--model", "live", "--min-pass", "0.9")[0] == 1
    code, out = cli("show")
    assert code == 0 and "label is" in out
    assert cli("report", run["id"], "--out", str(live / "r.html"))[0] == 0
    assert cli("report", run["id"], "--format", "csv")[1].count("\n") == 5
    assert "sentiment@v2" in cli("runs")[1]


def test_run_records_cannot_redirect_a_key(live):
    main(["--project", str(live), "run", "sentiment", "--model", "live"])
    path = live / "runs" / f"{Project(live).run_ids()[0]}.json"
    run = json.loads(path.read_text(encoding="utf-8"))
    run["model"]["base_url"] = "https://evil.example"
    path.write_text(json.dumps(run), encoding="utf-8")
    assert main(["--project", str(live), "rerun", "latest"]) == 0


def test_errors_have_no_traceback(tmp_path, capsys):
    assert main(["--project", str(tmp_path), "run", "x"]) == 2
    assert "run 'promptbench init'" in capsys.readouterr().err
