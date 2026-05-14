# Contributing

Thanks for improving RepoVault.

## Local Setup

```powershell
py -m venv .venv
.\.venv\Scripts\Activate.ps1
py -m pip install -U pip
py -m pip install -r requirements.txt
python -m uvicorn app.main:app --reload --host 127.0.0.1 --port 8011
```

## Checks

Run these before opening a pull request:

```powershell
python -m pytest
python -m compileall app
node --check app\static\app.js
```

## Development Notes

- Keep `vault/`, `repos/`, `data/`, `.env`, and local model files out of commits.
- Prefer small, behavior-focused patches.
- Add tests for API behavior, GitHub auth behavior, README sync, and path safety.
- Keep the UI simple: local tool first, no marketing-style landing page.
- Do not add new hosted services to the core path; RepoVault should keep working locally.

## Pull Request Checklist

- Tests pass.
- README or `.env.example` updated when configuration changes.
- No API keys, tokens, personal vault notes, or cloned third-party repos are included.
- User-facing text is clear in Chinese and does not expose implementation errors.
