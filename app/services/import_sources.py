from __future__ import annotations

import os
import re
import shutil
import sqlite3
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from app.services.url_tools import parse_github_url


GITHUB_RESERVED_OWNER_NAMES = {
    "about",
    "account",
    "apps",
    "codespaces",
    "collections",
    "dashboard",
    "events",
    "explore",
    "features",
    "gist",
    "issues",
    "login",
    "marketplace",
    "new",
    "notifications",
    "orgs",
    "pricing",
    "pulls",
    "search",
    "settings",
    "signup",
    "sponsors",
    "stars",
    "topics",
    "trending",
}


@dataclass(frozen=True)
class ImportCandidate:
    url: str
    title: str = ""
    source: str = ""
    visit_count: int = 0


@dataclass(frozen=True)
class BrowserHistoryDatabase:
    browser: str
    profile: str
    path: Path
    kind: str


class BrowserHistoryImporter:
    def __init__(self, local_app_data: Path | None = None, app_data: Path | None = None):
        self.local_app_data = Path(local_app_data or os.getenv("LOCALAPPDATA", ""))
        self.app_data = Path(app_data or os.getenv("APPDATA", ""))

    def collect_github_repositories(self, limit: int = 200) -> dict[str, Any]:
        candidates: list[ImportCandidate] = []
        errors: list[dict[str, str]] = []
        databases = self.discover_databases()
        per_database_limit = max(limit * 5, 100)
        for database in databases:
            try:
                candidates.extend(self._read_database(database, per_database_limit))
            except (OSError, sqlite3.Error) as exc:
                errors.append({"browser": database.browser, "profile": database.profile, "error": str(exc)})
        candidates.sort(key=lambda candidate: candidate.visit_count, reverse=True)
        return {
            "candidates": _dedupe_candidates(candidates, limit),
            "sources": [
                {"browser": database.browser, "profile": database.profile, "path": str(database.path)}
                for database in databases
            ],
            "errors": errors,
        }

    def discover_databases(self) -> list[BrowserHistoryDatabase]:
        databases: list[BrowserHistoryDatabase] = []
        for browser, root in _chromium_roots(self.local_app_data, self.app_data):
            if not root.exists():
                continue
            for history_path in root.glob("*/History"):
                if history_path.is_file():
                    databases.append(
                        BrowserHistoryDatabase(browser, history_path.parent.name, history_path, "chromium")
                    )
        for browser, root in _firefox_roots(self.app_data):
            if not root.exists():
                continue
            for places_path in root.glob("*/places.sqlite"):
                if places_path.is_file():
                    databases.append(
                        BrowserHistoryDatabase(browser, places_path.parent.name, places_path, "firefox")
                    )
        return databases

    def _read_database(self, database: BrowserHistoryDatabase, limit: int) -> list[ImportCandidate]:
        copied = _copy_sqlite_database(database.path)
        try:
            with sqlite3.connect(copied) as conn:
                if database.kind == "firefox":
                    return _read_firefox_history(conn, database, limit)
                return _read_chromium_history(conn, database, limit)
        finally:
            _remove_sqlite_copy(copied)


class GitHubAccountImporter:
    def __init__(self, github_client: Any):
        self.github_client = github_client

    def collect_repositories(
        self,
        include_starred: bool = True,
        include_forks: bool = True,
        include_watching: bool = True,
        limit: int = 200,
    ) -> dict[str, Any]:
        if not getattr(self.github_client, "configured", False):
            raise ValueError("GitHub token is not configured")
        candidates: list[ImportCandidate] = []
        errors: list[dict[str, str]] = []
        if include_starred:
            candidates.extend(self._collect_endpoint("/user/starred?per_page=100", "github:starred", limit, errors))
        if include_watching:
            candidates.extend(
                self._collect_endpoint("/user/subscriptions?per_page=100", "github:watching", limit, errors)
            )
        if include_forks:
            forked = [
                repo
                for repo in self._paged_json("/user/repos?per_page=100&type=owner&sort=updated", limit, errors)
                if repo.get("fork")
            ]
            candidates.extend(_repo_candidate(repo, "github:forks") for repo in forked)
        return {"candidates": _dedupe_candidates(candidates, limit), "errors": errors}

    def _collect_endpoint(self, path: str, source: str, limit: int, errors: list[dict[str, str]]) -> list[ImportCandidate]:
        return [_repo_candidate(repo, source) for repo in self._paged_json(path, limit, errors)]

    def _paged_json(self, path: str, limit: int, errors: list[dict[str, str]]) -> list[dict[str, Any]]:
        repos: list[dict[str, Any]] = []
        next_path = path
        while next_path and len(repos) < limit:
            try:
                response = self.github_client.get(next_path, timeout=30)
                response.raise_for_status()
                payload = response.json()
            except Exception as exc:  # noqa: BLE001 - endpoint errors should not kill other imports.
                errors.append({"source": next_path, "error": str(exc)})
                break
            if not isinstance(payload, list):
                errors.append({"source": next_path, "error": "GitHub returned a non-list response"})
                break
            repos.extend(repo for repo in payload if isinstance(repo, dict))
            next_path = _next_link(response.headers.get("Link", ""))
        return repos[:limit]


def canonical_github_repo_url(url: str) -> str | None:
    parsed = urlparse(url)
    if parsed.netloc.lower() not in {"github.com", "www.github.com"}:
        return None
    info = parse_github_url(url)
    if info is None:
        return None
    if info.owner.lower() in GITHUB_RESERVED_OWNER_NAMES:
        return None
    if not _repo_name_is_plausible(info.repo):
        return None
    return info.repo_url


def _repo_name_is_plausible(repo: str) -> bool:
    return bool(re.fullmatch(r"[A-Za-z0-9_.-]+", repo)) and repo not in {".", ".."}


def _chromium_roots(local_app_data: Path, app_data: Path) -> list[tuple[str, Path]]:
    return [
        ("Chrome", local_app_data / "Google" / "Chrome" / "User Data"),
        ("Chrome Beta", local_app_data / "Google" / "Chrome Beta" / "User Data"),
        ("Chrome Dev", local_app_data / "Google" / "Chrome Dev" / "User Data"),
        ("Chrome Canary", local_app_data / "Google" / "Chrome SxS" / "User Data"),
        ("Chromium", local_app_data / "Chromium" / "User Data"),
        ("Edge", local_app_data / "Microsoft" / "Edge" / "User Data"),
        ("Brave", local_app_data / "BraveSoftware" / "Brave-Browser" / "User Data"),
        ("Vivaldi", local_app_data / "Vivaldi" / "User Data"),
        ("Arc", local_app_data / "Packages" / "TheBrowserCompany.Arc_ttt1ap7aakyb4" / "LocalCache" / "Local" / "Arc" / "User Data"),
        ("Opera", app_data / "Opera Software"),
    ]


def _firefox_roots(app_data: Path) -> list[tuple[str, Path]]:
    return [("Firefox", app_data / "Mozilla" / "Firefox" / "Profiles")]


def _copy_sqlite_database(path: Path) -> Path:
    handle = tempfile.NamedTemporaryFile(prefix="repovault-history-", suffix=".sqlite", delete=False)
    handle.close()
    copied = Path(handle.name)
    shutil.copy2(path, copied)
    for suffix in ("-wal", "-shm"):
        sidecar = Path(str(path) + suffix)
        if sidecar.exists():
            shutil.copy2(sidecar, Path(str(copied) + suffix))
    return copied


def _remove_sqlite_copy(path: Path) -> None:
    for target in [path, Path(str(path) + "-wal"), Path(str(path) + "-shm")]:
        try:
            target.unlink()
        except OSError:
            pass


def _read_chromium_history(
    conn: sqlite3.Connection,
    database: BrowserHistoryDatabase,
    limit: int,
) -> list[ImportCandidate]:
    rows = conn.execute(
        """
        SELECT url, title, visit_count
        FROM urls
        WHERE url LIKE 'https://github.com/%/%' OR url LIKE 'http://github.com/%/%'
        ORDER BY visit_count DESC, last_visit_time DESC
        LIMIT ?
        """,
        (limit,),
    ).fetchall()
    return _history_rows_to_candidates(rows, f"browser:{database.browser}:{database.profile}")


def _read_firefox_history(
    conn: sqlite3.Connection,
    database: BrowserHistoryDatabase,
    limit: int,
) -> list[ImportCandidate]:
    rows = conn.execute(
        """
        SELECT url, title, visit_count
        FROM moz_places
        WHERE url LIKE 'https://github.com/%/%' OR url LIKE 'http://github.com/%/%'
        ORDER BY visit_count DESC, last_visit_date DESC
        LIMIT ?
        """,
        (limit,),
    ).fetchall()
    return _history_rows_to_candidates(rows, f"browser:{database.browser}:{database.profile}")


def _history_rows_to_candidates(rows: list[tuple[Any, ...]], source: str) -> list[ImportCandidate]:
    candidates: list[ImportCandidate] = []
    for row in rows:
        repo_url = canonical_github_repo_url(str(row[0] or ""))
        if not repo_url:
            continue
        candidates.append(
            ImportCandidate(
                url=repo_url,
                title=str(row[1] or ""),
                visit_count=int(row[2] or 0),
                source=source,
            )
        )
    return candidates


def _repo_candidate(repo: dict[str, Any], source: str) -> ImportCandidate:
    url = repo.get("html_url") or ""
    return ImportCandidate(url=canonical_github_repo_url(url) or url, title=repo.get("full_name") or "", source=source)


def _dedupe_candidates(candidates: list[ImportCandidate], limit: int) -> list[ImportCandidate]:
    seen: set[str] = set()
    deduped: list[ImportCandidate] = []
    for candidate in candidates:
        url = canonical_github_repo_url(candidate.url)
        if not url or url in seen:
            continue
        seen.add(url)
        deduped.append(ImportCandidate(url=url, title=candidate.title, source=candidate.source, visit_count=candidate.visit_count))
        if len(deduped) >= limit:
            break
    return deduped


def _next_link(header: str) -> str:
    for part in header.split(","):
        if 'rel="next"' not in part:
            continue
        match = re.search(r"<([^>]+)>", part)
        return match.group(1) if match else ""
    return ""
