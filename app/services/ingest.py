from __future__ import annotations

from typing import Any

from app.config import AppSettings
from app.database import KnowledgeStore
from app.services.classifier import ClassificationResult, OfflineClassifier
from app.services.metadata import MetadataFetcher
from app.services.url_tools import parse_github_url, safe_slug
from app.services.vault import VaultWriter


class IngestService:
    def __init__(
        self,
        settings: AppSettings,
        store: KnowledgeStore,
        vault_writer: VaultWriter,
        classifier: Any,
        metadata_fetcher: MetadataFetcher,
        readme_syncer: Any | None = None,
    ):
        self.settings = settings
        self.store = store
        self.vault_writer = vault_writer
        self.classifier = classifier
        self.metadata_fetcher = metadata_fetcher
        self.readme_syncer = readme_syncer

    def ingest_url(self, url: str) -> dict[str, Any]:
        item = self.store.upsert_url(url)
        metadata = self.metadata_fetcher.fetch(item["url"])
        github = parse_github_url(item["url"])
        if github:
            metadata.update(
                {
                    "resource_type": "github",
                    "repo_url": github.repo_url,
                    "clone_url": github.clone_url,
                    "suggested_slug": github.slug,
                }
            )
        error = ""
        try:
            classification = self.classifier.classify(metadata)
        except Exception as exc:  # noqa: BLE001 - ingestion must degrade to Inbox.
            error = str(exc)
            classification = OfflineClassifier().classify(metadata)
        classification = repair_low_quality_classification(metadata, classification)
        if github and classification.resource_type not in {"github", "tool"}:
            classification.resource_type = "github"
        if github and classification.slug == "item":
            classification.slug = github.slug
        repo_path = str(self.settings.repos_root / classification.slug) if github else ""
        record = {**item, **metadata, "repo_path": repo_path}
        readme_result = None
        if github and self.readme_syncer:
            readme_result = self.readme_syncer.sync_from_remote(record, classification)
        if readme_result and readme_result.ok:
            note_path = readme_result.note_path
        else:
            note_path = self.vault_writer.write_resource(record, classification)
            if readme_result and readme_result.error:
                error = f"{error}; {readme_result.error}".strip("; ")
        return self.store.save_classification(
            item["id"],
            metadata,
            classification,
            note_path,
            repo_url=github.repo_url if github else "",
            clone_url=github.clone_url if github else "",
            repo_path=repo_path,
            error=error,
        )


def repair_low_quality_classification(
    metadata: dict[str, Any],
    classification: ClassificationResult,
) -> ClassificationResult:
    before = _classification_fingerprint(classification)
    title = str(metadata.get("title") or "").strip()
    description = str(metadata.get("description") or metadata.get("summary") or "").strip()
    topics = [str(topic).strip() for topic in metadata.get("topics", []) if str(topic).strip()]

    if _is_placeholder(classification.title) and title:
        classification.title = title
    if not classification.summary.strip() and description:
        classification.summary = description
    if classification.slug in {"", "item", "untitled"}:
        classification.slug = str(metadata.get("suggested_slug") or safe_slug(classification.title or metadata.get("url", "")))
    if not classification.tags:
        tags = topics[:12]
        language = str(metadata.get("language") or "").strip()
        if language and language.lower() not in {tag.lower() for tag in tags}:
            tags.append(language)
        classification.tags = tags or [classification.resource_type]
    if _is_placeholder_reason(classification.save_reason):
        classification.save_reason = "从资源元信息自动补全，后续可继续补充个人使用笔记。"
    if metadata.get("resource_type") and classification.resource_type in {"", "other"}:
        classification.resource_type = str(metadata["resource_type"])

    if classification.category == "00-Inbox" and _looks_like_ai_agent(metadata):
        classification.category = "AI 工具"
        classification.subcategory = "Agent 框架"
        classification.status = "ready"
        classification.confidence = max(classification.confidence, 0.35)
    if classification.category != "00-Inbox":
        classification.confidence = max(classification.confidence, 0.35)
    if _classification_fingerprint(classification) != before:
        classification.classification_source = _repaired_source(classification.classification_source)
        errors = list(classification.classification_errors or [])
        errors.append("rule repaired low-quality or incomplete classification")
        classification.classification_errors = errors
    return classification


def _classification_fingerprint(classification: ClassificationResult) -> tuple[Any, ...]:
    return (
        classification.resource_type,
        classification.title,
        classification.summary,
        classification.category,
        classification.subcategory,
        classification.slug,
        tuple(classification.tags),
        classification.save_reason,
        classification.confidence,
        classification.status,
    )


def _repaired_source(source: str) -> str:
    if source == "ai":
        return "ai+rule"
    if source == "offline":
        return "offline+rule"
    return "rule"


def _is_placeholder(value: str) -> bool:
    return value.strip().lower() in {"", "untitled", "unknown", "none", "null", "无标题", "未知"}


def _is_placeholder_reason(value: str) -> bool:
    return value.strip().lower() in {"", "待补充", "待补充保存理由", "none", "null"}


def _looks_like_ai_agent(metadata: dict[str, Any]) -> bool:
    haystack = " ".join(
        [
            str(metadata.get("title") or ""),
            str(metadata.get("description") or ""),
            str(metadata.get("language") or ""),
            " ".join(str(topic) for topic in metadata.get("topics", [])),
        ]
    ).lower()
    return ("agent" in haystack and any(token in haystack for token in ["ai", "llm", "openai", "chatgpt", "claude"]))


def classification_from_item(item: dict[str, Any]) -> ClassificationResult:
    return ClassificationResult(
        resource_type=item.get("resource_type") or "other",
        title=item.get("title") or "Untitled",
        summary=item.get("summary") or "",
        category=item.get("category") or "00-Inbox",
        subcategory=item.get("subcategory") or "待整理",
        slug=item.get("slug") or "item",
        tags=item.get("tags") or [],
        save_reason=item.get("save_reason") or "",
        confidence=float(item.get("confidence") or 0),
        status=item.get("status") or "ready",
    )
