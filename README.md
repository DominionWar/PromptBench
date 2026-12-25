<p align="center"><img src="assets/banner.svg" alt="PromptBench" width="100%"></p>

[![CI](https://github.com/DominionWar/PromptBench/actions/workflows/ci.yml/badge.svg)](https://github.com/DominionWar/PromptBench/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/license-MIT-b93c25)](LICENSE)

**PromptBench** treats prompts like code: versions that cannot change silently, tests over a dataset, and a comparison that tells you which cases a new wording broke.

## Overview

A small change to a prompt can fix one answer and break three others. PromptBench runs every version against the same cases, records
the full answers, tokens and latency, and compares two versions case by case.

Each saved run contains the exact prompt text, inputs and checks, so it can be repeated later even if your files have moved on.

## Features

- **Prompt versions** stored as plain files and locked by hash.
- **A/B tests** that mix both versions in random order, so a slow moment on the server affects both equally.
- **Regression testing** with exit codes for CI and limits for broken cases, latency and cost.
- **Checks**: text, regular expressions, length, JSON Schema and single JSON fields.
- **Providers**: OpenAI and compatible servers, Anthropic, Gemini, Ollama, and recorded answers for offline tests.
- **Tokens, latency and cost**. Anything a provider does not report stays *unknown*; it is never estimated silently.
- **Interactive dashboard** written in TypeScript, and HTML, CSV and JSON reports.

## Architecture

```mermaid
flowchart LR
  C[promptbench.toml] --> R[runner]
  P[(prompts<br>locked versions)] --> R
  D[(dataset)] --> R
  R <--> A[provider adapters]
  R --> K[checks]
  R --> S[(runs/*.json)]
  S --> X[compare<br>paired cases, McNemar test]
  X --> CLI
  S --> W[local server<br>read-only]
  W --> UI[dashboard<br>TypeScript, Preact]
  S --> H[HTML, CSV, JSON]
```

The Python package contains the built dashboard, so Node.js is needed only to change it. Its source is in [`dashboard`](dashboard).

## Installation

Python 3.12 or later.

```
git clone https://github.com/DominionWar/PromptBench
cd PromptBench
python -m pip install .
```

## Quick start

The example project works offline with recorded answers:

```
mkdir demo
cd demo
promptbench init
promptbench run sentiment
promptbench dashboard
```

## CLI commands

| Command | Purpose |
| --- | --- |
| `promptbench init` | Create an example project |
| `promptbench prompts list`, `save`, `diff` | Manage prompt versions |
| `promptbench run SUITE` | Test one version; `--min-pass 0.9` fails below 90% |
| `promptbench ab SUITE --a NAME@v1 --b NAME@v2` | Test two versions side by side |
| `promptbench compare RUN RUN` | Compare saved runs |
| `promptbench rerun RUN` | Repeat a saved run and compare |
| `promptbench runs`, `show` | List runs; show failures |
| `promptbench report RUN...` | Export to HTML, CSV or JSON |
| `promptbench dashboard` | Interactive dashboard on this computer |

Exit codes: `0` success, `1` a regression, a low pass rate or failed requests, `2` a configuration error.

## Usage examples

[`examples/book-title`](examples/book-title) holds a real experiment. A 5-million-parameter model trained with
[ModelDev](https://github.com/DominionWar/ModelDev) names the novel a passage comes from. Does adding a question to the prompt help?

```
$ promptbench ab titles --a book-title@v1 --b book-title@v2 --workers 1
A               book-title@v1 on books-5m, 108 of 157 passed
B               book-title@v2 on books-5m, 103 of 157 passed
Broken in B     7  (p028, p032, p062, p063, p085, p086, p139)
Fixed in B      2  (p122, p129)
...
A passes 5 more of 157 cases. The difference could be chance (p = 0.18).
Regression: 7 cases passed before and fail now
```

It does not. Both runs are included, so you can explore them without the model:

```
promptbench --project examples/book-title dashboard
```

## Configuration

```toml
[models.fast]
provider = "openai"            # openai, anthropic, gemini, ollama or replay
model = "MODEL_NAME"
key_env = "MY_KEY"             # optional: name of the variable that holds the key
base_url = "https://host/v1"   # optional: a compatible server
max_tokens = 512
input_price = 0.5              # optional: price per million tokens
output_price = 1.5

[suites.support]
prompt = "support"             # newest version, or "support@v3"
dataset = "datasets/support.jsonl"
model = "fast"
checks = [{ type = "max_chars", value = 600 }]
```

Default key variables are `OPENAI_API_KEY`, `ANTHROPIC_API_KEY` and `GEMINI_API_KEY`. `temperature` is available for every provider except
Anthropic, whose current API no longer accepts it.

A dataset line holds inputs and its own checks:

```json
{"id": "refund", "vars": {"message": "Where is my refund?"}, "checks": [{"type": "json_field", "path": "topic", "value": "billing"}]}
```

| Check | Passes when the answer |
| --- | --- |
| `equals`, `contains`, `not_contains` | matches `value`; `ignore_case` is optional |
| `regex` | contains a match for `value` |
| `max_chars` | is at most `value` characters long |
| `json` | is valid JSON, and fits `schema` when given |
| `json_field` | has `value` at `path`, such as `items.0.name` |

## Screenshots

The comparison above in the dashboard:

![Comparison of two prompt versions](assets/compare.png)

Browsing the failures of one run:

![Filtered answers of one run](assets/run.png)

## Benchmarks

From the experiment above, 314 requests one at a time to a local model:

| | Version 1 | Version 2 |
| --- | ---: | ---: |
| Passed | 108 of 157 | 103 of 157 |
| 95% interval | 61.2% to 75.5% | 57.9% to 72.6% |
| Median latency | 79 ms | 75 ms |

Latency includes the network and the server's queue. Use `--workers 1` when latency is what you want to measure.

## Testing

```
python -m pip install -e ".[dev]"
ruff check src tests examples
mypy
pytest

cd dashboard
npm ci
npm run lint
npm run typecheck
npm test
```

Provider adapters are tested against simulated responses. No request was made to the paid services for this release.

## Security considerations

- Keys are read only from the environment. A configuration file that contains a key is refused.
- The key for an official service is not sent to a custom `base_url` unless you name it with `key_env`. Redirects are not followed.
- Saved runs contain prompts, inputs and answers, but no keys or server addresses. Treat them as confidential if your data is.
- The dashboard is read-only, listens on `127.0.0.1` and rejects requests addressed to other host names.
- Answers are escaped in reports, and CSV cells cannot start a spreadsheet formula.

## Limitations

- Checks are rules. They do not judge style or truth.
- A repeated run can differ, because providers change models and sampling is random. `--repeat` shows how much.
- The schema is used to check answers and is not sent to the provider as an output format.
- Prices come from your configuration and are not updated automatically. Cached or discounted tokens are not modelled.

## Roadmap

- Send JSON Schemas to providers that support structured output.
- Multi-turn conversations.

## Contributing

See [CONTRIBUTING.md](CONTRIBUTING.md). Report vulnerabilities as described in [SECURITY.md](SECURITY.md).

## License

[MIT](LICENSE)
