# Contributing

Thanks for your interest in improving this sample.

## Before you start

- For bug fixes and small changes, open a pull request directly.
- For bigger changes, such as new features, deployment changes, or refactors, open an issue first so we can agree on the approach.
- Report security vulnerabilities privately. See [SECURITY.md](SECURITY.md).

## Making changes

1. Fork the repository and create a branch from `main`.
2. Install dependencies and run the checks:

   ```bash
   python -m pip install --upgrade "pip>=26.0"
   python -m pip install -r requirements-dev.txt
   python -m pytest -q
   ruff check .
   ```

3. Open a pull request against `main` with a short description of the change and how you tested it.

## Rules

- Never commit secrets, credentials, `.env` files, or customer data. The demo uses mock data only.
- Keep changes focused, and update the relevant README when behavior changes.
- Squad files (`.squad/`, `.github/agents/`, `.github/skills/`, `.copilot/`, `.mcp.json`, `SQUAD_BOOTSTRAP.md`, and the `squad-*.yml` workflows) are optional. You don't need Squad to contribute. See [Working with Squad](README.md#working-with-squad).

By participating, you agree to follow the [Code of Conduct](CODE_OF_CONDUCT.md).
