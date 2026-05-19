# GitHub RepoVault

<!-- Keep these links. Translations will automatically update with the README. -->
<a href="https://zdoc.app/de/SWshy/github_repovault">Deutsch</a> |
<a href="https://zdoc.app/en/SWshy/github_repovault">English</a> |
<a href="https://zdoc.app/es/SWshy/github_repovault">Español</a> |
<a href="https://zdoc.app/fr/SWshy/github_repovault">français</a> |
<a href="https://zdoc.app/ja/SWshy/github_repovault">日本語</a> |
<a href="https://zdoc.app/ko/SWshy/github_repovault">한국어</a> |
<a href="https://zdoc.app/pt/SWshy/github_repovault">Português</a> |
<a href="https://zdoc.app/ru/SWshy/github_repovault">Русский</a> |
<a href="https://zdoc.app/zh/SWshy/github_repovault">中文</a>

GitHub RepoVault 是一个本地优先的 GitHub 资源知识库工具。它可以把 GitHub 仓库、文章和视频链接收集起来，自动抓取元数据、分类整理，并把仓库 README 同步成 Obsidian 可以直接打开的 Markdown 知识库。

项目适合经常收藏开源项目、想把 Star / Watching / Fork 里的资源沉淀成本地资料库的人使用。所有运行数据默认保存在本机，API Key 和 GitHub Token 只从环境变量或 `.env` 读取，不会写入数据库。

## 界面预览

![RepoVault 首页预览](https://github.com/SWshy/github_repovault/blob/main/docs/images/home.png?raw=true)

## 主要功能

- 批量导入链接：支持手动粘贴多个 URL。
- GitHub 账号导入：支持导入 Star、Watching、Fork 的仓库。
- 浏览器历史导入：从本地浏览器历史中提取访问过的 GitHub 仓库。
- README 同步：优先保存上游仓库原始 `README.md`。
- 中文 README：发现原生中文 README 时保存为 `README_ZH.md`，也可通过 zdoc 获取同步中文版本。
- AI 辅助分类：可使用 DeepSeek 或 OpenAI 生成分类、摘要、标签和保存理由；没有 key 时会走离线兜底分类。
- Obsidian 友好：按 `分类/子分类/资源名` 生成 Markdown 目录和索引。
- 本地 Git 维护：可以把已保存的 GitHub 仓库 clone / pull 到本地 `repos/`。
- 本地 Web 界面：FastAPI + Jinja2 模板 + 原生 JavaScript，无前端构建流程。

## 技术栈

- Python 3.10+
- FastAPI
- SQLite
- Jinja2
- 原生 JavaScript / CSS
- pytest
- Docker / Docker Compose

## 快速开始

### Windows

```powershell
git clone https://github.com/SWshy/github_repovault.git
cd github_repovault

py -m venv .venv
.\.venv\Scripts\Activate.ps1

py -m pip install -U pip
py -m pip install -r requirements.txt

Copy-Item .env.example .env
python -m uvicorn app.main:app --reload --host 127.0.0.1 --port 8011
```

打开：

```text
http://127.0.0.1:8011
```

### macOS / Linux

```bash
git clone https://github.com/SWshy/github_repovault.git
cd github_repovault

python3 -m venv .venv
source .venv/bin/activate

python -m pip install -U pip
python -m pip install -r requirements.txt

cp .env.example .env
python -m uvicorn app.main:app --reload --host 127.0.0.1 --port 8011
```

打开：

```text
http://127.0.0.1:8011
```

## Docker 启动

```bash
git clone https://github.com/SWshy/github_repovault.git
cd github_repovault
cp .env.example .env
docker compose up --build
```

默认服务地址：

```text
http://127.0.0.1:8011
```

Docker 会把运行数据挂载到宿主机：

```text
./.env   本地配置和密钥
./data   SQLite 数据库
./vault  Obsidian Markdown 知识库
./repos  克隆下来的 GitHub 仓库
```

这些目录都属于本地运行产物，不建议提交到公开仓库。

## 配置说明

复制 `.env.example` 为 `.env` 后按需填写：

```env
DEEPSEEK_API_KEY=
OPENAI_API_KEY=

GITHUB_TOKEN=
GITHUB_API_BASE_URL=https://api.github.com

DEEPSEEK_MODEL=deepseek-v4-pro
OPENAI_MODEL=gpt-5.5

TRANSLATION_PROVIDER=zdoc
```

常用配置：

| 配置项 | 说明 |
| --- | --- |
| `DEEPSEEK_API_KEY` | DeepSeek API Key，用于 AI 分类或翻译兜底 |
| `OPENAI_API_KEY` | OpenAI API Key，用于 AI 分类或翻译兜底 |
| `GITHUB_TOKEN` | GitHub Personal Access Token，用于提高 API 限额 |
| `GITHUB_API_BASE_URL` | GitHub API 地址，默认 `https://api.github.com` |
| `TRANSLATION_PROVIDER` | 中文 README 来源，可选 `zdoc`、`api`、`disabled` |

如果不配置 AI Key，项目仍可运行，只是分类和摘要会使用离线规则兜底。

## 工作流程

```mermaid
flowchart LR
  A["提交链接或导入来源"] --> B["抓取网页 / GitHub 元数据"]
  B --> C["AI 或离线规则分类"]
  C --> D["写入 SQLite"]
  D --> E["生成 Obsidian Markdown"]
  E --> F["同步原始 README"]
  F --> G["保存中文 README"]
  F --> H["可选 clone / pull 仓库"]
```

核心目录分工：

```text
app/                 应用代码
app/services/        分类、导入、GitHub、README 同步、Vault 写入等服务
app/templates/       Jinja2 页面模板
app/static/          前端 JavaScript 和 CSS
tests/               pytest 测试
data/                本地数据库，运行时生成，不提交
vault/               本地 Obsidian 知识库，运行时生成，不提交
repos/               本地克隆仓库，运行时生成，不提交
```

## API 概览

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| `POST` | `/api/links` | 提交一个或多个链接 |
| `GET` | `/api/items` | 查询资源列表 |
| `PATCH` | `/api/items/{id}` | 修改资源信息 |
| `DELETE` | `/api/items/{id}` | 移入回收站 |
| `POST` | `/api/items/{id}/restore` | 从回收站恢复 |
| `DELETE` | `/api/items/{id}/permanent` | 永久删除索引记录 |
| `POST` | `/api/items/{id}/reclassify` | 重新分类 |
| `POST` | `/api/import/browser-history` | 从浏览器历史导入 GitHub 仓库 |
| `POST` | `/api/import/github` | 从 GitHub Star / Watching / Fork 导入 |
| `POST` | `/api/git/update/{id}` | 更新单个仓库并同步 README |
| `POST` | `/api/git/update-all` | 更新全部 GitHub 仓库 |
| `POST` | `/api/readme/backfill` | 批量补同步 README |
| `GET` | `/api/settings` | 查看公开配置 |
| `PUT` | `/api/settings` | 更新本地配置 |
| `POST` | `/api/github/token` | 设置当前进程内的 GitHub Token |
| `DELETE` | `/api/github/token` | 清除当前进程内的 GitHub Token |

导入接口支持 `?wait=1`，方便脚本等待任务完成。

## 开发与测试

```powershell
.\.venv\Scripts\Activate.ps1

python -m pytest
python -m compileall app
node --check app\static\app.js
```

项目约定：

- 后端保持 FastAPI 服务和本地文件系统优先。
- 前端使用原生 JavaScript，不引入 Node 构建链。
- 新增配置时同步更新 `.env.example` 和 README。
- 新增接口或关键行为时补充 pytest。
- 不把 `.env`、数据库、个人知识库、克隆仓库、缓存目录提交到仓库。

## 安全说明

请不要提交以下内容：

- `.env`
- `data/`
- `vault/`
- `repos/`
- `.venv/`
- `.idea/`
- `.pytest_cache/`
- 任何 API Key、GitHub Token、私钥、Cookie、浏览器历史数据库

仓库中的 `.env.example` 只保留空字段，真实密钥只放在本地 `.env` 或系统环境变量中。

GitHub Token 建议使用最小权限。公开仓库 README 同步通常只需要读取公开内容；如果访问私有仓库，请按实际需要授予只读权限。

## 常见问题

### GitHub API 403 或限额不足

在 `.env` 中设置 `GITHUB_TOKEN`，或在设置页临时粘贴 GitHub Personal Access Token 后重试。

### 没有生成中文 README

检查 `TRANSLATION_PROVIDER`：

- `zdoc`：尝试从 zdoc 获取中文 README。
- `api`：使用已配置的 DeepSeek 或 OpenAI 翻译。
- `disabled`：只保存上游原始 README 和仓库内已有中文 README。

### 不想提交个人知识库内容

保持默认 `.gitignore` 即可。`vault/`、`data/`、`repos/` 都会被忽略。

## 许可证

当前项目暂未指定开源许可证。公开分发或接受外部贡献前，建议先补充明确的 License。
