from __future__ import annotations

import json
from dataclasses import asdict, dataclass
from typing import Any

import requests

from app.config import AppSettings
from app.services.url_tools import infer_resource_type, parse_github_url, safe_slug


CLASSIFICATION_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": [
        "type",
        "title",
        "summary",
        "category",
        "subcategory",
        "slug",
        "tags",
        "save_reason",
        "confidence",
    ],
    "properties": {
        "type": {"type": "string", "enum": ["github", "article", "video", "tool", "paper", "other"]},
        "title": {"type": "string"},
        "summary": {"type": "string"},
        "category": {"type": "string"},
        "subcategory": {"type": "string"},
        "slug": {"type": "string"},
        "tags": {"type": "array", "items": {"type": "string"}},
        "save_reason": {"type": "string"},
        "confidence": {"type": "number", "minimum": 0, "maximum": 1},
    },
}


class ClassificationError(ValueError):
    """Raised when model output cannot be trusted as a classification."""


@dataclass
class ClassificationResult:
    resource_type: str
    title: str
    summary: str
    category: str
    subcategory: str
    slug: str
    tags: list[str]
    save_reason: str
    confidence: float
    status: str = "ready"
    classification_source: str = ""
    classification_provider: str = ""
    classification_model: str = ""
    classification_attempts: int = 0
    classification_errors: list[str] | None = None

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["type"] = data.pop("resource_type")
        return data


def validate_classification(
    raw: dict[str, Any],
    *,
    strict: bool = False,
    min_confidence: float = 0.0,
) -> ClassificationResult:
    resource_type = str(raw.get("type") or raw.get("resource_type") or "other").strip().lower()
    title = str(raw.get("title") or "Untitled").strip()
    summary = str(raw.get("summary") or "").strip()
    category = str(raw.get("category") or "00-Inbox").strip()
    subcategory = str(raw.get("subcategory") or "待整理").strip()
    tags_raw = raw.get("tags") or []
    if isinstance(tags_raw, str):
        tags = [tag.strip() for tag in tags_raw.split(",") if tag.strip()]
    else:
        tags = [str(tag).strip() for tag in tags_raw if str(tag).strip()]
    confidence = float(raw.get("confidence") or 0)
    confidence = max(0.0, min(1.0, confidence))
    status = str(raw.get("status") or "ready").strip() or "ready"
    if category == "00-Inbox":
        status = "needs_review"
    result = ClassificationResult(
        resource_type=resource_type,
        title=title,
        summary=summary,
        category=category,
        subcategory=subcategory,
        slug=safe_slug(str(raw.get("slug") or title)),
        tags=tags[:12],
        save_reason=str(raw.get("save_reason") or "待补充保存理由").strip(),
        confidence=confidence,
        status=status,
    )
    if strict:
        _validate_quality(result, min_confidence)
    return result


def _validate_quality(result: ClassificationResult, min_confidence: float) -> None:
    errors: list[str] = []
    if result.resource_type not in {"github", "article", "video", "tool", "paper", "other"}:
        errors.append("type is invalid")
    if _is_placeholder(result.title):
        errors.append("title is placeholder")
    if len(result.summary) < 12:
        errors.append("summary is too short")
    if result.category in {"", "00-Inbox", "待整理"}:
        errors.append("category is not classified")
    if result.subcategory in {"", "00-Inbox", "待整理"}:
        errors.append("subcategory is not classified")
    if result.slug in {"", "item", "untitled"}:
        errors.append("slug is placeholder")
    if not result.tags:
        errors.append("tags are empty")
    if _is_placeholder_reason(result.save_reason):
        errors.append("save_reason is placeholder")
    if result.confidence < min_confidence:
        errors.append(f"confidence {result.confidence:.2f} is below {min_confidence:.2f}")
    if errors:
        raise ClassificationError("; ".join(errors))


def _is_placeholder(value: str) -> bool:
    return value.strip().lower() in {"", "untitled", "unknown", "none", "null", "无标题", "未知"}


def _is_placeholder_reason(value: str) -> bool:
    return value.strip().lower() in {"", "待补充", "待补充保存理由", "none", "null"}


class OfflineClassifier:
    def classify(self, metadata: dict[str, Any]) -> ClassificationResult:
        url = metadata.get("url", "")
        github = parse_github_url(url)
        title = metadata.get("title") or (f"{github.owner}/{github.repo}" if github else url) or "Untitled"
        description = metadata.get("description") or metadata.get("summary") or "离线模式保存，等待人工整理。"
        slug = github.slug if github else safe_slug(title or url)
        return ClassificationResult(
            resource_type=metadata.get("resource_type") or infer_resource_type(url),
            title=str(title),
            summary=str(description),
            category="00-Inbox",
            subcategory="待整理",
            slug=slug,
            tags=[metadata.get("resource_type") or infer_resource_type(url)],
            save_reason="未配置可用的大模型 API key，已先保存到 Inbox。",
            confidence=0.0,
            status="needs_review",
            classification_source="offline",
            classification_attempts=0,
            classification_errors=[],
        )


class LLMClassifier:
    def __init__(self, settings: AppSettings):
        self.settings = settings

    def classify(self, metadata: dict[str, Any]) -> ClassificationResult:
        provider = self.settings.effective_provider
        if provider == "offline":
            return OfflineClassifier().classify(metadata)
        errors: list[str] = []
        attempts = max(1, min(int(self.settings.classification_max_attempts), 5))
        for attempt_index in range(attempts):
            try:
                if provider == "deepseek":
                    raw = self._classify_deepseek(metadata, errors)
                elif provider == "openai":
                    raw = self._classify_openai(metadata, errors)
                else:
                    return OfflineClassifier().classify(metadata)
                result = validate_classification(
                    raw,
                    strict=True,
                    min_confidence=float(self.settings.classification_min_confidence),
                )
                result.classification_source = "ai"
                result.classification_provider = provider
                result.classification_model = self._model_name(provider)
                result.classification_attempts = attempt_index + 1
                result.classification_errors = list(errors)
                return result
            except Exception as exc:  # noqa: BLE001 - retry provider, parse, and quality failures.
                errors.append(str(exc))
        raise ClassificationError("model classification failed after retries: " + " | ".join(errors[-3:]))

    def _model_name(self, provider: str) -> str:
        if provider == "deepseek":
            return self.settings.deepseek_model
        if provider == "openai":
            return self.settings.openai_model
        return ""

    def _messages(self, metadata: dict[str, Any], previous_errors: list[str] | None = None) -> list[dict[str, str]]:
        system = """你是一个严谨的个人知识库分类专家，负责把 GitHub 开源项目、技术文章、视频、论文和工具链接整理成 Obsidian 三层目录。

目标：
- 输出一个可信、可直接落盘的 JSON 分类结果。
- 分类用于本地知识库路径：大类 / 小分类 / 具体项目目录。
- 优先保留资源的真实标题、主题、用途和技术栈，不要编造不存在的信息。

分类原则：
- 大类使用简洁中文，适合作为长期知识库一级目录，例如：人工智能、开发工具、后端工程、前端工程、数据工程、系统架构、产品设计、论文研究、视频教程、效率工具。
- 小分类使用更具体的中文或常见技术名，例如：AI Agent、LLM 应用、CLI 工具、Python 库、数据库、可观测性、RAG、自动化测试。
- GitHub 项目标题优先使用 owner/repo；文章和视频使用页面标题。
- summary 用中文写 1-2 句，说明这个资源是什么、解决什么问题、为什么值得稍后阅读。
- save_reason 用中文写具体保存理由，不要写“待补充”“值得保存”这种空话。
- tags 使用 3-8 个短标签，优先来自 topics、语言、框架、领域，不要重复。
- confidence 表示你对分类是否准确的置信度。明确资源必须 >= 0.55；只有信息不足才低于 0.55。
- slug 必须是英文小写、数字和连字符；GitHub 项目优先 owner-repo。

严禁：
- 不要输出 00-Inbox，除非元信息完全无法判断。
- 不要输出 Untitled、未知、待整理、待补充保存理由。
- 不要把 confidence 写成 0，除非你真的完全无法分类。
- 不要输出 Markdown、解释文字或代码块。

必须只输出 JSON。JSON 结构示例：
{
  "type": "github",
  "title": "owner/repo",
  "summary": "这是一个用于构建本地 AI Agent 工作流的开源项目，适合研究工具调用、任务编排和个人自动化。",
  "category": "人工智能",
  "subcategory": "AI Agent",
  "slug": "owner-repo",
  "tags": ["ai-agent", "llm", "python", "open-source"],
  "save_reason": "该项目能作为个人 AI Agent 架构设计和本地自动化工具链的参考。",
  "confidence": 0.86
}"""
        user_parts = [
            "请根据下面的资源元信息输出分类 JSON。",
            "如果元信息中有 GitHub topics、language、description，请优先参考它们。",
            json.dumps(metadata, ensure_ascii=False, indent=2),
        ]
        if previous_errors:
            user_parts.append(
                "上一次分类失败，原因如下。请修正这些问题后重新输出完整 JSON：\n"
                + "\n".join(f"- {error}" for error in previous_errors[-3:])
            )
        user = "\n\n".join(user_parts)
        return [{"role": "system", "content": system}, {"role": "user", "content": user}]

    def _classify_deepseek(self, metadata: dict[str, Any], previous_errors: list[str]) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "model": self.settings.deepseek_model,
            "messages": self._messages(metadata, previous_errors),
            "response_format": {"type": "json_object"},
            "max_tokens": 2400,
            "stream": False,
        }
        if self.settings.deepseek_model == "deepseek-v4-pro":
            payload["reasoning_effort"] = "high"
            payload["thinking"] = {"type": "enabled"}
        response = requests.post(
            f"{self.settings.deepseek_base_url.rstrip('/')}/chat/completions",
            headers={"Authorization": f"Bearer {self.settings.deepseek_api_key}", "Content-Type": "application/json"},
            json=payload,
            timeout=self.settings.request_timeout_seconds,
        )
        response.raise_for_status()
        choice = response.json()["choices"][0]
        if choice.get("finish_reason") == "length":
            raise ClassificationError("model output was truncated")
        content = (choice.get("message") or {}).get("content") or ""
        if not content.strip():
            raise ClassificationError("model returned empty JSON content")
        try:
            return json.loads(content)
        except json.JSONDecodeError as exc:
            raise ClassificationError(f"model returned invalid JSON: {exc}") from exc

    def _classify_openai(self, metadata: dict[str, Any], previous_errors: list[str]) -> dict[str, Any]:
        messages = self._messages(metadata, previous_errors)
        response = requests.post(
            f"{self.settings.openai_base_url.rstrip('/')}/responses",
            headers={"Authorization": f"Bearer {self.settings.openai_api_key}", "Content-Type": "application/json"},
            json={
                "model": self.settings.openai_model,
                "input": [
                    {"role": "developer", "content": messages[0]["content"]},
                    {"role": "user", "content": messages[1]["content"]},
                ],
                "reasoning": {"effort": "medium"},
                "max_output_tokens": 2400,
                "text": {
                    "format": {
                        "type": "json_schema",
                        "name": "resource_classification",
                        "schema": CLASSIFICATION_SCHEMA,
                        "strict": True,
                    }
                },
            },
            timeout=self.settings.request_timeout_seconds,
        )
        response.raise_for_status()
        try:
            return json.loads(_extract_openai_output_text(response.json()))
        except json.JSONDecodeError as exc:
            raise ClassificationError(f"model returned invalid JSON: {exc}") from exc


def _extract_openai_output_text(payload: dict[str, Any]) -> str:
    if payload.get("output_text"):
        return payload["output_text"]
    for item in payload.get("output", []):
        if item.get("type") != "message":
            continue
        for content in item.get("content", []):
            if "text" in content:
                return content["text"]
    raise ClassificationError("OpenAI response did not contain text output")


def build_classifier(settings: AppSettings) -> OfflineClassifier | LLMClassifier:
    if settings.effective_provider == "offline":
        return OfflineClassifier()
    return LLMClassifier(settings)
