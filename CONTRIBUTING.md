# Contributing

Thanks for your interest in Agent Platform!

## Getting started

1. Fork the repository and clone your fork.
2. Create and activate a virtual environment.
3. Install development dependencies with `python -m pip install -e ".[dev]"`.
4. Run the test suite with `pytest`.

## Pull requests

- Keep changes focused and explain the motivation.
- Add or update tests for behavior changes.
- Update documentation when public behavior changes.
- Do not commit secrets, local environment files, or generated artifacts.
- Open an issue first for large architectural changes.

## Code quality

Prefer small, typed, well-documented components. Keep the orchestration engine independent of specific model providers and UI frameworks.
