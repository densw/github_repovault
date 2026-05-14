from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import yaml

from app.services.classifier import ClassificationResult
from app.services.url_tools import safe_slug


_INVALID_SEGMENT_CHARS = re.compile(r'[<>:"/\\|?*\x00-\x1f]')


def safe_segment(value: str, fallback: str = "未分类") -> str:
    cleaned = _INVALID_SEGMENT_CHARS.sub("-", (value or "").strip()).strip(". ")
    return cleaned or fallback


def _title_from_markdown(markdown: str, fallback: str) -> str:
    for line in markdown.splitlines():
        stripped = line.strip()
        if stripped.startswith("# "):
            return stripped.removeprefix("# ").strip() or fallback
    return fallback


class VaultWriter:
    def __init__(self, vault_root: Path):
        self.vault_root = Path(vault_root)
        self.vault_root.mkdir(parents=True, exist_ok=True)

    def resource_folder(self, classification: ClassificationResult) -> Path:
        category = safe_segment(classification.category, "00-Inbox")
        subcategory = safe_segment(classification.subcategory, "待整理")
        slug = safe_slug(classification.slug or classification.title)
        return self.vault_root / category / subcategory / slug

    def write_resource(self, record: dict[str, Any], classification: ClassificationResult) -> Path:
        folder = self.resource_folder(classification)
        folder.mkdir(parents=True, exist_ok=True)
        note_path = folder / "README.md"
        now = record.get("updated_at") or ""
        frontmatter = {
            "title": classification.title,
            "url": record.get("url", ""),
            "type": classification.resource_type,
            "category": classification.category,
            "subcategory": classification.subcategory,
            "tags": classification.tags,
            "repo_path": record.get("repo_path", ""),
            "status": classification.status,
            "classification_source": classification.classification_source,
            "classification_provider": classification.classification_provider,
            "classification_model": classification.classification_model,
            "classification_attempts": classification.classification_attempts,
            "created_at": record.get("created_at", now),
            "updated_at": now,
        }
        content = self._render_note(frontmatter, classification, record)
        note_path.write_text(content, encoding="utf-8")
        self.refresh_indexes()
        return note_path

    def refresh_indexes(self) -> None:
        resources = self._scan_resources()
        root_lines = ["# RepoVault", "", "## 分类", ""]
        for category_dir in sorted([p for p in self.vault_root.iterdir() if p.is_dir()], key=lambda p: p.name):
            root_lines.append(f"- [[{category_dir.name}/_Index|{category_dir.name}]]")
            self._write_category_index(category_dir, resources)
        root_lines.extend(["", "## 最近资源", ""])
        for item in resources[:100]:
            root_lines.append(f"- [[{item['link']}|{item['title']}]]")
        (self.vault_root / "_Index.md").write_text("\n".join(root_lines).rstrip() + "\n", encoding="utf-8")

    def _write_category_index(self, category_dir: Path, resources: list[dict[str, str]]) -> None:
        category_rel = category_dir.relative_to(self.vault_root).as_posix()
        lines = [f"# {category_dir.name}", "", "## 小分类", ""]
        for sub_dir in sorted([p for p in category_dir.iterdir() if p.is_dir()], key=lambda p: p.name):
            lines.append(f"- [[{category_rel}/{sub_dir.name}/_Index|{sub_dir.name}]]")
            self._write_subcategory_index(sub_dir, resources)
        (category_dir / "_Index.md").write_text("\n".join(lines).rstrip() + "\n", encoding="utf-8")

    def _write_subcategory_index(self, sub_dir: Path, resources: list[dict[str, str]]) -> None:
        sub_rel = sub_dir.relative_to(self.vault_root).as_posix()
        lines = [f"# {sub_dir.name}", "", "## 资源", ""]
        for item in resources:
            if item["folder"].startswith(sub_rel + "/"):
                lines.append(f"- [[{item['link']}|{item['title']}]]")
        (sub_dir / "_Index.md").write_text("\n".join(lines).rstrip() + "\n", encoding="utf-8")

    def _scan_resources(self) -> list[dict[str, str]]:
        items: list[dict[str, str]] = []
        for readme in self.vault_root.glob("*/*/*/README.md"):
            content = readme.read_text(encoding="utf-8")
            title = _title_from_markdown(content, readme.parent.name)
            for line in content.splitlines():
                if line.startswith("title: "):
                    title = line.removeprefix("title: ").strip().strip('"')
                    break
            rel = readme.relative_to(self.vault_root).with_suffix("").as_posix()
            items.append({"title": title, "link": rel, "folder": readme.parent.parent.relative_to(self.vault_root).as_posix() + "/" + readme.parent.name})
        return sorted(items, key=lambda item: item["title"].lower())

    def _render_note(
        self,
        frontmatter: dict[str, Any],
        classification: ClassificationResult,
        record: dict[str, Any],
    ) -> str:
        yaml_text = yaml.safe_dump(frontmatter, allow_unicode=True, sort_keys=False).strip()
        repo_path = record.get("repo_path") or ""
        source_url = record.get("url") or ""
        usage_text = f"- 本地源码：`{repo_path}`\n" if repo_path else "- 待补充。\n"
        return (
            f"---\n{yaml_text}\n---\n\n"
            f"# {classification.title}\n\n"
            f"源链接：[{source_url}]({source_url})\n\n"
            "## 简介\n\n"
            f"{classification.summary or '待补充。'}\n\n"
            "## 为什么值得保存\n\n"
            f"{classification.save_reason or '待补充。'}\n\n"
            "## 适用场景\n\n"
            "- 待补充使用场景。\n\n"
            "## 安装 / 使用\n\n"
            f"{usage_text}"
        ) + (
            "\n## 相关链接\n\n"
            f"- [原始链接]({source_url})\n\n"
            "## 我的笔记\n\n"
            "- \n\n"
            "## 更新记录\n\n"
            f"- {frontmatter.get('updated_at', '')}：自动写入或刷新笔记。\n"
        )
