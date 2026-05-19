from __future__ import annotations

import html
import re
from html.parser import HTMLParser
from typing import Any

import requests

from app.services.url_tools import infer_resource_type, normalize_url, parse_github_url


class _MetadataParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.in_title = False
        self.title_parts: list[str] = []
        self.meta: dict[str, str] = {}

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag.lower() == "title":
            self.in_title = True
            return
        if tag.lower() != "meta":
            return
        attr_map = {key.lower(): value or "" for key, value in attrs}
        name = (attr_map.get("name") or attr_map.get("property") or "").lower()
        content = attr_map.get("content") or ""
        if name and content:
            self.meta[name] = html.unescape(content.strip())

    def handle_endtag(self, tag: str) -> None:
        if tag.lower() == "title":
            self.in_title = False

    def handle_data(self, data: str) -> None:
        if self.in_title:
            self.title_parts.append(data)

    @property
    def title(self) -> str:
        return re.sub(r"\s+", " ", " ".join(self.title_parts)).strip()


class MetadataFetcher:
    def __init__(self, timeout_seconds: int = 15, github_client: Any | None = None):
        self.timeout_seconds = timeout_seconds
        self.github_client = github_client

    def fetch(self, url: str) -> dict[str, Any]:
        normalized = normalize_url(url)
        github = parse_github_url(normalized)
        if github:
            return self._fetch_github(normalized, github.owner, github.repo)
        return self._fetch_page(normalized)

    def _fetch_github(self, url: str, owner: str, repo: str) -> dict[str, Any]:
        metadata: dict[str, Any] = {
            "url": url,
            "resource_type": "github",
            "title": f"{owner}/{repo}",
            "description": "",
            "repo_owner": owner,
            "repo_name": repo,
        }
        try:
            if self.github_client:
                payload = self.github_client.get_json(f"/repos/{owner}/{repo}", timeout=self.timeout_seconds)
            else:
                response = requests.get(
                    f"https://api.github.com/repos/{owner}/{repo}",
                    headers={"Accept": "application/vnd.github+json", "User-Agent": "RepoVault/0.1"},
                    timeout=self.timeout_seconds,
                )
                if not response.ok:
                    return metadata
                payload = response.json()
            metadata.update(
                {
                    "title": payload.get("full_name") or metadata["title"],
                    "description": payload.get("description") or "",
                    "stars": payload.get("stargazers_count"),
                    "forks": payload.get("forks_count"),
                    "watchers": payload.get("subscribers_count") or payload.get("watchers_count"),
                    "stargazers_count": payload.get("stargazers_count"),
                    "forks_count": payload.get("forks_count"),
                    "watchers_count": payload.get("watchers_count"),
                    "subscribers_count": payload.get("subscribers_count"),
                    "language": payload.get("language"),
                    "topics": payload.get("topics") or [],
                    "homepage": payload.get("homepage") or "",
                    "license": (payload.get("license") or {}).get("spdx_id") or "",
                }
            )
        except requests.RequestException as exc:
            metadata["fetch_error"] = str(exc)
        return metadata

    def _fetch_page(self, url: str) -> dict[str, Any]:
        metadata: dict[str, Any] = {"url": url, "resource_type": infer_resource_type(url), "title": url, "description": ""}
        try:
            response = requests.get(
                url,
                headers={"User-Agent": "RepoVault/0.1"},
                timeout=self.timeout_seconds,
            )
            response.raise_for_status()
            parser = _MetadataParser()
            parser.feed(response.text[:250_000])
            title = parser.meta.get("og:title") or parser.meta.get("twitter:title") or parser.title
            description = (
                parser.meta.get("description")
                or parser.meta.get("og:description")
                or parser.meta.get("twitter:description")
                or ""
            )
            metadata.update({"title": title or url, "description": description})
        except requests.RequestException as exc:
            metadata["fetch_error"] = str(exc)
        return metadata
