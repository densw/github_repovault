from __future__ import annotations

import threading
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from inspect import signature
from pathlib import Path
from typing import Any, List, Union
from urllib.parse import quote

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.responses import HTMLResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from pydantic import BaseModel

from app.config import AppSettings
from app.database import KnowledgeStore
from app.services.classifier import build_classifier
from app.services.git_service import GitService
from app.services.github_auth import GitHubClient, clear_github_token, save_github_token
from app.services.ingest import IngestService, classification_from_item
from app.services.import_sources import BrowserHistoryImporter, GitHubAccountImporter, ImportCandidate
from app.services.metadata import MetadataFetcher
from app.services.readme_sync import MarkdownTranslator, ReadmeSyncService
from app.services.url_tools import normalize_url, parse_github_url, safe_slug
from app.services.vault import VaultWriter


APP_DIR = Path(__file__).resolve().parent
templates = Jinja2Templates(directory=str(APP_DIR / "templates"))


class LinkPayload(BaseModel):
    urls: Union[str, List[str]]


class BrowserHistoryImportPayload(BaseModel):
    limit: int = 100


class GitHubAccountImportPayload(BaseModel):
    starred: bool = True
    forks: bool = True
    watching: bool = True
    limit: int = 100


class ItemPatch(BaseModel):
    resource_type: str | None = None
    title: str | None = None
    summary: str | None = None
    category: str | None = None
    subcategory: str | None = None
    slug: str | None = None
    tags: Union[str, List[str], None] = None
    save_reason: str | None = None
    confidence: float | None = None
    status: str | None = None


class SettingsPatch(BaseModel):
    provider: str | None = None
    vault_root: str | None = None
    repos_root: str | None = None
    openai_model: str | None = None
    deepseek_model: str | None = None
    openai_base_url: str | None = None
    deepseek_base_url: str | None = None
    github_api_base_url: str | None = None
    github_oauth_client_id: str | None = None
    github_oauth_scope: str | None = None
    translation_provider: str | None = None
    request_timeout_seconds: int | None = None
    classification_max_attempts: int | None = None
    classification_min_confidence: float | None = None


class GitHubTokenPayload(BaseModel):
    token: str


class GitHubDevicePollPayload(BaseModel):
    device_code: str


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


@dataclass
class ReadmeBackfillJob:
    id: str
    total: int
    failed_only: bool = False
    status: str = "running"
    updated: int = 0
    failed: int = 0
    current_id: int | None = None
    current_title: str = ""
    current_phase: str = ""
    current_chunk: int = 0
    total_chunks: int = 0
    started_at: str = field(default_factory=_now_iso)
    finished_at: str = ""
    results: list[dict[str, Any]] = field(default_factory=list)
    error: str = ""
    lock: threading.Lock = field(default_factory=threading.Lock, repr=False)

    def snapshot(self) -> dict[str, Any]:
        with self.lock:
            return {
                "job_id": self.id,
                "status": self.status,
                "total": self.total,
                "updated": self.updated,
                "failed": self.failed,
                "completed": len(self.results),
                "current_id": self.current_id,
                "current_title": self.current_title,
                "current_phase": self.current_phase,
                "current_chunk": self.current_chunk,
                "total_chunks": self.total_chunks,
                "failed_only": self.failed_only,
                "started_at": self.started_at,
                "finished_at": self.finished_at,
                "error": self.error,
                "results": list(self.results),
            }

    def set_current(self, item: dict[str, Any]) -> None:
        with self.lock:
            self.current_id = item["id"]
            self.current_title = item.get("title") or item["url"]
            self.current_phase = "syncing"
            self.current_chunk = 0
            self.total_chunks = 0

    def set_progress(self, event: dict[str, Any]) -> None:
        with self.lock:
            self.current_phase = str(event.get("phase") or self.current_phase)
            self.current_chunk = int(event.get("chunk") or self.current_chunk or 0)
            self.total_chunks = int(event.get("chunks") or self.total_chunks or 0)

    def append_result(self, result: dict[str, Any]) -> None:
        with self.lock:
            self.results.append(result)
            if result.get("ok"):
                self.updated += 1
            else:
                self.failed += 1

    def finish(self, status: str = "completed", error: str = "") -> None:
        with self.lock:
            self.status = status
            self.error = error
            self.current_id = None
            self.current_title = ""
            self.current_phase = ""
            self.current_chunk = 0
            self.total_chunks = 0
            self.finished_at = _now_iso()


@dataclass
class ImportJob:
    id: str
    source: str
    total: int
    discovered_count: int
    source_count: int = 0
    status: str = "running"
    added: int = 0
    skipped: int = 0
    failed: int = 0
    current_index: int = 0
    current_url: str = ""
    current_title: str = ""
    started_at: str = field(default_factory=_now_iso)
    finished_at: str = ""
    results: list[dict[str, Any]] = field(default_factory=list)
    skipped_items: list[dict[str, Any]] = field(default_factory=list)
    errors: list[dict[str, Any]] = field(default_factory=list)
    lock: threading.Lock = field(default_factory=threading.Lock, repr=False)

    def snapshot(self) -> dict[str, Any]:
        with self.lock:
            return {
                "job_id": self.id,
                "status": self.status,
                "source": self.source,
                "total": self.total,
                "discovered_count": self.discovered_count,
                "source_count": self.source_count,
                "completed": self.added + self.skipped + self.failed,
                "added_count": self.added,
                "skipped_count": self.skipped,
                "failed_count": self.failed,
                "current_index": self.current_index,
                "current_url": self.current_url,
                "current_title": self.current_title,
                "started_at": self.started_at,
                "finished_at": self.finished_at,
                "items": list(self.results),
                "skipped": list(self.skipped_items),
                "errors": list(self.errors),
            }

    def set_current(self, candidate: ImportCandidate, index: int) -> None:
        with self.lock:
            self.current_index = index
            self.current_url = candidate.url
            self.current_title = candidate.title or candidate.url

    def append_added(self, item: dict[str, Any]) -> None:
        with self.lock:
            self.results.append(item)
            self.added += 1

    def append_skipped(self, skipped: dict[str, Any]) -> None:
        with self.lock:
            self.skipped_items.append(skipped)
            self.skipped += 1

    def append_failed(self, candidate: ImportCandidate, error: str) -> None:
        with self.lock:
            self.errors.append({"url": candidate.url, "source": candidate.source, "error": error})
            self.failed += 1

    def extend_errors(self, errors: list[dict[str, Any]]) -> None:
        if not errors:
            return
        with self.lock:
            self.errors.extend(errors)

    def finish(self, status: str = "completed", error: str = "") -> None:
        with self.lock:
            self.status = status
            if error:
                self.errors.append({"error": error})
            self.current_url = ""
            self.current_title = ""
            self.finished_at = _now_iso()


def create_app(
    settings: AppSettings | None = None,
    classifier: Any | None = None,
    metadata_fetcher: Any | None = None,
    readme_syncer: Any | None = None,
) -> FastAPI:
    settings = settings or AppSettings()
    settings.ensure_directories()
    store = KnowledgeStore(settings.db_path)
    settings.apply_overrides(_migrate_obsolete_settings(store, store.get_settings()))

    app = FastAPI(title="RepoVault")
    app.mount("/static", StaticFiles(directory=str(APP_DIR / "static")), name="static")
    app.state.readme_jobs = {}
    app.state.readme_jobs_lock = threading.Lock()
    app.state.import_jobs = {}
    app.state.import_jobs_lock = threading.Lock()

    def rebuild_services(
        custom_classifier: Any | None = None,
        custom_fetcher: Any | None = None,
        custom_readme_syncer: Any | None = None,
    ) -> None:
        app.state.settings = settings
        app.state.store = store
        app.state.vault_writer = VaultWriter(settings.vault_root)
        app.state.git_service = GitService(settings.repos_root)
        app.state.github_client = GitHubClient(settings)
        translator = MarkdownTranslator(settings) if settings.translation_provider != "disabled" else None
        app.state.readme_syncer = custom_readme_syncer or ReadmeSyncService(
            app.state.vault_writer,
            translator=translator,
            background_translation=True,
            github_client=app.state.github_client,
        )
        app.state.metadata_fetcher = custom_fetcher or MetadataFetcher(settings.request_timeout_seconds, github_client=app.state.github_client)
        app.state.classifier = custom_classifier or build_classifier(settings)
        app.state.ingest = IngestService(
            settings,
            store,
            app.state.vault_writer,
            app.state.classifier,
            app.state.metadata_fetcher,
            app.state.readme_syncer,
        )

    rebuild_services(classifier, metadata_fetcher, readme_syncer)

    @app.get("/", response_class=HTMLResponse)
    def index(
        request: Request,
        q: str = "",
        type: str = Query("", alias="type"),
        category: str = "",
        subcategory: str = "",
        tag: str = "",
        status: str = "",
    ) -> HTMLResponse:
        items = store.list_items(
            q=q,
            resource_type=type,
            category=category,
            subcategory=subcategory,
            tag=tag,
            status=status,
        )
        filter_options = _filter_options(store.list_items())
        return templates.TemplateResponse(
            request,
            "index.html",
            {
                "items": items,
                "total": len(items),
                "filters": {
                    "q": q,
                    "type": type,
                    "category": category,
                    "subcategory": subcategory,
                    "tag": tag,
                    "status": status,
                },
                "filter_options": filter_options,
                "settings": settings.public_dict(),
            },
        )

    @app.get("/trash", response_class=HTMLResponse)
    def trash_page(request: Request) -> HTMLResponse:
        items = store.list_items(trash=True)
        return templates.TemplateResponse(
            request,
            "trash.html",
            {"items": items, "total": len(items), "settings": settings.public_dict()},
        )

    @app.get("/items/{item_id}", response_class=HTMLResponse)
    def item_detail(request: Request, item_id: int) -> HTMLResponse:
        item = _get_item_or_404(store, item_id)
        obsidian_uri = f"obsidian://open?path={quote(item.get('note_path') or '')}"
        return templates.TemplateResponse(
            request,
            "item_detail.html",
            {"item": item, "obsidian_uri": obsidian_uri, "settings": settings.public_dict()},
        )

    @app.get("/settings", response_class=HTMLResponse)
    def settings_page(request: Request) -> HTMLResponse:
        return templates.TemplateResponse(request, "settings.html", {"settings": settings.public_dict()})

    @app.post("/api/links")
    def add_links(payload: LinkPayload) -> dict[str, Any]:
        urls = _split_urls(payload.urls)
        return _ingest_import_candidates(app, store, [ImportCandidate(url=url, source="manual") for url in urls])

    @app.post("/api/import/browser-history")
    def import_browser_history(payload: BrowserHistoryImportPayload, wait: bool = False) -> dict[str, Any]:
        limit = _bounded_import_limit(payload.limit)
        collected = BrowserHistoryImporter().collect_github_repositories(limit=limit)
        if not wait:
            return _start_import_job(
                app,
                store,
                collected["candidates"],
                source="browser-history",
                discovered_count=len(collected["candidates"]),
                source_count=len(collected["sources"]),
                errors=collected["errors"],
            )
        result = _ingest_import_candidates(app, store, collected["candidates"])
        return {
            **result,
            "discovered_count": len(collected["candidates"]),
            "source_count": len(collected["sources"]),
            "sources": collected["sources"],
            "errors": collected["errors"],
        }

    @app.post("/api/import/github")
    def import_github_account(payload: GitHubAccountImportPayload, wait: bool = False) -> dict[str, Any]:
        limit = _bounded_import_limit(payload.limit)
        if not payload.starred and not payload.forks and not payload.watching:
            raise HTTPException(status_code=400, detail="Select at least one GitHub import source")
        try:
            collected = GitHubAccountImporter(app.state.github_client).collect_repositories(
                include_starred=payload.starred,
                include_forks=payload.forks,
                include_watching=payload.watching,
                limit=limit,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        if not wait:
            return _start_import_job(
                app,
                store,
                collected["candidates"],
                source="github-account",
                discovered_count=len(collected["candidates"]),
                errors=collected["errors"],
            )
        result = _ingest_import_candidates(app, store, collected["candidates"])
        return {
            **result,
            "discovered_count": len(collected["candidates"]),
            "errors": collected["errors"],
        }

    @app.get("/api/import/jobs/{job_id}")
    def import_job(job_id: str) -> dict[str, Any]:
        with app.state.import_jobs_lock:
            job = app.state.import_jobs.get(job_id)
        if job is None:
            raise HTTPException(status_code=404, detail="Import job not found")
        return job.snapshot()

    @app.get("/api/items")
    def list_items(
        q: str = "",
        type: str = Query("", alias="type"),
        category: str = "",
        subcategory: str = "",
        tag: str = "",
        status: str = "",
        trash: bool = False,
    ) -> dict[str, Any]:
        items = store.list_items(
            q=q,
            resource_type=type,
            category=category,
            subcategory=subcategory,
            tag=tag,
            status=status,
            trash=trash,
        )
        return {"total": len(items), "items": items}

    @app.patch("/api/items/{item_id}")
    def update_item(item_id: int, payload: ItemPatch) -> dict[str, Any]:
        _get_item_or_404(store, item_id)
        fields = _clean_item_patch(payload)
        item = store.update_item(item_id, fields)
        note_path = app.state.vault_writer.write_resource(item, classification_from_item(item))
        item = store.update_item(item_id, {"note_path": str(note_path)})
        return {"item": item}

    @app.delete("/api/items/{item_id}")
    def trash_item(item_id: int) -> dict[str, Any]:
        _get_item_or_404(store, item_id)
        return {"item": store.trash_item(item_id)}

    @app.post("/api/items/{item_id}/restore")
    def restore_item(item_id: int) -> dict[str, Any]:
        _get_item_or_404(store, item_id)
        return {"item": store.restore_item(item_id)}

    @app.delete("/api/items/{item_id}/permanent")
    def permanently_delete_item(item_id: int) -> dict[str, Any]:
        _get_item_or_404(store, item_id)
        store.permanently_delete_item(item_id)
        return {"deleted": True, "id": item_id}

    @app.post("/api/items/{item_id}/reclassify")
    def reclassify_item(item_id: int) -> dict[str, Any]:
        item = _get_item_or_404(store, item_id)
        return {"item": app.state.ingest.ingest_url(item["url"])}

    @app.post("/api/git/update/{item_id}")
    def update_git_item(item_id: int) -> dict[str, Any]:
        item = _get_item_or_404(store, item_id)
        return {"result": _sync_git_item(store, app.state.git_service, app.state.readme_syncer, item)}

    @app.post("/api/git/update-all")
    def update_all_git() -> dict[str, Any]:
        items = [item for item in store.list_items() if parse_github_url(item["url"])]
        results = [_sync_git_item(store, app.state.git_service, app.state.readme_syncer, item) for item in items]
        return {"total": len(results), "results": results}

    @app.post("/api/readme/backfill")
    def backfill_readmes(failed_only: bool = False, wait: bool = False) -> dict[str, Any]:
        items = [item for item in store.list_items() if parse_github_url(item["url"])]
        if failed_only:
            items = [item for item in items if item.get("error") or _has_failed_readme_translation(item)]
        if not wait:
            return _start_readme_backfill_job(app, store, items, failed_only)
        results = [_sync_readme_item(store, app.state.readme_syncer, item) for item in items]
        return {
            "total": len(results),
            "updated": sum(1 for result in results if result["ok"]),
            "failed": sum(1 for result in results if not result["ok"]),
            "results": results,
        }

    @app.get("/api/readme/jobs/{job_id}")
    def readme_backfill_job(job_id: str) -> dict[str, Any]:
        with app.state.readme_jobs_lock:
            job = app.state.readme_jobs.get(job_id)
        if job is None:
            raise HTTPException(status_code=404, detail="README job not found")
        return job.snapshot()

    @app.get("/api/settings")
    def get_settings() -> dict[str, Any]:
        return settings.public_dict()

    @app.put("/api/settings")
    def update_settings(payload: SettingsPatch) -> dict[str, Any]:
        values = {key: value for key, value in _model_data(payload).items() if value not in (None, "")}
        store.save_settings(values)
        settings.apply_overrides(values)
        rebuild_services()
        return settings.public_dict()

    @app.get("/api/github/status")
    def github_status() -> dict[str, Any]:
        status = app.state.github_client.status()
        return {"github": settings.public_dict()["github"], "status": status}

    @app.post("/api/github/token")
    def save_github_access_token(payload: GitHubTokenPayload) -> dict[str, Any]:
        try:
            save_github_token(settings.project_root, payload.token)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        rebuild_services()
        return settings.public_dict()

    @app.delete("/api/github/token")
    def remove_github_access_token() -> dict[str, Any]:
        clear_github_token(settings.project_root)
        rebuild_services()
        return settings.public_dict()

    @app.post("/api/github/device/start")
    def start_github_device_login() -> dict[str, Any]:
        try:
            return app.state.github_client.start_device_flow()
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/github/device/poll")
    def poll_github_device_login(payload: GitHubDevicePollPayload) -> dict[str, Any]:
        try:
            token_payload = app.state.github_client.poll_device_flow(payload.device_code)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        access_token = token_payload.get("access_token")
        if access_token:
            save_github_token(settings.project_root, access_token)
            rebuild_services()
            return {
                "authenticated": True,
                "github": settings.public_dict()["github"],
                "scope": token_payload.get("scope", ""),
                "token_type": token_payload.get("token_type", ""),
            }
        return {
            "authenticated": False,
            "error": token_payload.get("error") or "authorization_pending",
            "error_description": token_payload.get("error_description", ""),
            "interval": token_payload.get("interval"),
        }

    return app


def _get_item_or_404(store: KnowledgeStore, item_id: int) -> dict[str, Any]:
    try:
        return store.get_item(item_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="Item not found") from exc


def _split_urls(value: str | list[str]) -> list[str]:
    raw_items = value if isinstance(value, list) else value.replace(",", "\n").splitlines()
    urls = [item.strip() for item in raw_items if item.strip()]
    if not urls:
        raise HTTPException(status_code=400, detail="No URLs submitted")
    return urls


def _bounded_import_limit(value: int) -> int:
    return max(1, min(int(value or 100), 500))


def _start_import_job(
    app: FastAPI,
    store: KnowledgeStore,
    candidates: list[ImportCandidate],
    source: str,
    discovered_count: int,
    source_count: int = 0,
    errors: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    job = ImportJob(
        id=uuid.uuid4().hex,
        source=source,
        total=len(candidates),
        discovered_count=discovered_count,
        source_count=source_count,
    )
    job.extend_errors(errors or [])
    with app.state.import_jobs_lock:
        app.state.import_jobs[job.id] = job

    def run() -> None:
        seen: set[str] = set()
        try:
            for index, candidate in enumerate(candidates, start=1):
                job.set_current(candidate, index)
                try:
                    kind, result = _ingest_import_candidate(app, store, candidate, seen)
                except Exception as exc:  # noqa: BLE001 - keep batch import moving and visible.
                    job.append_failed(candidate, str(exc))
                    continue
                if kind == "added":
                    job.append_added(result)
                else:
                    job.append_skipped(result)
            job.finish()
        except Exception as exc:  # noqa: BLE001 - surface unexpected job failure to the UI.
            job.finish("failed", str(exc))

    threading.Thread(target=run, name=f"import-{source}-{job.id[:8]}", daemon=True).start()
    return job.snapshot()


def _ingest_import_candidates(
    app: FastAPI,
    store: KnowledgeStore,
    candidates: list[ImportCandidate],
) -> dict[str, Any]:
    items: list[dict[str, Any]] = []
    skipped: list[dict[str, Any]] = []
    failed: list[dict[str, Any]] = []
    seen: set[str] = set()
    for candidate in candidates:
        try:
            kind, result = _ingest_import_candidate(app, store, candidate, seen)
        except Exception as exc:  # noqa: BLE001 - one bad imported URL should not lose the rest.
            failed.append({"url": candidate.url, "source": candidate.source, "error": str(exc)})
            continue
        if kind == "added":
            item = result
            items.append(item)
        else:
            skipped.append(result)
    return {
        "items": items,
        "skipped": skipped,
        "errors": failed,
        "added_count": len(items),
        "skipped_count": len(skipped),
        "failed_count": len(failed),
    }


def _ingest_import_candidate(
    app: FastAPI,
    store: KnowledgeStore,
    candidate: ImportCandidate,
    seen: set[str],
) -> tuple[str, dict[str, Any]]:
    normalized = normalize_url(candidate.url)
    if not normalized:
        return "skipped", {"url": candidate.url, "reason": "invalid_url", "source": candidate.source}
    if normalized in seen:
        return "skipped", {"url": normalized, "reason": "duplicate_in_request", "source": candidate.source}
    seen.add(normalized)
    try:
        existing = store.get_item_by_url(normalized)
    except KeyError:
        return "added", app.state.ingest.ingest_url(normalized)
    return (
        "skipped",
        {
            "url": normalized,
            "reason": "already_exists",
            "id": existing["id"],
            "title": existing.get("title") or existing["url"],
            "source": candidate.source,
        },
    )


def _clean_item_patch(payload: ItemPatch) -> dict[str, Any]:
    data = _model_data(payload)
    if "slug" in data and data["slug"]:
        data["slug"] = safe_slug(data["slug"])
    if "tags" in data:
        tags = data["tags"]
        if isinstance(tags, str):
            data["tags"] = [tag.strip() for tag in tags.split(",") if tag.strip()]
        elif tags is None:
            data["tags"] = []
    return {key: value for key, value in data.items() if value is not None}


def _model_data(model: BaseModel) -> dict[str, Any]:
    if hasattr(model, "model_dump"):
        return model.model_dump(exclude_unset=True)
    return model.dict(exclude_unset=True)


def _migrate_obsolete_settings(store: KnowledgeStore, values: dict[str, Any]) -> dict[str, Any]:
    obsolete = [
        "local_translation_api_base_url",
        "local_translation_api_model",
        "modelscope_translation_model_id",
        "modelscope_translation_model_revision",
        "modelscope_translation_model_dir",
        "local_translation_model_repo",
        "local_translation_model_filename",
        "local_translation_model_path",
        "local_translation_n_ctx",
        "local_translation_n_threads",
        "local_translation_max_tokens",
    ]
    if any(key in values for key in obsolete):
        values = store.delete_settings(obsolete)
    if values.get("translation_provider") in {"angelslim", "modelscope", "local"}:
        values = store.save_settings({"translation_provider": "zdoc"})
    return values


def _start_readme_backfill_job(
    app: FastAPI,
    store: KnowledgeStore,
    items: list[dict[str, Any]],
    failed_only: bool,
) -> dict[str, Any]:
    job = ReadmeBackfillJob(id=uuid.uuid4().hex, total=len(items), failed_only=failed_only)
    with app.state.readme_jobs_lock:
        app.state.readme_jobs[job.id] = job

    def run() -> None:
        try:
            syncer = _readme_syncer_for_job(app, job)
            for item in items:
                job.set_current(item)
                result = _sync_readme_item(store, syncer, item)
                job.append_result(result)
            job.finish()
        except Exception as exc:  # noqa: BLE001 - keep background job visible to the UI.
            job.finish("failed", str(exc))

    threading.Thread(target=run, name=f"readme-backfill-{job.id[:8]}", daemon=True).start()
    return job.snapshot()


def _readme_syncer_for_job(app: FastAPI, job: ReadmeBackfillJob) -> Any:
    current = app.state.readme_syncer
    if isinstance(current, ReadmeSyncService):
        return ReadmeSyncService(
            app.state.vault_writer,
            translator=current.translator,
            background_translation=False,
            github_client=app.state.github_client,
            progress_callback=job.set_progress,
        )
    return current


def _filter_options(items: list[dict[str, Any]]) -> dict[str, list[str]]:
    tags = sorted({tag for item in items for tag in item.get("tags", []) if tag})
    statuses = sorted({item.get("status", "") for item in items if item.get("status")})
    for status in ["ready", "needs_review", "pending", "error"]:
        if status not in statuses:
            statuses.append(status)
    return {
        "types": sorted({item.get("resource_type", "") for item in items if item.get("resource_type")}),
        "categories": sorted({item.get("category", "") for item in items if item.get("category")}),
        "subcategories": sorted({item.get("subcategory", "") for item in items if item.get("subcategory")}),
        "tags": tags,
        "statuses": statuses,
        "suggestions": sorted(
            {
                value
                for item in items
                for value in [
                    item.get("title", ""),
                    item.get("url", ""),
                    item.get("category", ""),
                    item.get("subcategory", ""),
                    *item.get("tags", []),
                ]
                if value
            }
        )[:200],
    }


def _sync_git_item(
    store: KnowledgeStore,
    git_service: GitService,
    readme_syncer: ReadmeSyncService,
    item: dict[str, Any],
) -> dict[str, Any]:
    github = parse_github_url(item["url"])
    if not github:
        raise HTTPException(status_code=400, detail=f"Item {item['id']} is not a GitHub repository")
    slug = item.get("slug") or github.slug
    repo_url = item.get("clone_url") or github.clone_url
    result = git_service.sync_repo(repo_url, slug)
    status = f"{result.action}: {'ok' if result.ok else 'failed'}"
    updated = store.update_git_result(item["id"], str(result.repo_path), status)
    readme_status = ""
    if result.ok:
        readme_result = readme_syncer.sync_from_local_repo(
            {**updated, "repo_path": str(result.repo_path)},
            classification_from_item(updated),
            result.repo_path,
        )
        if readme_result.ok:
            updated = store.update_item(item["id"], {"note_path": str(readme_result.note_path)})
            readme_status = "readme: ok"
        else:
            readme_status = f"readme: failed ({readme_result.error})"
    return {
        "id": item["id"],
        "ok": result.ok,
        "action": result.action,
        "repo_path": str(result.repo_path),
        "status": updated["last_git_status"],
        "readme_status": readme_status,
        "output": result.output,
    }


def _sync_readme_item(
    store: KnowledgeStore,
    readme_syncer: ReadmeSyncService,
    item: dict[str, Any],
) -> dict[str, Any]:
    classification = classification_from_item(item)
    if _has_failed_readme_translation(item) and hasattr(readme_syncer, "retry_translation_from_note"):
        source = "translation_retry"
        result = _retry_readme_translation(readme_syncer, Path(item.get("note_path") or ""), item.get("url") or "")
        if result.ok:
            updated = store.update_item(item["id"], {"note_path": str(result.note_path), "error": result.error or ""})
        else:
            updated = store.update_item(item["id"], {"error": result.error})
        return {
            "id": item["id"],
            "title": item.get("title") or item["url"],
            "ok": result.ok,
            "source": source,
            "note_path": str(result.note_path),
            "readme_zh_path": str(result.readme_zh_path) if result.readme_zh_path else "",
            "error": result.error,
            "updated_at": updated["updated_at"],
        }

    repo_path = Path(item.get("repo_path") or "")
    if repo_path.exists():
        source = "local"
        result = readme_syncer.sync_from_local_repo(item, classification, repo_path)
    else:
        source = "remote"
        result = readme_syncer.sync_from_remote(item, classification)

    if result.ok:
        updated = store.update_item(item["id"], {"note_path": str(result.note_path), "error": result.error or ""})
    else:
        updated = store.update_item(item["id"], {"error": result.error})

    return {
        "id": item["id"],
        "title": item.get("title") or item["url"],
        "ok": result.ok,
        "source": source,
        "note_path": str(result.note_path),
        "readme_zh_path": str(result.readme_zh_path) if result.readme_zh_path else "",
        "error": result.error,
        "updated_at": updated["updated_at"],
    }


def _retry_readme_translation(readme_syncer: Any, note_path: Path, source_url: str) -> ReadmeSyncResult:
    retry = readme_syncer.retry_translation_from_note
    try:
        parameters = signature(retry).parameters
    except (TypeError, ValueError):
        parameters = {}
    if "source_url" in parameters:
        return retry(note_path, source_url=source_url)
    if len(parameters) >= 2:
        return retry(note_path, source_url)
    return retry(note_path)


def _has_failed_readme_translation(item: dict[str, Any]) -> bool:
    note_path = Path(item.get("note_path") or "")
    if not note_path.name:
        return False
    zh_path = note_path.parent / "README_ZH.md"
    if not zh_path.exists():
        return False
    try:
        text = zh_path.read_text(encoding="utf-8", errors="replace")[:1200]
    except OSError:
        return False
    markers = (
        "翻译失败",
        "翻译生成中",
        "translation failed",
        "Translation failed",
        "Translation is running",
        "Fetching synchronized zdoc translation",
        "Llama.from_pretrained",
        "huggingface-hub",
        "ModelScope README translation needs",
        "transformers",
        "Failed to load model",
    )
    return any(marker in text for marker in markers)


app = create_app()
