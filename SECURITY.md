# Security Policy

RepoVault is a local-first app, but it handles credentials and personal knowledge content.

## Supported Versions

The current `main` branch is the only supported development line before a first tagged release.

## Reporting

If you find a vulnerability before this project has a public issue tracker, contact the maintainer privately. Do not publish working exploits or real tokens in issues.

## Credential Handling

- API keys and GitHub tokens are read from environment variables or `.env`.
- Tokens are not stored in SQLite.
- `.env`, `data/`, `repos/`, and most Obsidian workspace state are ignored by git.
- The settings API masks configured credentials.

## Local Data Risks

Before publishing or sharing a fork, review:

- `vault/` for private notes and saved links.
- `data/knowledge.db` for URLs, metadata, and paths.
- `repos/` for third-party source code and license obligations.
- `.env` for GitHub/OpenAI/DeepSeek credentials.
