from pathlib import Path

from app.config import AppSettings
from app.services.classifier import ClassificationResult
from app.services.readme_sync import MarkdownTranslator, ReadmeSyncService, _zdoc_html_to_markdown
from app.services.vault import VaultWriter


class FakeTranslator:
    def __init__(self):
        self.calls = []

    def translate(self, markdown: str) -> str:
        self.calls.append(markdown)
        return markdown.replace("English title", "\u4e2d\u6587\u6807\u9898").replace(
            "Keep this table",
            "\u4fdd\u7559\u8fd9\u4e2a\u8868\u683c",
        )


class FakeResponse:
    def __init__(self, ok: bool, text: str = "", json_payload=None):
        self.ok = ok
        self.text = text
        self._json_payload = json_payload or {}

    def json(self):
        return self._json_payload

    def raise_for_status(self):
        if not self.ok:
            raise RuntimeError(self.text or "request failed")


def classification() -> ClassificationResult:
    return ClassificationResult(
        resource_type="github",
        title="owner/repo",
        summary="A useful repository.",
        category="\u4eba\u5de5\u667a\u80fd",
        subcategory="AI Agent",
        slug="owner-repo",
        tags=["ai"],
        save_reason="Useful.",
        confidence=0.9,
        status="ready",
        classification_source="ai",
    )


def zdoc_page(body: str) -> str:
    return f"""
    <html>
      <body>
        <main>
          <div class="not-markdown">ignore me</div>
          <div class="markdown-body !bg-[--bg-main]">{body}</div>
        </main>
      </body>
    </html>
    """


def test_zdoc_html_parser_converts_markdown_body():
    html = zdoc_page(
        """
        <h1>\u4e2d\u6587\u6807\u9898</h1>
        <p>\u4e00\u6bb5 <strong>\u91cd\u70b9</strong> \u548c <a href="https://example.com">\u94fe\u63a5</a>\u3002</p>
        <ul><li>\u7b2c\u4e00\u9879</li><li><code>pip install</code></li></ul>
        <table><thead><tr><th>\u5217 A</th><th>\u5217 B</th></tr></thead><tbody><tr><td>\u503c</td><td>\u8bf4\u660e</td></tr></tbody></table>
        """
    )

    markdown = _zdoc_html_to_markdown(html)

    assert "# \u4e2d\u6587\u6807\u9898" in markdown
    assert "**\u91cd\u70b9**" in markdown
    assert "[\u94fe\u63a5](https://example.com)" in markdown
    assert "- \u7b2c\u4e00\u9879" in markdown
    assert "`pip install`" in markdown
    assert "| \u5217 A | \u5217 B |" in markdown
    assert "ignore me" not in markdown


def test_markdown_translator_uses_zdoc_repository_page(tmp_path: Path, monkeypatch):
    settings = AppSettings(project_root=tmp_path)
    settings.translation_provider = "zdoc"
    requested = []

    def fake_get(url, headers=None, timeout=30):
        requested.append(url)
        assert url == "https://www.zdoc.app/zh/ruvnet/RuView"
        return FakeResponse(True, zdoc_page("<h1>\u4e2d\u6587 README</h1><p>\u5df2\u540c\u6b65\u7ffb\u8bd1\u3002</p>"))

    monkeypatch.setattr("app.services.readme_sync.requests.get", fake_get)

    translated = MarkdownTranslator(settings).translate_github_readme("ruvnet", "RuView")

    assert requested == ["https://www.zdoc.app/zh/ruvnet/RuView"]
    assert translated.startswith("# \u4e2d\u6587 README")
    assert "\u5df2\u540c\u6b65\u7ffb\u8bd1" in translated


def test_markdown_translator_api_mode_uses_deepseek(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("DEEPSEEK_API_KEY", "secret")
    settings = AppSettings(project_root=tmp_path)
    settings.translation_provider = "api"
    settings.provider = "deepseek"
    posted = []

    def fake_post(url, headers=None, json=None, timeout=30):
        posted.append({"url": url, "json": json})
        return FakeResponse(True, json_payload={"choices": [{"message": {"content": '{"markdown":"# \u4e2d\u6587"}'}}]})

    monkeypatch.setattr("app.services.readme_sync.requests.post", fake_post)

    translated = MarkdownTranslator(settings).translate("# English")

    assert translated == "# \u4e2d\u6587"
    assert posted[0]["url"] == "https://api.deepseek.com/chat/completions"
    assert posted[0]["json"]["response_format"] == {"type": "json_object"}


def test_local_readme_sync_writes_original_readme_and_zdoc_copy(tmp_path: Path, monkeypatch):
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "README.md").write_text("# English title\n\n| A | B |\n| - | - |\n| Keep this table | yes |\n", encoding="utf-8")
    settings = AppSettings(project_root=tmp_path)
    settings.translation_provider = "zdoc"
    service = ReadmeSyncService(VaultWriter(tmp_path / "vault"), translator=MarkdownTranslator(settings))

    monkeypatch.setattr(
        "app.services.readme_sync.requests.get",
        lambda url, **kwargs: FakeResponse(True, zdoc_page("<h1>\u4e2d\u6587\u6807\u9898</h1><p>\u4fdd\u7559\u8fd9\u4e2a\u8868\u683c\u3002</p>"))
        if url == "https://www.zdoc.app/zh/owner/repo"
        else FakeResponse(False),
    )

    result = service.sync_from_local_repo(
        {"url": "https://github.com/owner/repo", "updated_at": "2026-05-08T10:00:00+08:00"},
        classification(),
        repo,
    )

    assert result.ok
    assert result.note_path == tmp_path / "vault" / "\u4eba\u5de5\u667a\u80fd" / "AI Agent" / "owner-repo" / "README.md"
    assert result.note_path.read_text(encoding="utf-8").startswith("# English title")
    zh_text = (result.note_path.parent / "README_ZH.md").read_text(encoding="utf-8")
    assert "# \u4e2d\u6587\u6807\u9898" in zh_text
    assert "\u4fdd\u7559\u8fd9\u4e2a\u8868\u683c" in zh_text


def test_local_readme_sync_prefers_linked_chinese_markdown(tmp_path: Path):
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "README.md").write_text("# Project\n\n[\u4e2d\u6587 README](docs/README_zh.md)\n", encoding="utf-8")
    (repo / "docs").mkdir()
    (repo / "docs" / "README_zh.md").write_text("# \u4e2d\u6587\u8bf4\u660e\n\n\u4fdd\u6301 **Markdown**\u3002\n", encoding="utf-8")
    translator = FakeTranslator()
    service = ReadmeSyncService(VaultWriter(tmp_path / "vault"), translator=translator)

    result = service.sync_from_local_repo(
        {"url": "https://github.com/owner/repo", "updated_at": "2026-05-08T10:00:00+08:00"},
        classification(),
        repo,
    )

    assert result.ok
    assert (result.note_path.parent / "README_ZH.md").read_text(encoding="utf-8") == "# \u4e2d\u6587\u8bf4\u660e\n\n\u4fdd\u6301 **Markdown**\u3002\n"
    assert translator.calls == []


def test_local_readme_sync_uses_chinese_link_text_even_when_filename_is_generic(tmp_path: Path):
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "README.md").write_text("# Project\n\n[\u7b80\u4f53\u4e2d\u6587\u6587\u6863](docs/README.md)\n", encoding="utf-8")
    (repo / "docs").mkdir()
    (repo / "docs" / "README.md").write_text("# \u4e2d\u6587\u6587\u6863\n\n\u8fd9\u662f\u539f\u751f\u4e2d\u6587\u8bf4\u660e\u3002\n", encoding="utf-8")
    translator = FakeTranslator()
    service = ReadmeSyncService(VaultWriter(tmp_path / "vault"), translator=translator)

    result = service.sync_from_local_repo(
        {"url": "https://github.com/owner/repo", "updated_at": "2026-05-08T10:00:00+08:00"},
        classification(),
        repo,
    )

    assert result.ok
    assert (result.note_path.parent / "README_ZH.md").read_text(encoding="utf-8") == "# \u4e2d\u6587\u6587\u6863\n\n\u8fd9\u662f\u539f\u751f\u4e2d\u6587\u8bf4\u660e\u3002\n"
    assert translator.calls == []


def test_remote_readme_sync_uses_blob_path_and_zdoc_when_no_chinese(tmp_path: Path, monkeypatch):
    settings = AppSettings(project_root=tmp_path)
    settings.translation_provider = "zdoc"
    service = ReadmeSyncService(VaultWriter(tmp_path / "vault"), translator=MarkdownTranslator(settings))
    requested = []

    def fake_get(url, timeout=30, headers=None):
        requested.append(url)
        if url == "https://raw.githubusercontent.com/VoltAgent/awesome-design-md/main/README.md":
            return FakeResponse(True, "# English title\n\nKeep this table\n")
        if url == "https://www.zdoc.app/zh/VoltAgent/awesome-design-md":
            return FakeResponse(True, zdoc_page("<h1>\u4e2d\u6587\u6807\u9898</h1><p>\u4fdd\u7559\u8fd9\u4e2a\u8868\u683c</p>"))
        return FakeResponse(False)

    monkeypatch.setattr("app.services.readme_sync.requests.get", fake_get)

    result = service.sync_from_remote(
        {
            "url": "https://github.com/VoltAgent/awesome-design-md/blob/main/README.md",
            "updated_at": "2026-05-08T10:00:00+08:00",
        },
        classification(),
    )

    assert result.ok
    assert requested[0] == "https://raw.githubusercontent.com/VoltAgent/awesome-design-md/main/README.md"
    assert "https://www.zdoc.app/zh/VoltAgent/awesome-design-md" in requested
    assert result.note_path.read_text(encoding="utf-8") == "# English title\n\nKeep this table\n"
    assert (result.note_path.parent / "README_ZH.md").read_text(encoding="utf-8").startswith("# \u4e2d\u6587\u6807\u9898")


def test_remote_readme_sync_falls_back_to_api_translator_when_zdoc_is_not_configured(tmp_path: Path, monkeypatch):
    translator = FakeTranslator()
    service = ReadmeSyncService(VaultWriter(tmp_path / "vault"), translator=translator)

    def fake_get(url, timeout=30, headers=None):
        if url == "https://raw.githubusercontent.com/VoltAgent/awesome-design-md/main/README.md":
            return FakeResponse(True, "# English title\n\nKeep this table\n")
        return FakeResponse(False)

    monkeypatch.setattr("app.services.readme_sync.requests.get", fake_get)

    result = service.sync_from_remote(
        {
            "url": "https://github.com/VoltAgent/awesome-design-md/blob/main/README.md",
            "updated_at": "2026-05-08T10:00:00+08:00",
        },
        classification(),
    )

    assert result.ok
    assert (result.note_path.parent / "README_ZH.md").read_text(encoding="utf-8") == "# \u4e2d\u6587\u6807\u9898\n\n\u4fdd\u7559\u8fd9\u4e2a\u8868\u683c\n"


def test_remote_readme_sync_falls_back_to_raw_readme_when_github_api_is_limited(tmp_path: Path, monkeypatch):
    service = ReadmeSyncService(VaultWriter(tmp_path / "vault"), translator=None)
    requested = []

    def fake_get(url, timeout=30, headers=None):
        requested.append(url)
        if url == "https://api.github.com/repos/acme/tool/readme":
            return FakeResponse(False, "rate limited")
        if url == "https://raw.githubusercontent.com/acme/tool/main/README.md":
            return FakeResponse(True, "# Native README\n")
        return FakeResponse(False, "404: Not Found")

    monkeypatch.setattr("app.services.readme_sync.requests.get", fake_get)

    result = service.sync_from_remote(
        {"url": "https://github.com/acme/tool", "updated_at": "2026-05-08T10:00:00+08:00"},
        classification(),
    )

    assert result.ok
    assert result.note_path.read_text(encoding="utf-8") == "# Native README\n"
    assert "https://api.github.com/repos/acme/tool/readme" in requested
    assert "https://raw.githubusercontent.com/acme/tool/main/README.md" in requested
