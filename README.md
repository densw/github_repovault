# RepoVault

<p align="center">
  <strong>Local-first knowledge vault for open-source projects, articles, videos, and technical resources.</strong>
</p>

<p align="center">
  <a href="#quick-start"><img alt="Python" src="https://img.shields.io/badge/Python-3.10%2B-3776AB?style=flat-square&logo=python&logoColor=white"></a>
  <a href="#development"><img alt="FastAPI" src="https://img.shields.io/badge/FastAPI-local%20web%20app-009688?style=flat-square&logo=fastapi&logoColor=white"></a>
  <a href="#obsidian-vault"><img alt="Obsidian" src="https://img.shields.io/badge/Obsidian-Markdown%20vault-7C3AED?style=flat-square"></a>
  <a href="#license"><img alt="License" src="https://img.shields.io/badge/License-TBD-lightgrey?style=flat-square"></a>
</p>

<!-- Keep these links. Translations will automatically update with the README. -->
<p align="center">
  <a href="https://zdoc.app/de/SWshy/repovault">Deutsch</a> |
  <a href="https://zdoc.app/en/SWshy/repovault">English</a> |
  <a href="https://zdoc.app/es/SWshy/repovault">Español</a> |
  <a href="https://zdoc.app/fr/SWshy/repovault">français</a> |
  <a href="https://zdoc.app/ja/SWshy/repovault">日本語</a> |
  <a href="https://zdoc.app/ko/SWshy/repovault">한국어</a> |
  <a href="https://zdoc.app/pt/SWshy/repovault">Português</a> |
  <a href="https://zdoc.app/ru/SWshy/repovault">Русский</a> |
  <a href="https://zdoc.app/zh/SWshy/repovault">中文</a>
</p>

RepoVault 是一个本地优先的开源知识仓库管理器。它把你看到的 GitHub 仓库、技术文章、视频和工具链接收进本地 SQLite 索引，并自动写成 Obsidian 可直接阅读和维护的 Markdown vault。

它面向一种很真实的工作流：看到好项目先收进来，不想立刻分类、不想手动写笔记、不想复制一堆信息。RepoVault 会帮你抓取元信息、调用 DeepSeek 或 OpenAI 分类、保存原生 README、同步 Git 仓库，并把内容整理成适合长期维护的本地知识库。

## Highlights

- **低摩擦收集**：粘贴一个或多个 URL 即可入库；也可以从浏览器历史记录、GitHub Stars、Watching、Forks 批量导入。
- **AI 自动整理**：按“大类 / 小分类 / 具体项目”三层目录写入 Obsidian vault，失败时自动降级到 Inbox。
- **原生 README 优先**：GitHub 项目优先保存项目自己的 `README.md`，不是只生成一份低信息量摘要。
- **中文阅读体验**：优先寻找中文 README；没有中文版本时可用本地 ModelScope Hy-MT 模型或 API 翻译为 `README_ZH.md`。
- **本地 Git 维护**：源码 clone 到 `repos/`，不污染 Obsidian vault；一键批量 clone / pull 并同步 README。
- **本地优先**：SQLite、Markdown vault、clone 仓库都在本机；API key 和 GitHub token 只从环境变量或 `.env` 读取。
- **可视化管理**：提供本地 Web 管理页，用于导入、搜索、筛选、编辑、删除、Git 更新和配置模型。

## Table of Contents

- [Quick Start](#quick-start)
- [How It Works](#how-it-works)
- [Core Features](#core-features)
- [Obsidian Vault](#obsidian-vault)
- [GitHub Integration](#github-integration)
- [AI Classification and Translation](#ai-classification-and-translation)
- [Configuration](#configuration)
- [API Reference](#api-reference)
- [Development](#development)
- [Security](#security)
- [Roadmap](#roadmap)

## Quick Start

### Run with Python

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

On macOS or Linux:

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

### Run with Docker

```bash
git clone https://github.com/SWshy/repovault.git
cd repovault
cp .env.example .env
docker compose up --build
```

Docker keeps runtime data on the host through bind mounts:

```text
./.env   -> local secrets and runtime settings written by the Settings page
./data   -> SQLite database
./vault  -> Obsidian Markdown vault
./repos  -> cloned GitHub repositories
./models -> ModelScope / Hugging Face model cache
```

打开管理页：

```text
http://127.0.0.1:8011
```

然后在 Obsidian 里打开项目下的 `vault/` 目录即可阅读和维护知识库。

## How It Works

```text
URL / browser history / GitHub account
        |
        v
metadata fetch + GitHub API
        |
        v
AI classification or offline fallback
        |
        v
SQLite index + Obsidian Markdown vault
        |
        v
Git clone / pull + native README sync
```

RepoVault 的核心原则是：**索引用 SQLite 管，阅读用 Obsidian 管，源码放在 vault 外面管**。

```text
RepoVault
├── app/                  # FastAPI backend, Jinja templates, static assets
├── data/knowledge.db      # local SQLite index and settings
├── repos/                 # cloned GitHub repositories
└── vault/                 # Obsidian Markdown knowledge vault
```

## Core Features

### Link Capture

在首页粘贴一个或多个链接，RepoVault 会逐条处理：

- 去重并规范化 URL。
- 抓取网页或 GitHub 元信息。
- 调用 AI 分类；失败时写入 `00-Inbox/待整理`。
- 写入 SQLite 索引。
- 生成或同步 Obsidian Markdown。

### Bulk Import

RepoVault 支持从本机和 GitHub 账号批量发现仓库：

- 本地浏览器历史：Chrome、Chrome Beta/Dev/Canary、Chromium、Edge、Brave、Vivaldi、Opera、Arc for Windows、Firefox。
- GitHub 账号：Starred repositories、Watching repositories、自己 fork 的 repositories。
- GitHub 深层链接会自动归并为仓库主页，例如 `github.com/owner/repo/blob/main/README.md` 会保存为 `https://github.com/owner/repo`。
- 导入任务在后台运行，页面会显示当前进度和新增/跳过/失败数量。

### Search and Management

管理页支持：

- 标题、摘要、URL、标签搜索。
- 类型、大类、小分类、标签、状态筛选。
- 编辑标题、摘要、分类、标签、保存理由。
- 单项重新分类。
- 移入垃圾桶、恢复、永久删除索引记录。
- 打开原链接、打开 Obsidian 笔记、单项 Git 更新。

## Obsidian Vault

每个资源按三层目录保存：

```text
vault/
└── 大类/
    └── 小分类/
        └── project-slug/
            ├── README.md
            └── README_ZH.md
```

Markdown frontmatter 使用扁平字段，方便 Obsidian properties、搜索和后续 Dataview 扩展：

```yaml
---
title: HKUDS/nanobot
url: https://github.com/HKUDS/nanobot
type: github
category: 人工智能
subcategory: AI Agent
tags:
  - ai-agent
  - llm
status: ready
repo_path: /path/to/repovault/repos/hkuds-nanobot
created_at: 2026-05-08T14:26:13+08:00
updated_at: 2026-05-08T14:26:13+08:00
---
```

GitHub 项目默认优先保存项目原生 README，而不是用 AI 摘要替代 README。AI 生成的信息主要用于索引、分类和辅助检索。

## GitHub Integration

RepoVault 的 GitHub 能力包括：

- 读取仓库元信息、topics、语言、描述。
- 读取原生 README。
- 导入 Starred、Watching、Forked 仓库。
- 批量 clone / pull 已保存仓库。
- 显示 GitHub API rate limit 状态。

推荐在 Settings 页面保存 GitHub Token，或者配置 GitHub OAuth Device Flow。

### Token Permissions

只采集公开仓库时，fine-grained token 通常只需要：

- Public repositories
- Contents: read-only
- Metadata: read-only

需要读取私有仓库时，请只给目标仓库的只读权限。Token 会写入本地 `.env`，不会保存进 SQLite。

### Device Flow

1. 打开 GitHub `Settings -> Developer settings -> OAuth Apps`。
2. 创建 OAuth App。
3. Homepage URL 可填 `http://127.0.0.1:8011`。
4. Authorization callback URL 可填 `http://127.0.0.1:8011/settings`。
5. 在 OAuth App 设置中启用 Device Flow。
6. 把 Client ID 填入 RepoVault Settings。
7. 点击“生成授权码”，在 GitHub device 页面输入页面展示的验证码。

## AI Classification and Translation

### Classification

默认 provider 为 `auto`：

1. 有 `DEEPSEEK_API_KEY` 时使用 DeepSeek。
2. 没有 DeepSeek 但有 `OPENAI_API_KEY` 时使用 OpenAI。
3. 都没有时使用离线规则并写入 Inbox。

分类输出包括：

- 资源类型：`github`、`article`、`video`、`tool`、`paper`、`other`
- 标题、中文摘要、保存理由
- 大类、小分类、slug
- tags、confidence、status
- 分类来源、provider、模型名、重试次数和错误记录

### README Translation

GitHub README 同步顺序：

1. 如果 URL 指向 `blob/<ref>/<path>.md`，优先保存这个 Markdown。
2. 否则请求 GitHub README API。
3. API 限流或失败时，尝试 raw `main/master/develop/dev` 分支上的常见 README 文件。
4. 如果 README 中发现中文 Markdown 链接，复制为 `README_ZH.md`。
5. 没有中文版本时，根据配置执行翻译。

默认翻译模式是 ModelScope 本地模型：

```dotenv
TRANSLATION_PROVIDER=modelscope
MODELSCOPE_TRANSLATION_MODEL_ID=AngelSlim/Hy-MT1.5-1.8B-1.25bit
MODELSCOPE_TRANSLATION_MODEL_REVISION=master
MODELSCOPE_TRANSLATION_MODEL_DIR=
```

可选模式：

- `modelscope`：使用 ModelScope + Transformers 本地推理。
- `api`：使用已配置的 DeepSeek/OpenAI 做 README 翻译。
- `local`：保留 legacy GGUF / `llama-cpp-python` 实验路径。
- `disabled`：只保存原生 README，不生成中文翻译。

## Configuration

复制 `.env.example` 为 `.env` 后按需填写：

```dotenv
DEEPSEEK_API_KEY=
OPENAI_API_KEY=

GITHUB_TOKEN=
GITHUB_API_BASE_URL=https://api.github.com
GITHUB_OAUTH_CLIENT_ID=
GITHUB_OAUTH_SCOPE=read:user public_repo

DEEPSEEK_MODEL=deepseek-v4-pro
OPENAI_MODEL=gpt-5.5

TRANSLATION_PROVIDER=modelscope
MODELSCOPE_TRANSLATION_MODEL_ID=AngelSlim/Hy-MT1.5-1.8B-1.25bit
MODELSCOPE_TRANSLATION_MODEL_REVISION=master
MODELSCOPE_TRANSLATION_MODEL_DIR=

LOCAL_TRANSLATION_MODEL_REPO=AngelSlim/Hy-MT1.5-1.8B-1.25bit-GGUF
LOCAL_TRANSLATION_MODEL_FILENAME=Hy-MT1.5-1.8B-1.25bit.gguf
LOCAL_TRANSLATION_MODEL_PATH=
```

大部分配置也可以在 Web Settings 页面修改。API key 和 token 不写入 SQLite。

## API Reference

### Resources

| Method | Endpoint | Description |
| --- | --- | --- |
| `POST` | `/api/links` | Submit one or more URLs. |
| `GET` | `/api/items` | Query resources with filters. |
| `PATCH` | `/api/items/{id}` | Update title, summary, category, tags, status, etc. |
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
| `POST` | `/api/git/update/{id}` | Clone or pull one repository and sync README. |
| `POST` | `/api/git/update-all` | Clone or pull all GitHub repositories and sync README. |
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

- Backend: FastAPI + server-rendered Jinja templates.
- Storage: SQLite plus local Markdown files.
- Frontend: vanilla JavaScript and CSS, no Node build pipeline.
- Tests: pytest + FastAPI TestClient.

## Troubleshooting

### GitHub API 403 or rate limit is exhausted

Save a GitHub token in Settings, then retry README sync or import. RepoVault displays `x-ratelimit-remaining` and related rate-limit data in the Settings page.

### GitHub Device Flow does not show a code

Check that the OAuth App Client ID is correct and Device Flow is enabled in GitHub OAuth App settings. RepoVault surfaces GitHub errors such as `device_flow_disabled` or `incorrect_client_credentials` directly in the UI.

### ModelScope dependencies are missing

Install project dependencies again:

```powershell
py -m pip install -r requirements.txt
```

Then click “同步 README” to retry failed `README_ZH.md` generation.

### README translation is too slow

Local translation can be slow on CPU. Options:

- Keep `modelscope` and let it finish in the background.
- Switch `TRANSLATION_PROVIDER=api` to use configured DeepSeek/OpenAI.
- Switch `TRANSLATION_PROVIDER=disabled` to keep only native README files.

## Security

- `.env` is ignored by git. Do not commit API keys or GitHub tokens.
- `data/knowledge.db` may contain private URLs, metadata, and local paths.
- `vault/` may contain personal notes or private resource links.
- `repos/` contains third-party source code and licenses; do not publish it unless you know what you are doing.
- Keep GitHub token permissions minimal and read-only when possible.

## Roadmap

- Browser extension or clipboard watcher for lower-friction capture.
- Obsidian Dataview templates and richer indexes.
- Better task queue UI for long-running imports and translations.
- Incremental README translation cache.
- Export/import profiles for sharing taxonomy rules across machines.

## Contributing

Issues and pull requests are welcome once the repository is published. For larger changes, open an issue first with:

- The workflow you want to improve.
- The expected behavior.
- Screenshots or logs if it is UI or sync related.
- Any constraints around local-only operation, privacy, or model provider usage.

## License

License is not finalized yet. Before publishing, choose and add a `LICENSE` file. For a personal productivity tool, MIT is usually a practical default; choose a different license if you need stronger copyleft or commercial-use restrictions.
