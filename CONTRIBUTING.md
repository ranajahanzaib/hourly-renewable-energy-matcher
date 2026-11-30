# Contributing

Contributions are welcome. Open an issue to discuss a substantial change before beginning work. Smaller fixes can be submitted directly as pull requests.

## Development setup

Install the prerequisites listed in the [README](README.md), then run:

```bash
make setup
```

Run the checks before submitting a change:

```bash
make test
make lint
cd apps/web && pnpm build
```

## Pull requests

- Keep changes focused and describe the behavior they change.
- Add or update tests when behavior changes.
- Update user-facing documentation when commands, limitations, or outputs change.
- Include test results and note any checks that could not be run.
- Follow the [Code of Conduct](CODE_OF_CONDUCT.md).

Use the pull request template to summarize the change and its verification.

## Reporting issues

Use the GitHub issue templates to report reproducible bugs or propose features. Do not include credentials, private data, or security-sensitive details in public issues. Follow [SECURITY.md](.github/SECURITY.md) to report vulnerabilities.
