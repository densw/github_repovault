from __future__ import annotations

import base64
import json
import re
import threading
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from html.parser import HTMLParser
from inspect import signature
from pathlib import Path, PurePosixPath
from typing import Any
from urllib.parse import quote, urlparse

import requests

from app.config import AppSettings
from app.services.classifier import ClassificationResult
from app.services.url_tools import parse_github_url
from app.services.vault import VaultWriter


README_CANDIDATES = [
    "README.md",
    "readme.md",
    "Readme.md",
]

ZH_README_CANDIDATES = [
    "README_ZH.md",
    "README.zh.md",
    "README_zh.md",
    "README-CN.md",
    "README_CN.md",
    "README.zh-CN.md",
    "README_zh-CN.md",
    "README-zh-CN.md",
    "README_zh_CN.md",
    "README-中文.md",
    "README_中文.md",
]

ZDOC_BASE_URL = "https://www.zdoc.app"


@dataclass
class ReadmeSyncResult:
    ok: bool
    note_path: Path
    readme_zh_path: Path | None = None
    source: str = ""
    zh_source: str = ""
    error: str = ""


class MarkdownTranslator:
    def __init__(self, settings: AppSettings):
        self.settings = settings

    @property
    def provider(self) -> str:
        return (self.settings.translation_provider or "zdoc").lower()

    def translate_github_readme(self, owner: str, repo: str) -> str:
        if self.provider != "zdoc":
            raise RuntimeError("GitHub README translation is only available in zdoc mode")
        markdown = _fetch_zdoc_markdown(owner, repo, timeout=max(self.settings.request_timeout_seconds, 30))
        if not markdown:
            raise RuntimeError(f"zdoc did not return a Chinese README for {owner}/{repo}")
        return markdown

    def translate(self, markdown: str, progress: Any | None = None) -> str:
        provider = self.provider
        if provider == "zdoc":
            raise RuntimeError("zdoc mode needs a GitHub repository URL, not raw Markdown")
        if provider == "disabled":
            raise RuntimeError("README translation is disabled")
        if provider != "api":
            raise RuntimeError(f"Unsupported README translation provider: {provider}")
        if self.settings.effective_provider == "deepseek":
            return self._translate_deepseek(markdown)
        if self.settings.effective_provider == "openai":
            return self._translate_openai(markdown)
        raise RuntimeError("API README translation needs DEEPSEEK_API_KEY or OPENAI_API_KEY")

    def _translate_deepseek(self, markdown: str) -> str:
        chunks = _split_markdown(markdown)
        return "\n\n".join(self._translate_deepseek_chunk(chunk) for chunk in chunks)

    def _translate_deepseek_chunk(self, markdown: str) -> str:
        response = requests.post(
            f"{self.settings.deepseek_base_url.rstrip('/')}/chat/completions",
            headers={"Authorization": f"Bearer {self.settings.deepseek_api_key}", "Content-Type": "application/json"},
            json={
                "model": self.settings.deepseek_model,
                "messages": _translation_messages(markdown),
                "response_format": {"type": "json_object"},
                "max_tokens": 8000,
                "stream": False,
            },
            timeout=max(self.settings.request_timeout_seconds, 90),
        )
        response.raise_for_status()
        content = response.json()["choices"][0]["message"]["content"]
        return json.loads(content)["markdown"]

    def _translate_openai(self, markdown: str) -> str:
        chunks = _split_markdown(markdown)
        return "\n\n".join(self._translate_openai_chunk(chunk) for chunk in chunks)

    def _translate_openai_chunk(self, markdown: str) -> str:
        response = requests.post(
            f"{self.settings.openai_base_url.rstrip('/')}/responses",
            headers={"Authorization": f"Bearer {self.settings.openai_api_key}", "Content-Type": "application/json"},
            json={
                "model": self.settings.openai_model,
                "input": [
                    {"role": "developer", "content": _translation_messages(markdown)[0]["content"]},
                    {"role": "user", "content": _translation_messages(markdown)[1]["content"]},
                ],
                "max_output_tokens": 8000,
                "text": {
                    "format": {
                        "type": "json_schema",
                        "name": "markdown_translation",
                        "schema": {
                            "type": "object",
                            "additionalProperties": False,
                            "required": ["markdown"],
                            "properties": {"markdown": {"type": "string"}},
                        },
                        "strict": True,
                    }
                },
            },
            timeout=max(self.settings.request_timeout_seconds, 90),
        )
        response.raise_for_status()
        payload = response.json()
        text = payload.get("output_text", "")
        if not text:
            for item in payload.get("output", []):
                for content in item.get("content", []):
                    text = content.get("text", "")
                    if text:
                        break
        return json.loads(text)["markdown"]


class ReadmeSyncService:
    def __init__(
        self,
        vault_writer: VaultWriter,
        translator: Any | None = None,
        background_translation: bool = False,
        github_client: Any | None = None,
        progress_callback: Any | None = None,
    ):
        self.vault_writer = vault_writer
        self.translator = translator
        self.background_translation = background_translation
        self.github_client = github_client
        self.progress_callback = progress_callback
        self.translation_executor = ThreadPoolExecutor(max_workers=1) if background_translation else None

    def sync_from_local_repo(
        self,
        record: dict[str, Any],
        classification: ClassificationResult,
        repo_path: Path,
    ) -> ReadmeSyncResult:
        folder = self.vault_writer.resource_folder(classification)
        folder.mkdir(parents=True, exist_ok=True)
        note_path = folder / "README.md"
        readme_path = _find_readme(Path(repo_path), record.get("url", ""))
        if readme_path is None:
            return ReadmeSyncResult(False, note_path, error=f"No README markdown found in {repo_path}")

        original = readme_path.read_text(encoding="utf-8", errors="replace")
        note_path.write_text(original, encoding="utf-8")
        zh_path = None
        zh_error = ""
        try:
            zh_path = self._write_zh_readme(folder, original, readme_path.parent, readme_path, record.get("url", ""))
        except Exception as exc:  # noqa: BLE001 - original README is still useful if translation fails.
            zh_error = f"README_ZH sync failed: {exc}"
        self.vault_writer.refresh_indexes()
        return ReadmeSyncResult(True, note_path, zh_path, source=str(readme_path), zh_source="local", error=zh_error)

    def sync_from_remote(
        self,
        record: dict[str, Any],
        classification: ClassificationResult,
    ) -> ReadmeSyncResult:
        folder = self.vault_writer.resource_folder(classification)
        folder.mkdir(parents=True, exist_ok=True)
        note_path = folder / "README.md"
        original = self._fetch_remote_readme(record.get("url", ""))
        if original is None:
            return ReadmeSyncResult(False, note_path, error="No remote README markdown found")
        note_path.write_text(original["content"], encoding="utf-8")
        zh_path = None
        zh_error = ""
        try:
            zh_content = self._fetch_remote_zh_readme(original)
            if _looks_chinese(original["content"]):
                zh_path = None
            elif zh_content:
                zh_path = folder / "README_ZH.md"
                zh_path.write_text(zh_content, encoding="utf-8")
            elif self._uses_zdoc_translation():
                zh_path = folder / "README_ZH.md"
                self._write_zdoc_translation(zh_path, original["owner"], original["repo"])
            elif self.translator:
                zh_path = folder / "README_ZH.md"
                self._write_translation(zh_path, original["content"])
        except Exception as exc:  # noqa: BLE001 - original README is still useful if translation fails.
            zh_error = f"README_ZH sync failed: {exc}"
        self.vault_writer.refresh_indexes()
        return ReadmeSyncResult(True, note_path, zh_path, source=original["source"], zh_source="remote", error=zh_error)

    def retry_translation_from_note(self, note_path: Path, source_url: str = "") -> ReadmeSyncResult:
        note_path = Path(note_path)
        if not note_path.exists():
            return ReadmeSyncResult(False, note_path, error=f"README markdown not found: {note_path}")
        if not self.translator:
            return ReadmeSyncResult(False, note_path, error="README translation is disabled")
        original = note_path.read_text(encoding="utf-8", errors="replace")
        if _looks_chinese(original):
            return ReadmeSyncResult(True, note_path, None, source=str(note_path), zh_source="skipped")
        zh_path = note_path.parent / "README_ZH.md"
        try:
            if self._uses_zdoc_translation():
                github = parse_github_url(source_url)
                if github is None:
                    raise RuntimeError("zdoc retry needs the original GitHub repository URL")
                self._write_zdoc_translation(zh_path, github.owner, github.repo)
            else:
                self._write_translation(zh_path, original)
        except Exception as exc:  # noqa: BLE001 - keep retry visible to the user.
            return ReadmeSyncResult(False, note_path, zh_path, source=str(note_path), error=f"README_ZH sync failed: {exc}")
        return ReadmeSyncResult(True, note_path, zh_path, source=str(note_path), zh_source="retry")

    def _write_zh_readme(
        self,
        folder: Path,
        original: str,
        readme_dir: Path,
        readme_path: Path,
        source_url: str = "",
    ) -> Path | None:
        if _looks_chinese(original):
            return None
        linked = _find_linked_zh_markdown(original, readme_dir)
        candidate = linked or _find_chinese_readme(readme_dir, readme_path.parent)
        zh_path = folder / "README_ZH.md"
        if candidate:
            zh_path.write_text(candidate.read_text(encoding="utf-8", errors="replace"), encoding="utf-8")
            return zh_path
        if self._uses_zdoc_translation():
            github = parse_github_url(source_url)
            if github:
                self._write_zdoc_translation(zh_path, github.owner, github.repo)
                return zh_path
        if self.translator:
            self._write_translation(zh_path, original)
            return zh_path
        return None

    def _uses_zdoc_translation(self) -> bool:
        return bool(self.translator and getattr(self.translator, "provider", "") == "zdoc")

    def _write_zdoc_translation(self, zh_path: Path, owner: str, repo: str) -> None:
        if not self.background_translation:
            zh_path.write_text(self.translator.translate_github_readme(owner, repo), encoding="utf-8")
            return
        zh_path.write_text("# README Chinese translation\n\nFetching synchronized zdoc translation...\n", encoding="utf-8")

        def run_translation() -> None:
            try:
                zh_path.write_text(self.translator.translate_github_readme(owner, repo), encoding="utf-8")
            except Exception as exc:  # noqa: BLE001 - keep original README and make failure visible.
                zh_path.write_text(f"# README Chinese translation\n\nTranslation failed: {exc}\n", encoding="utf-8")

        if self.translation_executor:
            self.translation_executor.submit(run_translation)
        else:
            threading.Thread(target=run_translation, daemon=True).start()

    def _write_translation(self, zh_path: Path, original: str) -> None:
        if not self.background_translation:
            zh_path.write_text(self._translate(original), encoding="utf-8")
            return
        zh_path.write_text("# README Chinese translation\n\nTranslation is running and will update this file when finished.\n", encoding="utf-8")

        def run_api_translation() -> None:
            try:
                zh_path.write_text(self._translate(original), encoding="utf-8")
            except Exception as exc:  # noqa: BLE001 - keep original README and make failure visible.
                zh_path.write_text(f"# README Chinese translation\n\nTranslation failed: {exc}\n", encoding="utf-8")

        if self.translation_executor:
            self.translation_executor.submit(run_api_translation)
        else:
            threading.Thread(target=run_api_translation, daemon=True).start()

    def _translate(self, original: str) -> str:
        translate = self.translator.translate
        try:
            parameters = signature(translate).parameters
        except (TypeError, ValueError):
            parameters = {}
        if self.progress_callback and "progress" in parameters:
            return translate(original, progress=self.progress_callback)
        return translate(original)

    def _fetch_remote_readme(self, url: str) -> dict[str, str] | None:
        github = parse_github_url(url)
        if github is None:
            return None
        blob = _parse_github_blob_path(url)
        if blob:
            owner, repo, ref, path = blob
            raw_url = _raw_github_url(owner, repo, ref, path)
            response = requests.get(raw_url, timeout=30)
            if response.ok:
                return {"content": response.text, "source": raw_url, "owner": owner, "repo": repo, "ref": ref, "path": path}
        try:
            if self.github_client:
                payload = self.github_client.get_json(f"/repos/{github.owner}/{github.repo}/readme", timeout=30)
            else:
                response = requests.get(
                    f"https://api.github.com/repos/{github.owner}/{github.repo}/readme",
                    headers={"Accept": "application/vnd.github+json", "User-Agent": "RepoVault/0.1"},
                    timeout=30,
                )
                if not response.ok:
                    return _fetch_raw_readme_candidates(github.owner, github.repo)
                payload = response.json()
        except requests.RequestException:
            return _fetch_raw_readme_candidates(github.owner, github.repo)
        content = base64.b64decode(payload["content"]).decode("utf-8", errors="replace")
        ref = payload.get("download_url", "").split(f"/{github.owner}/{github.repo}/", 1)[-1].split("/", 1)[0] or "HEAD"
        return {
            "content": content,
            "source": payload.get("download_url") or "",
            "owner": github.owner,
            "repo": github.repo,
            "ref": ref,
            "path": payload.get("path") or "README.md",
        }

    def _fetch_remote_zh_readme(self, original: dict[str, str]) -> str | None:
        for href in _markdown_links(original["content"]):
            content = _fetch_relative_raw(original, href)
            if content:
                return content
        base = PurePosixPath(original.get("path") or "README.md").parent
        for candidate in ZH_README_CANDIDATES:
            href = str(base / candidate) if str(base) != "." else candidate
            content = _fetch_relative_raw(original, href)
            if content:
                return content
        return None


def _find_readme(repo_path: Path, source_url: str = "") -> Path | None:
    blob = _parse_github_blob_path(source_url)
    if blob:
        path = repo_path / Path(blob[3])
        if path.exists() and path.suffix.lower() == ".md":
            return path
    for candidate in README_CANDIDATES:
        path = repo_path / candidate
        if path.exists():
            return path
    for path in repo_path.iterdir():
        if path.is_file() and path.name.lower() == "readme.md":
            return path
    return None


def _find_chinese_readme(readme_dir: Path, repo_root: Path) -> Path | None:
    for base in [readme_dir, repo_root]:
        for candidate in ZH_README_CANDIDATES:
            path = base / candidate
            if path.exists():
                return path
    return None


def _find_linked_zh_markdown(markdown: str, readme_dir: Path) -> Path | None:
    for href in _markdown_links(markdown):
        target = (readme_dir / href.split("#", 1)[0]).resolve()
        try:
            target.relative_to(readme_dir.parent.resolve())
        except ValueError:
            continue
        if target.exists() and target.suffix.lower() == ".md":
            return target
    return None


def _markdown_links(markdown: str) -> list[str]:
    tokens = ("中文", "简体", "繁體", "繁体", "chinese", "zh", "cn")
    links: list[str] = []
    for label, href in re.findall(r"\[([^\]]+)\]\(([^)]+)\)", markdown):
        clean_href = href.strip().strip("<>")
        path = clean_href.split("#", 1)[0].split("?", 1)[0]
        if not path.lower().endswith(".md"):
            continue
        haystack = f"{label} {clean_href}".lower()
        if any(token in haystack for token in tokens):
            links.append(clean_href)
    return links


def _is_zh_markdown_name(value: str) -> bool:
    lowered = value.lower()
    return lowered.endswith(".md") and any(token in lowered for token in ["zh", "cn", "chinese", "中文", "简体", "繁體"])


def _looks_chinese(markdown: str) -> bool:
    sample = re.sub(r"```.*?```", "", markdown, flags=re.S)
    chinese = len(re.findall(r"[\u4e00-\u9fff]", sample))
    latin = len(re.findall(r"[A-Za-z]", sample))
    return chinese >= 80 or (chinese > 0 and chinese / max(chinese + latin, 1) > 0.25)


def _parse_github_blob_path(url: str) -> tuple[str, str, str, str] | None:
    parsed = urlparse(url)
    if parsed.netloc.lower() != "github.com":
        return None
    parts = [part for part in parsed.path.split("/") if part]
    if len(parts) >= 5 and parts[2] == "blob":
        return parts[0], parts[1].removesuffix(".git"), parts[3], "/".join(parts[4:])
    return None


def _raw_github_url(owner: str, repo: str, ref: str, path: str) -> str:
    return f"https://raw.githubusercontent.com/{owner}/{repo}/{quote(ref)}/{quote(path)}"


def _fetch_raw_readme_candidates(owner: str, repo: str) -> dict[str, str] | None:
    for ref in ["main", "master", "develop", "dev"]:
        for candidate in README_CANDIDATES:
            raw_url = _raw_github_url(owner, repo, ref, candidate)
            response = requests.get(raw_url, timeout=30)
            if response.ok and not response.text.lstrip().startswith("404: Not Found"):
                return {"content": response.text, "source": raw_url, "owner": owner, "repo": repo, "ref": ref, "path": candidate}
    return None


def _fetch_relative_raw(original: dict[str, str], href: str) -> str | None:
    href = href.split("#", 1)[0]
    if href.startswith("http://") or href.startswith("https://"):
        response = requests.get(href, timeout=30)
        return response.text if response.ok else None
    base = PurePosixPath(original.get("path") or "README.md").parent
    path = str((base / href).as_posix())
    response = requests.get(
        _raw_github_url(original["owner"], original["repo"], original.get("ref") or "HEAD", path),
        timeout=30,
    )
    return response.text if response.ok else None


def _fetch_zdoc_markdown(owner: str, repo: str, timeout: int = 30) -> str | None:
    zdoc_url = f"{ZDOC_BASE_URL}/zh/{quote(owner, safe='')}/{quote(repo, safe='')}"
    response = requests.get(
        zdoc_url,
        headers={"User-Agent": "RepoVault/0.1", "Accept": "text/html"},
        timeout=timeout,
    )
    if not response.ok:
        return None
    markdown = _zdoc_html_to_markdown(response.text)
    if not markdown or not _looks_chinese(markdown):
        return None
    return markdown


def _zdoc_html_to_markdown(html: str) -> str:
    parser = _ZdocMarkdownParser()
    parser.feed(html)
    parser.close()
    return parser.markdown()


class _ZdocMarkdownParser(HTMLParser):
    VOID_TAGS = {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "param", "source", "track", "wbr"}

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.in_body = False
        self.depth = 0
        self.parts: list[str] = []
        self.link_stack: list[str] = []
        self.list_stack: list[str] = []
        self.heading_level = 0
        self.in_pre = False
        self.quote_depth = 0
        self.in_table = False
        self.table_rows: list[list[str]] = []
        self.current_row: list[str] | None = None
        self.current_cell: list[str] | None = None

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attrs_dict = {key: value or "" for key, value in attrs}
        if not self.in_body:
            if tag == "div" and "markdown-body" in attrs_dict.get("class", ""):
                self.in_body = True
                self.depth = 1
            return
        if tag not in self.VOID_TAGS:
            self.depth += 1
        self._start_markdown_tag(tag, attrs_dict)

    def handle_endtag(self, tag: str) -> None:
        if not self.in_body:
            return
        self._end_markdown_tag(tag)
        if tag not in self.VOID_TAGS:
            self.depth -= 1
        if self.depth <= 0:
            self.in_body = False

    def handle_data(self, data: str) -> None:
        if not self.in_body or not data:
            return
        if self.in_pre:
            self._emit(data)
            return
        text = re.sub(r"\s+", " ", data)
        if text:
            self._emit(text)

    def handle_entityref(self, name: str) -> None:
        self.handle_data(f"&{name};")

    def handle_charref(self, name: str) -> None:
        self.handle_data(f"&#{name};")

    def markdown(self) -> str:
        text = "".join(self.parts)
        lines = [line.rstrip() for line in text.splitlines()]
        text = "\n".join(lines).strip()
        text = re.sub(r"\n{3,}", "\n\n", text)
        text = re.sub(r"\n\n(```)", r"\n\1", text)
        return text + "\n" if text else ""

    def _start_markdown_tag(self, tag: str, attrs: dict[str, str]) -> None:
        if self.in_table:
            self._start_table_tag(tag, attrs)
            return
        if tag in {"h1", "h2", "h3", "h4", "h5", "h6"}:
            self.heading_level = int(tag[1])
            self._blank_line()
            self._emit("#" * self.heading_level + " ")
        elif tag == "p":
            self._blank_line()
        elif tag == "br":
            self._emit("\n")
        elif tag == "hr":
            self._blank_line()
            self._emit("---")
            self._blank_line()
        elif tag in {"ul", "ol"}:
            self.list_stack.append(tag)
            self._newline()
        elif tag == "li":
            self._newline()
            indent = "  " * max(len(self.list_stack) - 1, 0)
            marker = "1. " if (self.list_stack[-1:] == ["ol"]) else "- "
            self._emit(indent + marker)
        elif tag == "a":
            self.link_stack.append(attrs.get("href", ""))
            self._emit("[")
        elif tag == "img":
            alt = attrs.get("alt", "").strip()
            src = attrs.get("src", "").strip()
            self._emit(f"![{alt}]({src})" if src else alt)
        elif tag in {"strong", "b"}:
            self._emit("**")
        elif tag in {"em", "i"}:
            self._emit("*")
        elif tag in {"del", "s"}:
            self._emit("~~")
        elif tag == "blockquote":
            self.quote_depth += 1
            self._blank_line()
            self._emit("> ")
        elif tag == "pre":
            self.in_pre = True
            self._blank_line()
            self._emit("```\n")
        elif tag == "code" and not self.in_pre:
            self._emit("`")
        elif tag == "table":
            self.in_table = True
            self.table_rows = []
            self.current_row = None
            self.current_cell = None

    def _end_markdown_tag(self, tag: str) -> None:
        if self.in_table:
            self._end_table_tag(tag)
            return
        if tag in {"h1", "h2", "h3", "h4", "h5", "h6", "p"}:
            self.heading_level = 0
            self._blank_line()
        elif tag in {"ul", "ol"}:
            if self.list_stack:
                self.list_stack.pop()
            self._newline()
        elif tag == "li":
            self._newline()
        elif tag == "a":
            href = self.link_stack.pop() if self.link_stack else ""
            self._emit(f"]({href})" if href else "]")
        elif tag in {"strong", "b"}:
            self._emit("**")
        elif tag in {"em", "i"}:
            self._emit("*")
        elif tag in {"del", "s"}:
            self._emit("~~")
        elif tag == "blockquote":
            self.quote_depth = max(0, self.quote_depth - 1)
            self._blank_line()
        elif tag == "pre":
            self.in_pre = False
            self._emit("\n```")
            self._blank_line()
        elif tag == "code" and not self.in_pre:
            self._emit("`")

    def _start_table_tag(self, tag: str, attrs: dict[str, str]) -> None:
        if tag == "tr":
            self.current_row = []
        elif tag in {"td", "th"}:
            self.current_cell = []
        elif tag == "a":
            self.link_stack.append(attrs.get("href", ""))
            self._emit("[")
        elif tag == "img":
            alt = attrs.get("alt", "").strip()
            src = attrs.get("src", "").strip()
            self._emit(f"![{alt}]({src})" if src else alt)
        elif tag in {"strong", "b"}:
            self._emit("**")
        elif tag in {"em", "i"}:
            self._emit("*")
        elif tag == "code":
            self._emit("`")
        elif tag == "br":
            self._emit("<br>")

    def _end_table_tag(self, tag: str) -> None:
        if tag in {"td", "th"}:
            if self.current_row is not None:
                cell = " ".join("".join(self.current_cell or []).split())
                self.current_row.append(cell.replace("|", "\\|"))
            self.current_cell = None
        elif tag == "tr":
            if self.current_row:
                self.table_rows.append(self.current_row)
            self.current_row = None
        elif tag == "table":
            self.in_table = False
            self._emit_table()
        elif tag == "a":
            href = self.link_stack.pop() if self.link_stack else ""
            self._emit(f"]({href})" if href else "]")
        elif tag in {"strong", "b"}:
            self._emit("**")
        elif tag in {"em", "i"}:
            self._emit("*")
        elif tag == "code":
            self._emit("`")

    def _emit_table(self) -> None:
        if not self.table_rows:
            return
        width = max(len(row) for row in self.table_rows)
        rows = [row + [""] * (width - len(row)) for row in self.table_rows]
        self._blank_line()
        self._emit("| " + " | ".join(rows[0]) + " |\n")
        self._emit("| " + " | ".join(["---"] * width) + " |\n")
        for row in rows[1:]:
            self._emit("| " + " | ".join(row) + " |\n")
        self._blank_line()

    def _emit(self, text: str) -> None:
        if self.current_cell is not None:
            self.current_cell.append(text)
        else:
            self.parts.append(text)

    def _newline(self) -> None:
        if self.current_cell is not None:
            self.current_cell.append(" ")
            return
        if self.parts and not "".join(self.parts[-1:]).endswith("\n"):
            self.parts.append("\n")

    def _blank_line(self) -> None:
        if self.current_cell is not None:
            self.current_cell.append(" ")
            return
        text = "".join(self.parts)
        if not text:
            return
        if text.endswith("\n\n"):
            return
        if text.endswith("\n"):
            self.parts.append("\n")
        else:
            self.parts.append("\n\n")


def _translation_messages(markdown: str) -> list[dict[str, str]]:
    system = (
        "You are a careful technical Markdown translator. Translate README prose into Simplified Chinese. "
        "Preserve Markdown exactly: heading levels, tables, list indentation, blockquotes, badges, image URLs, "
        "links, HTML tags, code blocks, frontmatter keys, and relative paths. Translate natural language only. "
        "Return strict JSON with one string field named markdown."
    )
    user = "Translate this Markdown README to Simplified Chinese while preserving the original formatting:\n\n" + markdown
    return [{"role": "system", "content": system}, {"role": "user", "content": user}]



def _split_markdown(markdown: str, max_chars: int = 12000) -> list[str]:
    if len(markdown) <= max_chars:
        return [markdown]
    chunks: list[str] = []
    current: list[str] = []
    current_len = 0
    for block in re.split(r"(\n(?=##?#+\s))", markdown):
        if len(block) > max_chars:
            if current:
                chunks.append("".join(current).strip())
                current = []
                current_len = 0
            chunks.extend(_split_oversized_markdown_block(block, max_chars))
            continue
        if current_len + len(block) > max_chars and current:
            chunks.append("".join(current).strip())
            current = []
            current_len = 0
        current.append(block)
        current_len += len(block)
    if current:
        chunks.append("".join(current).strip())
    return [chunk for chunk in chunks if chunk]


def _split_oversized_markdown_block(block: str, max_chars: int) -> list[str]:
    chunks: list[str] = []
    current: list[str] = []
    current_len = 0
    for part in re.split(r"(\n\s*\n)", block):
        if len(part) > max_chars:
            if current:
                chunks.append("".join(current).strip())
                current = []
                current_len = 0
            chunks.extend(_split_long_text(part, max_chars))
            continue
        if current_len + len(part) > max_chars and current:
            chunks.append("".join(current).strip())
            current = []
            current_len = 0
        current.append(part)
        current_len += len(part)
    if current:
        chunks.append("".join(current).strip())
    return [chunk for chunk in chunks if chunk]


def _split_long_text(text: str, max_chars: int) -> list[str]:
    chunks: list[str] = []
    current: list[str] = []
    current_len = 0
    for line in text.splitlines(keepends=True):
        if len(line) > max_chars:
            if current:
                chunks.append("".join(current).strip())
                current = []
                current_len = 0
            chunks.extend(line[index : index + max_chars].strip() for index in range(0, len(line), max_chars))
            continue
        if current_len + len(line) > max_chars and current:
            chunks.append("".join(current).strip())
            current = []
            current_len = 0
        current.append(line)
        current_len += len(line)
    if current:
        chunks.append("".join(current).strip())
    return [chunk for chunk in chunks if chunk]
