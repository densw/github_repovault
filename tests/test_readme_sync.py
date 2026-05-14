from pathlib import Path

from app.config import AppSettings
from app.services.classifier import ClassificationResult
from app.services.readme_sync import MarkdownTranslator, ReadmeSyncService
from app.services.vault import VaultWriter


class FakeTranslator:
    def __init__(self):
        self.calls = []

    def translate(self, markdown: str) -> str:
        self.calls.append(markdown)
        return markdown.replace("English title", "中文标题").replace("Keep this table", "保留这个表格")


def test_markdown_translator_uses_local_hymt_model_instead_of_deepseek(tmp_path: Path, monkeypatch):
    settings = AppSettings(project_root=tmp_path)
    settings.translation_provider = "local"
    settings.local_translation_model_repo = "AngelSlim/Hy-MT1.5-1.8B-1.25bit-GGUF"
    settings.local_translation_model_filename = "Hy-MT1.5-1.8B-1.25bit.gguf"
    settings.deepseek_model = "deepseek-v4-pro"
    llama_calls = []
    download_calls = []

    class FakeLlama:
        def __init__(self, **kwargs):
            llama_calls.append(kwargs)

        def create_chat_completion(self, **kwargs):
            prompt = kwargs["messages"][0]["content"]
            assert "保持 Markdown 排版" in prompt
            return {"choices": [{"message": {"content": "# 中文标题\n\n保留 **Markdown**。"}}]}

    def fail_if_deepseek_is_called(*args, **kwargs):
        raise AssertionError("README translation must not call DeepSeek when local translation is enabled")

    def fake_hf_hub_download(**kwargs):
        download_calls.append(kwargs)
        path = Path(kwargs["local_dir"]) / kwargs["filename"]
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"fake gguf")
        return str(path)

    monkeypatch.setattr("app.services.readme_sync._import_llama_cpp", lambda: FakeLlama)
    monkeypatch.setattr("app.services.readme_sync.hf_hub_download", fake_hf_hub_download)
    monkeypatch.setattr("app.services.readme_sync.requests.post", fail_if_deepseek_is_called)

    translated = MarkdownTranslator(settings).translate("# English title\n\nKeep **Markdown**.")

    assert translated == "# 中文标题\n\n保留 **Markdown**。"
    assert download_calls[0]["repo_id"] == "AngelSlim/Hy-MT1.5-1.8B-1.25bit-GGUF"
    assert download_calls[0]["filename"] == "Hy-MT1.5-1.8B-1.25bit.gguf"
    assert Path(llama_calls[0]["model_path"]).name == "Hy-MT1.5-1.8B-1.25bit.gguf"


def test_markdown_translator_uses_modelscope_hymt_model(tmp_path: Path, monkeypatch):
    settings = AppSettings(project_root=tmp_path)
    settings.translation_provider = "modelscope"
    settings.modelscope_translation_model_id = "AngelSlim/Hy-MT1.5-1.8B-1.25bit"
    settings.modelscope_translation_model_revision = "master"
    download_calls = []
    tokenizer_calls = []
    model_calls = []

    class FakeNoGrad:
        def __enter__(self):
            return None

        def __exit__(self, exc_type, exc, traceback):
            return False

    class FakeTorch:
        @staticmethod
        def no_grad():
            return FakeNoGrad()

    class FakeTokenizer:
        @classmethod
        def from_pretrained(cls, model_dir, trust_remote_code=False):
            tokenizer_calls.append({"model_dir": model_dir, "trust_remote_code": trust_remote_code})
            return cls()

        def apply_chat_template(self, messages, tokenize=False, add_generation_prompt=True):
            assert "Simplified Chinese" in messages[0]["content"]
            assert add_generation_prompt is True
            return "CHAT:" + messages[0]["content"]

        def __call__(self, prompt, return_tensors="pt"):
            assert prompt.startswith("CHAT:")
            return {"input_ids": [[101, 102, 103]]}

        def decode(self, output_ids, skip_special_tokens=True):
            return "# 中文标题\n\n保留 **Markdown**。"

    class FakeModel:
        device = None

        @classmethod
        def from_pretrained(cls, model_dir, **kwargs):
            model_calls.append({"model_dir": model_dir, "kwargs": kwargs})
            return cls()

        def eval(self):
            return self

        def generate(self, **kwargs):
            assert kwargs["input_ids"] == [[101, 102, 103]]
            assert kwargs["do_sample"] is False
            return [[101, 102, 103, 201, 202]]

    def fake_snapshot_download(model_id, revision="master"):
        download_calls.append({"model_id": model_id, "revision": revision})
        model_dir = tmp_path / "modelscope" / model_id.replace("/", "-")
        model_dir.mkdir(parents=True)
        return str(model_dir)

    monkeypatch.setattr(
        "app.services.readme_sync._import_modelscope_stack",
        lambda: (fake_snapshot_download, FakeTokenizer, FakeModel, FakeTorch),
    )
    monkeypatch.setattr("app.services.readme_sync.requests.post", lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError("modelscope mode must not call API translation")))

    translated = MarkdownTranslator(settings).translate("# English title\n\nKeep **Markdown**.")

    assert translated == "# 中文标题\n\n保留 **Markdown**。"
    assert download_calls == [{"model_id": "AngelSlim/Hy-MT1.5-1.8B-1.25bit", "revision": "master"}]
    assert tokenizer_calls[0]["trust_remote_code"] is True
    assert model_calls[0]["kwargs"]["device_map"] == "auto"
    assert model_calls[0]["kwargs"]["torch_dtype"] == "auto"


def test_modelscope_translation_reports_chunk_progress_and_caps_tokens(tmp_path: Path, monkeypatch):
    settings = AppSettings(project_root=tmp_path)
    settings.translation_provider = "modelscope"
    settings.local_translation_max_tokens = 4096
    progress = []
    generate_calls = []

    class FakeNoGrad:
        def __enter__(self):
            return None

        def __exit__(self, exc_type, exc, traceback):
            return False

    class FakeTorch:
        @staticmethod
        def no_grad():
            return FakeNoGrad()

    class FakeTokenizer:
        eos_token_id = 9
        pad_token_id = 0

        @classmethod
        def from_pretrained(cls, model_dir, trust_remote_code=False):
            return cls()

        def apply_chat_template(self, messages, tokenize=False, add_generation_prompt=True):
            return messages[0]["content"]

        def __call__(self, prompt, return_tensors="pt"):
            return {"input_ids": [[1, 2, 3]]}

        def decode(self, output_ids, skip_special_tokens=True, clean_up_tokenization_spaces=False):
            return "已翻译"

    class FakeModel:
        device = None

        @classmethod
        def from_pretrained(cls, model_dir, **kwargs):
            return cls()

        def eval(self):
            return self

        def generate(self, **kwargs):
            generate_calls.append(kwargs)
            return [[1, 2, 3, 4]]

    def fake_snapshot_download(model_id, revision="master"):
        model_dir = tmp_path / "model"
        model_dir.mkdir()
        return str(model_dir)

    monkeypatch.setattr(
        "app.services.readme_sync._import_modelscope_stack",
        lambda: (fake_snapshot_download, FakeTokenizer, FakeModel, FakeTorch),
    )

    markdown = "# Title\n\n" + ("Long English paragraph.\n\n" * 130)
    translated = MarkdownTranslator(settings).translate(markdown, progress=progress.append)

    assert translated
    assert len(progress) > 1
    assert progress[0]["chunk"] == 1
    assert progress[-1]["chunk"] == progress[-1]["chunks"]
    assert all(call["max_new_tokens"] < 4096 for call in generate_calls)
    assert all(call["eos_token_id"] == 9 for call in generate_calls)


def classification() -> ClassificationResult:
    return ClassificationResult(
        resource_type="github",
        title="owner/repo",
        summary="A useful repository.",
        category="人工智能",
        subcategory="AI Agent",
        slug="owner-repo",
        tags=["ai"],
        save_reason="Useful.",
        confidence=0.9,
        status="ready",
        classification_source="ai",
    )


def test_local_readme_sync_writes_original_readme_and_translated_copy(tmp_path: Path):
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "README.md").write_text("# English title\n\n| A | B |\n| - | - |\n| Keep this table | yes |\n", encoding="utf-8")
    translator = FakeTranslator()
    service = ReadmeSyncService(VaultWriter(tmp_path / "vault"), translator=translator)

    result = service.sync_from_local_repo(
        {"url": "https://github.com/owner/repo", "updated_at": "2026-05-08T10:00:00+08:00"},
        classification(),
        repo,
    )

    assert result.ok
    assert result.note_path == tmp_path / "vault" / "人工智能" / "AI Agent" / "owner-repo" / "README.md"
    assert result.note_path.read_text(encoding="utf-8").startswith("# English title")
    zh_path = result.note_path.parent / "README_ZH.md"
    assert zh_path.exists()
    assert "| A | B |" in zh_path.read_text(encoding="utf-8")
    assert translator.calls == ["# English title\n\n| A | B |\n| - | - |\n| Keep this table | yes |\n"]


def test_local_readme_sync_prefers_linked_chinese_markdown(tmp_path: Path):
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "README.md").write_text("# Project\n\n[中文 README](docs/README_zh.md)\n", encoding="utf-8")
    (repo / "docs").mkdir()
    (repo / "docs" / "README_zh.md").write_text("# 中文说明\n\n保持 **Markdown**。\n", encoding="utf-8")
    translator = FakeTranslator()
    service = ReadmeSyncService(VaultWriter(tmp_path / "vault"), translator=translator)

    result = service.sync_from_local_repo(
        {"url": "https://github.com/owner/repo", "updated_at": "2026-05-08T10:00:00+08:00"},
        classification(),
        repo,
    )

    assert result.ok
    assert (result.note_path.parent / "README_ZH.md").read_text(encoding="utf-8") == "# 中文说明\n\n保持 **Markdown**。\n"
    assert translator.calls == []


def test_local_readme_sync_uses_chinese_link_text_even_when_filename_is_generic(tmp_path: Path):
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "README.md").write_text("# Project\n\n[简体中文文档](docs/README.md)\n", encoding="utf-8")
    (repo / "docs").mkdir()
    (repo / "docs" / "README.md").write_text("# 中文文档\n\n这是原生中文说明。\n", encoding="utf-8")
    translator = FakeTranslator()
    service = ReadmeSyncService(VaultWriter(tmp_path / "vault"), translator=translator)

    result = service.sync_from_local_repo(
        {"url": "https://github.com/owner/repo", "updated_at": "2026-05-08T10:00:00+08:00"},
        classification(),
        repo,
    )

    assert result.ok
    assert (result.note_path.parent / "README_ZH.md").read_text(encoding="utf-8") == "# 中文文档\n\n这是原生中文说明。\n"
    assert translator.calls == []


def test_remote_readme_sync_uses_blob_path_and_translates_when_no_chinese(tmp_path: Path, monkeypatch):
    translator = FakeTranslator()
    service = ReadmeSyncService(VaultWriter(tmp_path / "vault"), translator=translator)
    requested = []

    class FakeResponse:
        def __init__(self, ok: bool, text: str = ""):
            self.ok = ok
            self.text = text

    def fake_get(url, timeout=30, headers=None):
        requested.append(url)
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
    assert requested[0] == "https://raw.githubusercontent.com/VoltAgent/awesome-design-md/main/README.md"
    assert result.note_path.read_text(encoding="utf-8") == "# English title\n\nKeep this table\n"
    assert (result.note_path.parent / "README_ZH.md").read_text(encoding="utf-8") == "# 中文标题\n\n保留这个表格\n"


def test_remote_readme_sync_falls_back_to_raw_readme_when_github_api_is_limited(tmp_path: Path, monkeypatch):
    service = ReadmeSyncService(VaultWriter(tmp_path / "vault"), translator=None)
    requested = []

    class FakeResponse:
        def __init__(self, ok: bool, text: str = "", json_payload=None):
            self.ok = ok
            self.text = text
            self._json_payload = json_payload or {}

        def json(self):
            return self._json_payload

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
