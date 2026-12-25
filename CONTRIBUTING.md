# Contributing to PromptBench

Bug reports, fixes and focused features are welcome.

1. Open an issue first for anything larger than a small fix, so the approach can be agreed on.
2. Create a branch and keep each pull request about one change.
3. Add or update tests for every change in behaviour.
4. Run the same checks as CI:

```
ruff check src tests examples
mypy
pytest
```

5. Describe what changed and how you tested it. Report only results you measured yourself.

Do not include secrets, personal data or files you may not redistribute. Contributions are accepted under the project's
license (MIT).
