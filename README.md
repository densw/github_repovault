# RepoVault

<p align="center">
  <strong>Turn GitHub repositories, articles, and videos into a local Obsidian knowledge vault.</strong>
</p>

<p align="center">
  <a href="#quick-start"><img alt="Python" src="https://img.shields.io/badge/Python-3.10%2B-3776AB?style=flat-square&logo=python&logoColor=white"></a>
  <a href="#docker"><img alt="Docker" src="https://img.shields.io/badge/Docker-ready-2496ED?style=flat-square&logo=docker&logoColor=white"></a>
  <a href="#obsidian-vault"><img alt="Obsidian" src="https://img.shields.io/badge/Obsidian-Markdown%20vault-7C3AED?style=flat-square"></a>
  <a href="#license"><img alt="License" src="https://img.shields.io/badge/License-TBD-lightgrey?style=flat-square"></a>
</p>

<!-- Keep these links. Translations will automatically update with the README. -->
<p align="center">
  <a href="https://zdoc.app/de/SWshy/github_repovault">Deutsch</a> | 
  <a href="https://zdoc.app/en/SWshy/github_repovault">English</a> | 
  <a href="https://zdoc.app/es/SWshy/github_repovault">Español</a> | 
  <a href="https://zdoc.app/fr/SWshy/github_repovault">français</a> | 
  <a href="https://zdoc.app/ja/SWshy/github_repovault">日本語</a> | 
  <a href="https://zdoc.app/ko/SWshy/github_repovault">한국어</a> | 
  <a href="https://zdoc.app/pt/SWshy/github_repovault">Português</a> | 
  <a href="https://zdoc.app/ru/SWshy/github_repovault">Русский</a> | 
  <a href="https://zdoc.app/zh/SWshy/github_repovault">中文</a>
</p>

RepoVault is a local-first knowledge manager for people who collect useful open-source projects faster than they can organize them. Paste links, import GitHub activity or browser history, let an LLM classify the resource, and keep the result as Markdown that Obsidian can read directly.

For GitHub repositories, RepoVault stores the project README as the primary note instead of replacing it with a thin generated summary. When a Chinese README is available, it is saved as `README_ZH.md`. If the repository does not provide one, RepoVault can fetch the synchronized Chinese README from [zdoc](https://www.zdoc.app/zh) at `https://www.zdoc.app/zh/<owner>/<repo>`.

## Highlights

- **Fast capture**: paste one or many URLs, or bulk-import GitHub repositories from browser history, Stars, Watching, and Forks.
- **Obsidian-native output**: resources are written into a three-level vault structure: `category/subcategory/resource/README.md`.
- **Native README first**: GitHub projects keep their upstream `README.md` content and Markdown layout.
- **zdoc README translation**: synchronized Chinese README pages from zdoc are saved as `README_ZH.md` when no native Chinese README exists.
- **AI-assisted classification**: DeepSeek or OpenAI can classify resources, generate summaries, tags, and folder names.
- **Local Git maintenance**: source repositories live in `repos/`, outside the Obsidian vault; one button can clone or pull every GitHub project.
- **Local-first storage**: SQLite, Markdown notes, and cloned repositories stay on your machine.
- **GitHub auth support**: use a token or Device Flow to reduce anonymous API rate limits and import account activity.

## Table of Contents

- [Quick Start](#quick-start)
- [Docker](#docker)
- [How It Works](#how-it-works)
- [Obsidian Vault](#obsidian-vault)
- [README Sync and Translation](#readme-sync-and-translation)
- [GitHub Integration](#github-integration)
- [Configuration](#configuration)
- [API Reference](#api-reference)
- [Development](#development)
- [Security](#security)
- [Roadmap](#roadmap)

## Quick Start

### Windows

```powershell
git clone https://github.com/SWshy/repovault.git
cd repovault
py -m venv .venv
.\.venv\Scripts\Activate.ps1
py -m pip install -U pip
py -m pip install -r requirements.txt
Copy-Item .env.example .env
python -m uvicorn app.main:app --reload --host 127.0.0.1 --port 8011
```

Open <http://127.0.0.1:8011>.

### macOS or Linux

```bash
git clone https://github.com/SWshy/repovault.git
cd repovault
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -U pip
python -m pip install -r requirements.txt
cp .env.example .env
python -m uvicorn app.main:app --reload --host 127.0.0.1 --port 8011
```

Open <http://127.0.0.1:8011>.

## Docker

```bash
git clone https://github.com/SWshy/repovault.git
cd repovault
cp .env.example .env
docker compose up --build
```

Runtime data is kept on the host:

```text
./.env  -> local secrets and settings
./data  -> SQLite database
./vault -> Obsidian Markdown vault
./repos -> cloned GitHub repositories
```

## How It Works

```mermaid
flowchart LR
  A["Paste or import links"] --> B["Fetch metadata"]
  B --> C["Classify with DeepSeek / OpenAI / offline fallback"]
  C --> D["Write Obsidian Markdown"]
  D --> E["Sync GitHub README"]
  E --> F["Find native Chinese README"]
  F --> G["Fetch zdoc Chinese README when needed"]
  E --> H["Clone or pull repos outside the vault"]
```

RepoVault keeps two separate local areas:

- `vault/`: the Obsidian vault, containing Markdown notes, indexes, `README.md`, and optional `README_ZH.md`.
- `repos/`: cloned Git repositories. This keeps large source trees out of Obsidian indexing.

## Obsidian Vault

Each resource gets a stable folder:

```text
vault/
  AI/
    Agents/
      hkuds-nanobot/
        README.md
        README_ZH.md
        _Index.md
```

Generated notes use flat YAML frontmatter so Obsidian properties remain readable:

```yaml
title: HKUDS/nanobot
url: https://github.com/HKUDS/nanobot
type: github
category: AI
subcategory: Agents
tags: [ai, agent, llm]
repo_path: repos/hkuds-nanobot
status: ready
```

RepoVault also refreshes vault indexes so categories and subcategories stay navigable through Obsidian links.

## README Sync and Translation

GitHub README sync follows this order:

1. Save the upstream README as `README.md`.
2. If the README already looks Chinese, skip `README_ZH.md`.
3. If the README links to a Chinese Markdown file, save that file as `README_ZH.md`.
4. Try common Chinese README filenames such as `README_ZH.md`, `README_CN.md`, and `README.zh-CN.md`.
5. In `zdoc` mode, fetch `https://www.zdoc.app/zh/<owner>/<repo>` and convert the translated README page back to Markdown.
6. In `api` mode, use the configured DeepSeek or OpenAI key as an explicit fallback translator.

The default is:

```env
TRANSLATION_PROVIDER=zdoc
```

Supported values:

- `zdoc`: fetch synchronized Chinese README pages from zdoc.
- `api`: translate Markdown through the configured DeepSeek or OpenAI provider.
- `disabled`: save only upstream or native Chinese README files.

## GitHub Integration

RepoVault can work anonymously, but authenticated GitHub access is recommended for large imports or frequent README sync.

Supported options:

- `GITHUB_TOKEN`: a personal access token saved in `.env`.
- GitHub Device Flow: configure `GITHUB_OAUTH_CLIENT_ID` in Settings, generate a user code, and authorize in the browser.

GitHub-backed features:

- repository metadata fetch
- README fetch with higher rate limits
- clone or pull all saved repositories
- import Stars, Watching, and Forks

## Configuration

Copy `.env.example` to `.env` and fill only what you need:

```env
DEEPSEEK_API_KEY=
OPENAI_API_KEY=

GITHUB_TOKEN=
GITHUB_API_BASE_URL=https://api.github.com
GITHUB_OAUTH_CLIENT_ID=
GITHUB_OAUTH_SCOPE=read:user public_repo

DEEPSEEK_MODEL=deepseek-v4-pro
OPENAI_MODEL=gpt-5.5

TRANSLATION_PROVIDER=zdoc
```

Most non-secret settings can also be edited from the local Settings page. API keys and GitHub tokens are read from environment variables or `.env`; they are not stored in SQLite.

## API Reference

### Resources

| Method | Endpoint | Description |
| --- | --- | --- |
| `POST` | `/api/links` | Submit one or more URLs. |
| `GET` | `/api/items` | Query resources with filters. |
| `PATCH` | `/api/items/{id}` | Update title, summary, category, tags, status, and other metadata. |
| `DELETE` | `/api/items/{id}` | Move a resource to trash. |
| `POST` | `/api/items/{id}/restore` | Restore a trashed resource. |
| `DELETE` | `/api/items/{id}/permanent` | Permanently delete an index record. |
| `POST` | `/api/items/{id}/reclassify` | Re-run AI classification. |

### Import

| Method | Endpoint | Description |
| --- | --- | --- |
| `POST` | `/api/import/browser-history` | Import GitHub repositories from local browser history. |
| `POST` | `/api/import/github` | Import GitHub Stars, Watching, and Forks. |
| `GET` | `/api/import/jobs/{job_id}` | Poll import progress. |

Add `?wait=1` to import endpoints if a script needs blocking behavior.

### Git and README

| Method | Endpoint | Description |
| --- | --- | --- |
| `POST` | `/api/git/update/{id}` | Clone or pull one repository and sync README files. |
| `POST` | `/api/git/update-all` | Clone or pull all GitHub repositories and sync README files. |
| `POST` | `/api/readme/backfill` | Start a background README sync job. |
| `GET` | `/api/readme/jobs/{job_id}` | Poll README sync progress. |

### Settings and GitHub Auth

| Method | Endpoint | Description |
| --- | --- | --- |
| `GET` | `/api/settings` | Read public settings. |
| `PUT` | `/api/settings` | Update local settings. |
| `GET` | `/api/github/status` | Check token, user, and rate limit status. |
| `POST` | `/api/github/token` | Save GitHub token to `.env`. |
| `DELETE` | `/api/github/token` | Remove GitHub token from `.env`. |
| `POST` | `/api/github/device/start` | Start GitHub Device Flow. |
| `POST` | `/api/github/device/poll` | Poll GitHub Device Flow. |

## Development

```powershell
.\.venv\Scripts\Activate.ps1
python -m pytest
python -m compileall app
node --check app\static\app.js
```

Project conventions:

- Backend: FastAPI with server-rendered Jinja templates.
- Storage: SQLite plus local Markdown files.
- Frontend: vanilla JavaScript and CSS, no Node build pipeline.
- Tests: pytest and FastAPI TestClient.

## Security

- Secrets are loaded from environment variables or `.env`.
- `.env`, `data/`, `vault/`, and `repos/` are ignored for public release.
- GitHub tokens should use the smallest practical scope.
- Device Flow tokens are written to `.env` only after authorization succeeds.

## Troubleshooting

### GitHub API 403 or rate limit is exhausted

Save a GitHub token in Settings, then retry README sync or import. RepoVault displays rate-limit information in the Settings page.

### GitHub Device Flow does not show a code

Check that the OAuth App Client ID is correct and Device Flow is enabled in GitHub OAuth App settings. RepoVault surfaces GitHub errors such as `device_flow_disabled` and `incorrect_client_credentials` directly in the UI.

### zdoc translation is missing

Open `https://www.zdoc.app/zh/<owner>/<repo>` in a browser. If zdoc has not generated that repository yet or the page is unavailable, switch `TRANSLATION_PROVIDER=api` or keep only the upstream README.

## Roadmap

- Richer background job history for long imports and README sync.
- Better Obsidian templates for personal notes and update logs.
- Optional browser extension for one-click capture.
- More import sources for newsletters, bookmarks, and watch-later queues.

## Contributing

Issues and pull requests are welcome. For larger changes, open an issue first with the workflow, data model, or UI change you want to make.

## License

No license has been selected yet. Add a license before distributing or accepting external contributions.
