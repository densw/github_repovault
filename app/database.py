from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from app.services.classifier import ClassificationResult
from app.services.url_tools import normalize_url


def utc_now() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


class KnowledgeStore:
    def __init__(self, db_path: Path):
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_schema()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        return conn

    def _init_schema(self) -> None:
        with self._connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS resources (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    url TEXT NOT NULL UNIQUE,
                    resource_type TEXT NOT NULL DEFAULT 'other',
                    title TEXT NOT NULL DEFAULT '',
                    summary TEXT NOT NULL DEFAULT '',
                    category TEXT NOT NULL DEFAULT '00-Inbox',
                    subcategory TEXT NOT NULL DEFAULT '待整理',
                    slug TEXT NOT NULL DEFAULT '',
                    tags_json TEXT NOT NULL DEFAULT '[]',
                    save_reason TEXT NOT NULL DEFAULT '',
                    confidence REAL NOT NULL DEFAULT 0,
                    status TEXT NOT NULL DEFAULT 'pending',
                    note_path TEXT NOT NULL DEFAULT '',
                    repo_url TEXT NOT NULL DEFAULT '',
                    clone_url TEXT NOT NULL DEFAULT '',
                    repo_path TEXT NOT NULL DEFAULT '',
                    last_git_status TEXT NOT NULL DEFAULT '',
                    last_git_at TEXT NOT NULL DEFAULT '',
                    classification_source TEXT NOT NULL DEFAULT '',
                    classification_provider TEXT NOT NULL DEFAULT '',
                    classification_model TEXT NOT NULL DEFAULT '',
                    classification_attempts INTEGER NOT NULL DEFAULT 0,
                    classification_errors_json TEXT NOT NULL DEFAULT '[]',
                    metadata_json TEXT NOT NULL DEFAULT '{}',
                    error TEXT NOT NULL DEFAULT '',
                    deleted_at TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS settings (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL
                );
                """
            )
            self._ensure_resource_columns(conn)

    def _ensure_resource_columns(self, conn: sqlite3.Connection) -> None:
        existing = {row["name"] for row in conn.execute("PRAGMA table_info(resources)").fetchall()}
        additions = {
            "classification_source": "TEXT NOT NULL DEFAULT ''",
            "classification_provider": "TEXT NOT NULL DEFAULT ''",
            "classification_model": "TEXT NOT NULL DEFAULT ''",
            "classification_attempts": "INTEGER NOT NULL DEFAULT 0",
            "classification_errors_json": "TEXT NOT NULL DEFAULT '[]'",
            "deleted_at": "TEXT NOT NULL DEFAULT ''",
        }
        for column, definition in additions.items():
            if column not in existing:
                conn.execute(f"ALTER TABLE resources ADD COLUMN {column} {definition}")

    def upsert_url(self, url: str) -> dict[str, Any]:
        normalized = normalize_url(url)
        if not normalized:
            raise ValueError("URL is empty")
        now = utc_now()
        with self._connect() as conn:
            conn.execute(
                """
                INSERT OR IGNORE INTO resources (url, created_at, updated_at)
                VALUES (?, ?, ?)
                """,
                (normalized, now, now),
            )
            conn.execute("UPDATE resources SET updated_at = ? WHERE url = ?", (now, normalized))
        return self.get_item_by_url(normalized)

    def save_classification(
        self,
        item_id: int,
        metadata: dict[str, Any],
        classification: ClassificationResult,
        note_path: Path,
        repo_url: str = "",
        clone_url: str = "",
        repo_path: str = "",
        error: str = "",
    ) -> dict[str, Any]:
        now = utc_now()
        with self._connect() as conn:
            conn.execute(
                """
                UPDATE resources
                SET resource_type = ?, title = ?, summary = ?, category = ?, subcategory = ?,
                    slug = ?, tags_json = ?, save_reason = ?, confidence = ?, status = ?,
                    note_path = ?, repo_url = ?, clone_url = ?, repo_path = ?,
                    classification_source = ?, classification_provider = ?, classification_model = ?,
                    classification_attempts = ?, classification_errors_json = ?,
                    metadata_json = ?, error = ?, updated_at = ?
                WHERE id = ?
                """,
                (
                    classification.resource_type,
                    classification.title,
                    classification.summary,
                    classification.category,
                    classification.subcategory,
                    classification.slug,
                    json.dumps(classification.tags, ensure_ascii=False),
                    classification.save_reason,
                    classification.confidence,
                    classification.status,
                    str(note_path),
                    repo_url,
                    clone_url,
                    repo_path,
                    classification.classification_source,
                    classification.classification_provider,
                    classification.classification_model,
                    classification.classification_attempts,
                    json.dumps(classification.classification_errors or [], ensure_ascii=False),
                    json.dumps(metadata, ensure_ascii=False),
                    error,
                    now,
                    item_id,
                ),
            )
        return self.get_item(item_id)

    def update_item(self, item_id: int, fields: dict[str, Any]) -> dict[str, Any]:
        allowed = {
            "resource_type",
            "title",
            "summary",
            "category",
            "subcategory",
            "slug",
            "tags",
            "save_reason",
            "confidence",
            "status",
            "note_path",
            "repo_url",
            "clone_url",
            "repo_path",
            "error",
            "classification_source",
            "classification_provider",
            "classification_model",
            "classification_attempts",
            "classification_errors",
        }
        assignments: list[str] = []
        values: list[Any] = []
        for key, value in fields.items():
            if key not in allowed:
                continue
            column = "tags_json" if key == "tags" else "classification_errors_json" if key == "classification_errors" else key
            assignments.append(f"{column} = ?")
            values.append(json.dumps(value, ensure_ascii=False) if key in {"tags", "classification_errors"} else value)
        if assignments:
            assignments.append("updated_at = ?")
            values.append(utc_now())
            values.append(item_id)
            with self._connect() as conn:
                conn.execute(f"UPDATE resources SET {', '.join(assignments)} WHERE id = ?", values)
        return self.get_item(item_id)

    def update_git_result(self, item_id: int, repo_path: str, status: str) -> dict[str, Any]:
        with self._connect() as conn:
            conn.execute(
                """
                UPDATE resources
                SET repo_path = ?, last_git_status = ?, last_git_at = ?, updated_at = ?
                WHERE id = ?
                """,
                (repo_path, status, utc_now(), utc_now(), item_id),
            )
        return self.get_item(item_id)

    def trash_item(self, item_id: int) -> dict[str, Any]:
        now = utc_now()
        with self._connect() as conn:
            cursor = conn.execute(
                """
                UPDATE resources
                SET deleted_at = ?, updated_at = ?
                WHERE id = ?
                """,
                (now, now, item_id),
            )
        if cursor.rowcount == 0:
            raise KeyError(f"Item {item_id} not found")
        return self.get_item(item_id)

    def restore_item(self, item_id: int) -> dict[str, Any]:
        with self._connect() as conn:
            cursor = conn.execute(
                """
                UPDATE resources
                SET deleted_at = '', updated_at = ?
                WHERE id = ?
                """,
                (utc_now(), item_id),
            )
        if cursor.rowcount == 0:
            raise KeyError(f"Item {item_id} not found")
        return self.get_item(item_id)

    def permanently_delete_item(self, item_id: int) -> None:
        with self._connect() as conn:
            cursor = conn.execute("DELETE FROM resources WHERE id = ?", (item_id,))
        if cursor.rowcount == 0:
            raise KeyError(f"Item {item_id} not found")

    def get_item(self, item_id: int) -> dict[str, Any]:
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM resources WHERE id = ?", (item_id,)).fetchone()
        if row is None:
            raise KeyError(f"Item {item_id} not found")
        return _row_to_dict(row)

    def get_item_by_url(self, url: str) -> dict[str, Any]:
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM resources WHERE url = ?", (normalize_url(url),)).fetchone()
        if row is None:
            raise KeyError(f"URL {url} not found")
        return _row_to_dict(row)

    def list_items(
        self,
        q: str = "",
        resource_type: str = "",
        category: str = "",
        subcategory: str = "",
        tag: str = "",
        status: str = "",
        trash: bool = False,
    ) -> list[dict[str, Any]]:
        clauses: list[str] = ["deleted_at != ''"] if trash else ["deleted_at = ''"]
        values: list[Any] = []
        if q:
            clauses.append("(title LIKE ? OR url LIKE ? OR summary LIKE ?)")
            like = f"%{q}%"
            values.extend([like, like, like])
        if resource_type:
            clauses.append("resource_type = ?")
            values.append(resource_type)
        if category:
            clauses.append("category = ?")
            values.append(category)
        if subcategory:
            clauses.append("subcategory = ?")
            values.append(subcategory)
        if status:
            clauses.append("status = ?")
            values.append(status)
        if tag:
            clauses.append("tags_json LIKE ?")
            values.append(f"%{tag}%")
        where = "WHERE " + " AND ".join(clauses) if clauses else ""
        with self._connect() as conn:
            rows = conn.execute(f"SELECT * FROM resources {where} ORDER BY updated_at DESC", values).fetchall()
        return [_row_to_dict(row) for row in rows]

    def count_items(self) -> int:
        with self._connect() as conn:
            return int(conn.execute("SELECT COUNT(*) FROM resources").fetchone()[0])

    def save_settings(self, values: dict[str, Any]) -> dict[str, Any]:
        with self._connect() as conn:
            for key, value in values.items():
                conn.execute(
                    "INSERT INTO settings (key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                    (key, json.dumps(value, ensure_ascii=False)),
                )
        return self.get_settings()

    def delete_settings(self, keys: list[str]) -> dict[str, Any]:
        if not keys:
            return self.get_settings()
        placeholders = ",".join("?" for _ in keys)
        with self._connect() as conn:
            conn.execute(f"DELETE FROM settings WHERE key IN ({placeholders})", keys)
        return self.get_settings()

    def get_settings(self) -> dict[str, Any]:
        with self._connect() as conn:
            rows = conn.execute("SELECT key, value FROM settings").fetchall()
        data: dict[str, Any] = {}
        for row in rows:
            try:
                data[row["key"]] = json.loads(row["value"])
            except json.JSONDecodeError:
                data[row["key"]] = row["value"]
        return data


def _row_to_dict(row: sqlite3.Row) -> dict[str, Any]:
    data = dict(row)
    data["tags"] = json.loads(data.pop("tags_json") or "[]")
    data["classification_errors"] = json.loads(data.pop("classification_errors_json", "[]") or "[]")
    data["metadata"] = json.loads(data.pop("metadata_json") or "{}")
    return data
