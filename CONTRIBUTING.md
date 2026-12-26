# Contributing to agyswap

Use the [repository](https://github.com/Plana-Solutions/agy-swap) to propose changes. Before making a patch, read [Architecture](docs/architecture.md) and [the coding instructions](AGENTS.md).

```sh
uv sync --locked
uv run agyswap --help
uv run pytest tests/test_agy_swap.py
```

Install Antigravity CLI 1.5.22 or newer for live smoke tests. Both the CLI and dashboard resolve profiles under the current home directory. Use an isolated home for smoke tests unless you intend to use your own saved profiles. Automated tests use temporary homes and block writes to real account stores. Never include sign-in codes, tokens, or credential-file contents in test output or bug reports.

Keep pull requests focused and include the commands and platforms you actually tested. The user-facing guide is [docs/antigravity.md](docs/antigravity.md).
