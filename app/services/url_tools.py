from __future__ import annotations

import hashlib
import re
import unicodedata
from dataclasses import dataclass
from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse


_SLUG_RE = re.compile(r"[^a-z0-9]+")


@dataclass(frozen=True)
class GitHubInfo:
    owner: str
    repo: str
    repo_url: str
    clone_url: str
    slug: str


def normalize_url(url: str) -> str:
    cleaned = (url or "").strip()
    if not cleaned:
        return ""
    parsed = urlparse(cleaned)
    if not parsed.scheme:
        parsed = urlparse("https://" + cleaned)
    scheme = parsed.scheme.lower()
    netloc = parsed.netloc.lower()
    path = parsed.path.rstrip("/")
    query_pairs = [
        (key, value)
        for key, value in parse_qsl(parsed.query, keep_blank_values=True)
        if not key.lower().startswith("utm_")
    ]
    query = urlencode(query_pairs)
    return urlunparse((scheme, netloc, path, "", query, ""))


def safe_slug(value: str, fallback: str = "item") -> str:
    normalized = unicodedata.normalize("NFKD", value or "")
    ascii_value = normalized.encode("ascii", "ignore").decode("ascii")
    slug = _SLUG_RE.sub("-", ascii_value.lower()).strip("-")
    if not slug:
        digest = hashlib.sha1((value or fallback).encode("utf-8")).hexdigest()[:10]
        slug = f"{fallback}-{digest}"
    return slug[:80].strip("-") or fallback


def parse_github_url(url: str) -> GitHubInfo | None:
    parsed = urlparse(normalize_url(url))
    if parsed.netloc.lower() != "github.com":
        return None
    parts = [part for part in parsed.path.split("/") if part]
    if len(parts) < 2:
        return None
    owner = parts[0]
    repo = parts[1].removesuffix(".git")
    if not owner or not repo:
        return None
    repo_url = f"https://github.com/{owner}/{repo}"
    return GitHubInfo(
        owner=owner,
        repo=repo,
        repo_url=repo_url,
        clone_url=f"{repo_url}.git",
        slug=safe_slug(f"{owner}-{repo}"),
    )


def infer_resource_type(url: str) -> str:
    parsed = urlparse(normalize_url(url))
    host = parsed.netloc.lower()
    if parse_github_url(url):
        return "github"
    if host in {"youtu.be", "www.youtube.com", "youtube.com", "m.youtube.com"}:
        return "video"
    if "bilibili.com" in host or "vimeo.com" in host:
        return "video"
    return "article"

