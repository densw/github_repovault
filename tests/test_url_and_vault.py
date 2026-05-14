from pathlib import Path

import pytest

from app.config import AppSettings
from app.services.classifier import ClassificationError, ClassificationResult, LLMClassifier, OfflineClassifier, validate_classification
from app.services.url_tools import normalize_url, parse_github_url, safe_slug
from app.services.vault import VaultWriter


def test_normalize_url_deduplicates_trailing_slash_and_fragments():
    assert normalize_url(" https://github.com/acme/tool/#readme ") == "https://github.com/acme/tool"


def test_parse_github_url_extracts_repo_identity():
    info = parse_github_url("https://github.com/acme/tool/tree/main/examples")

    assert info is not None
    assert info.owner == "acme"
    assert info.repo == "tool"
    assert info.repo_url == "https://github.com/acme/tool"
    assert info.clone_url == "https://github.com/acme/tool.git"
    assert info.slug == "acme-tool"


def test_safe_slug_removes_path_control_characters():
    assert safe_slug("../Cool Repo!!") == "cool-repo"
    assert "/" not in safe_slug("a/b")
    assert "\\" not in safe_slug("a\\b")


def test_validate_classification_requires_schema_and_safe_slug():
    raw = {
        "type": "github",
        "title": "Cool Repo",
        "summary": "A useful repo",
        "category": "AI 工具",
        "subcategory": "Agent 框架",
        "slug": "../Cool Repo!!",
        "tags": ["agent", "llm"],
        "save_reason": "Worth saving",
        "confidence": 0.75,
    }

    result = validate_classification(raw)

    assert result.resource_type == "github"
    assert result.slug == "cool-repo"
    assert result.tags == ["agent", "llm"]
    assert result.confidence == 0.75


def test_strict_validation_rejects_placeholder_llm_output():
    raw = {
        "type": "github",
        "title": "Untitled",
        "summary": "",
        "category": "00-Inbox",
        "subcategory": "待整理",
        "slug": "item",
        "tags": [],
        "save_reason": "待补充保存理由",
        "confidence": 0,
    }

    try:
        validate_classification(raw, strict=True, min_confidence=0.55)
    except ClassificationError as exc:
        assert "title" in str(exc)
        assert "confidence" in str(exc)
    else:
        raise AssertionError("strict validation should reject placeholder output")


def test_deepseek_classifier_uses_better_model_prompt_and_retries_bad_json(monkeypatch):
    monkeypatch.setenv("DEEPSEEK_API_KEY", "test-key")
    settings = AppSettings(project_root=Path("."))
    settings.provider = "deepseek"
    settings.deepseek_model = "deepseek-v4-pro"
    calls = []

    class FakeResponse:
        def __init__(self, payload):
            self.payload = payload

        def raise_for_status(self):
            return None

        def json(self):
            return self.payload

    def fake_post(url, headers, json, timeout):
        calls.append(json)
        if len(calls) == 1:
            content = '{"type":"github","title":"Untitled","summary":"","category":"00-Inbox","subcategory":"待整理","slug":"item","tags":[],"save_reason":"待补充保存理由","confidence":0}'
        else:
            content = '{"type":"github","title":"HKUDS/nanobot","summary":"一个超轻量个人 AI Agent 项目，适合研究本地 agent 工作流。","category":"人工智能","subcategory":"AI Agent","slug":"hkuds-nanobot","tags":["ai-agent","llm","open-source"],"save_reason":"可作为个人 AI Agent 架构和本地工作流设计的参考。","confidence":0.86}'
        return FakeResponse({"choices": [{"finish_reason": "stop", "message": {"content": content}}]})

    monkeypatch.setattr("app.services.classifier.requests.post", fake_post)

    result = LLMClassifier(settings).classify(
        {
            "url": "https://github.com/HKUDS/nanobot",
            "resource_type": "github",
            "title": "HKUDS/nanobot",
            "description": "nanobot: The Ultra-Lightweight Personal AI Agent",
            "topics": ["ai", "ai-agent", "llm"],
        }
    )

    assert result.title == "HKUDS/nanobot"
    assert result.confidence == 0.86
    assert result.classification_source == "ai"
    assert result.classification_provider == "deepseek"
    assert result.classification_model == "deepseek-v4-pro"
    assert result.classification_attempts == 2
    assert result.classification_errors
    assert len(calls) == 2
    assert calls[0]["model"] == "deepseek-v4-pro"
    assert calls[0]["response_format"] == {"type": "json_object"}
    assert calls[0]["max_tokens"] >= 2000
    assert "JSON" in calls[0]["messages"][0]["content"]
    assert "上一次分类失败" in calls[1]["messages"][1]["content"]


def test_offline_classifier_falls_back_to_inbox():
    classifier = OfflineClassifier()

    result = classifier.classify(
        {
            "url": "https://example.com/post",
            "title": "Interesting Post",
            "description": "A short description",
            "resource_type": "article",
        }
    )

    assert result.category == "00-Inbox"
    assert result.subcategory == "待整理"
    assert result.status == "needs_review"


def test_vault_writer_creates_idempotent_obsidian_note(tmp_path: Path):
    writer = VaultWriter(tmp_path / "vault")
    classification = ClassificationResult(
        resource_type="github",
        title="Cool Agent",
        summary="A practical agent framework.",
        category="AI 工具",
        subcategory="Agent 框架",
        slug="cool-agent",
        tags=["agent", "llm"],
        save_reason="Useful reference for local agent tooling.",
        confidence=0.9,
        status="ready",
    )
    record = {
        "url": "https://github.com/acme/cool-agent",
        "repo_path": str(tmp_path / "repos" / "cool-agent"),
        "created_at": "2026-05-08T10:00:00+08:00",
        "updated_at": "2026-05-08T10:00:00+08:00",
    }

    first_path = writer.write_resource(record, classification)
    second_path = writer.write_resource(record, classification)

    assert first_path == second_path
    assert first_path == tmp_path / "vault" / "AI 工具" / "Agent 框架" / "cool-agent" / "README.md"
    content = first_path.read_text(encoding="utf-8")
    assert content.count("---") == 2
    assert "title: Cool Agent" in content
    assert "url: https://github.com/acme/cool-agent" in content
    assert "## 为什么值得保存" in content
    assert (tmp_path / "vault" / "_Index.md").exists()


def test_vault_writer_keeps_full_note_when_repo_path_is_empty(tmp_path: Path):
    writer = VaultWriter(tmp_path / "vault")
    classification = ClassificationResult(
        resource_type="article",
        title="Useful Article",
        summary="A practical article.",
        category="编程",
        subcategory="Python",
        slug="useful-article",
        tags=["python"],
        save_reason="Good explanation.",
        confidence=0.8,
        status="ready",
    )

    note_path = writer.write_resource(
        {
            "url": "https://example.com/article",
            "repo_path": "",
            "created_at": "2026-05-08T10:00:00+08:00",
            "updated_at": "2026-05-08T10:00:00+08:00",
        },
        classification,
    )

    content = note_path.read_text(encoding="utf-8")
    assert content.startswith("---\n")
    assert "# Useful Article" in content
    assert "## 安装 / 使用" in content
    assert "- 待补充。" in content
