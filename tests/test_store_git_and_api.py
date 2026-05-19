import subprocess
import threading
import time
from dataclasses import dataclass
from pathlib import Path

from fastapi.testclient import TestClient

from app.config import AppSettings
from app.database import KnowledgeStore
from app.main import create_app
from app.services.classifier import ClassificationResult
from app.services.git_service import GitService
from app.services.readme_sync import ReadmeSyncService
from app.services.vault import VaultWriter


@dataclass
class NoopReadmeResult:
    ok: bool = False
    note_path: Path = Path("")
    readme_zh_path: Path | None = None
    error: str = ""


class NoopReadmeSyncer:
    def sync_from_remote(self, record, classification):
        return NoopReadmeResult()

    def sync_from_local_repo(self, record, classification, repo_path):
        return NoopReadmeResult()


class RecordingReadmeSyncer:
    def __init__(self, tmp_path: Path):
        self.tmp_path = tmp_path
        self.calls = []

    def sync_from_remote(self, record, classification):
        self.calls.append(("remote", record["url"]))
        note_path = self.tmp_path / "vault" / classification.category / classification.subcategory / classification.slug / "README.md"
        note_path.parent.mkdir(parents=True, exist_ok=True)
        note_path.write_text("# Remote Native README\n", encoding="utf-8")
        return NoopReadmeResult(ok=True, note_path=note_path)

    def sync_from_local_repo(self, record, classification, repo_path):
        self.calls.append(("local", str(repo_path)))
        note_path = self.tmp_path / "vault" / classification.category / classification.subcategory / classification.slug / "README.md"
        note_path.parent.mkdir(parents=True, exist_ok=True)
        note_path.write_text("# Local Native README\n", encoding="utf-8")
        return NoopReadmeResult(ok=True, note_path=note_path)

    def retry_translation_from_note(self, note_path):
        self.calls.append(("translation", str(note_path)))
        return NoopReadmeResult(ok=True, note_path=Path(note_path), readme_zh_path=Path(note_path).parent / "README_ZH.md")


class BlockingReadmeSyncer:
    def __init__(self, tmp_path: Path):
        self.tmp_path = tmp_path
        self.started = threading.Event()
        self.release = threading.Event()
        self.calls = []

    def sync_from_remote(self, record, classification):
        self.started.set()
        self.release.wait(timeout=5)
        self.calls.append(("remote", record["url"]))
        note_path = self.tmp_path / "vault" / classification.category / classification.subcategory / classification.slug / "README.md"
        note_path.parent.mkdir(parents=True, exist_ok=True)
        note_path.write_text("# Remote Native README\n", encoding="utf-8")
        return NoopReadmeResult(ok=True, note_path=note_path)

    def sync_from_local_repo(self, record, classification, repo_path):
        return self.sync_from_remote(record, classification)


class FakeClassifier:
    def classify(self, metadata):
        title = metadata.get("title") or "Saved Resource"
        return ClassificationResult(
            resource_type=metadata.get("resource_type", "article"),
            title=title,
            summary=f"Summary for {title}",
            category="AI 工具",
            subcategory="Agent 框架",
            slug="acme-tool",
            tags=["agent", "llm"],
            save_reason="Good local reference.",
            confidence=0.88,
            status="ready",
        )


class FakeMetadataFetcher:
    def fetch(self, url):
        return {
            "url": url,
            "title": "Acme Tool",
            "description": "A fake tool for tests.",
            "resource_type": "github" if "github.com" in url else "article",
        }


class LowQualityClassifier:
    def classify(self, metadata):
        return ClassificationResult(
            resource_type="github",
            title="Untitled",
            summary="",
            category="00-Inbox",
            subcategory="\u5f85\u6574\u7406",
            slug="item",
            tags=[],
            save_reason="\u5f85\u8865\u5145\u4fdd\u5b58\u7406\u7531",
            confidence=0.0,
            status="needs_review",
        )


class NanobotMetadataFetcher:
    def fetch(self, url):
        return {
            "url": url,
            "resource_type": "github",
            "title": "HKUDS/nanobot",
            "description": '"nanobot: The Ultra-Lightweight Personal AI Agent"',
            "repo_owner": "HKUDS",
            "repo_name": "nanobot",
            "language": "Python",
            "topics": ["ai", "ai-agent", "llm", "openai", "codex"],
        }


class CountingMetadataFetcher:
    def __init__(self):
        self.calls = []

    def fetch(self, url):
        self.calls.append(url)
        return {
            "url": url,
            "title": "Acme Tool",
            "description": "A fake tool for tests.",
            "resource_type": "github",
        }


class InstantTranslator:
    def translate(self, markdown: str, progress=None) -> str:
        if progress:
            progress({"phase": "translating", "chunk": 1, "chunks": 1})
        return markdown.replace("English README", "中文 README")


def run_git(cwd: Path, *args: str) -> None:
    subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True)


def test_store_upserts_urls_after_normalization(tmp_path: Path):
    store = KnowledgeStore(tmp_path / "knowledge.db")

    first = store.upsert_url(" https://example.com/post/#section ")
    second = store.upsert_url("https://example.com/post")

    assert first["id"] == second["id"]
    assert store.count_items() == 1


def test_git_service_clones_then_pulls_local_repo(tmp_path: Path):
    remote = tmp_path / "remote.git"
    work = tmp_path / "work"
    remote.mkdir()
    work.mkdir()
    run_git(remote, "init", "--bare", "-b", "main")
    run_git(work, "init", "-b", "main")
    run_git(work, "config", "user.email", "test@example.com")
    run_git(work, "config", "user.name", "Test User")
    (work / "README.md").write_text("# Demo\n", encoding="utf-8")
    run_git(work, "add", "README.md")
    run_git(work, "commit", "-m", "Initial commit")
    run_git(work, "remote", "add", "origin", str(remote))
    run_git(work, "push", "-u", "origin", "main")

    service = GitService(tmp_path / "repos")
    first = service.sync_repo(str(remote), "demo-repo")
    second = service.sync_repo(str(remote), "demo-repo")

    assert first.action == "clone"
    assert second.action == "pull"
    assert (tmp_path / "repos" / "demo-repo" / "README.md").exists()


def test_git_service_replaces_broken_git_checkout(tmp_path: Path):
    remote = tmp_path / "remote.git"
    work = tmp_path / "work"
    remote.mkdir()
    work.mkdir()
    run_git(remote, "init", "--bare", "-b", "main")
    run_git(work, "init", "-b", "main")
    run_git(work, "config", "user.email", "test@example.com")
    run_git(work, "config", "user.name", "Test User")
    (work / "README.md").write_text("# Demo\n", encoding="utf-8")
    run_git(work, "add", "README.md")
    run_git(work, "commit", "-m", "Initial commit")
    run_git(work, "remote", "add", "origin", str(remote))
    run_git(work, "push", "-u", "origin", "main")
    broken = tmp_path / "repos" / "demo-repo"
    (broken / ".git").mkdir(parents=True)

    result = GitService(tmp_path / "repos").sync_repo(str(remote), "demo-repo")

    assert result.ok
    assert result.action == "reclone"
    assert (tmp_path / "repos" / "demo-repo" / "README.md").exists()
    assert list((tmp_path / "repos").glob("demo-repo.broken-*"))


def test_git_update_endpoint_syncs_vault_readme_from_repo(tmp_path: Path):
    remote = tmp_path / "remote.git"
    work = tmp_path / "work"
    remote.mkdir()
    work.mkdir()
    run_git(remote, "init", "--bare", "-b", "main")
    run_git(work, "init", "-b", "main")
    run_git(work, "config", "user.email", "test@example.com")
    run_git(work, "config", "user.name", "Test User")
    (work / "README.md").write_text("# Original README\n\nEnglish content.\n", encoding="utf-8")
    run_git(work, "add", "README.md")
    run_git(work, "commit", "-m", "Initial commit")
    run_git(work, "remote", "add", "origin", str(remote))
    run_git(work, "push", "-u", "origin", "main")
    settings = AppSettings(
        project_root=tmp_path,
        db_path=tmp_path / "data" / "knowledge.db",
        vault_root=tmp_path / "vault",
        repos_root=tmp_path / "repos",
    )
    app = create_app(
        settings=settings,
        classifier=FakeClassifier(),
        metadata_fetcher=FakeMetadataFetcher(),
        readme_syncer=ReadmeSyncService(VaultWriter(settings.vault_root), translator=None),
    )
    client = TestClient(app)
    store = KnowledgeStore(settings.db_path)
    item = store.upsert_url("https://github.com/acme/tool")
    store.save_classification(
        item["id"],
        {"url": "https://github.com/acme/tool"},
        ClassificationResult(
            resource_type="github",
            title="Acme Tool",
            summary="Summary.",
            category="开发工具",
            subcategory="CLI",
            slug="acme-tool",
            tags=["cli"],
            save_reason="Useful.",
            confidence=0.8,
            status="ready",
        ),
        tmp_path / "vault" / "old.md",
        repo_url=str(remote),
        clone_url=str(remote),
        repo_path=str(tmp_path / "repos" / "acme-tool"),
    )

    response = client.post(f"/api/git/update/{item['id']}")

    assert response.status_code == 200
    payload = response.json()["result"]
    assert payload["ok"]
    assert payload["readme_status"] == "readme: ok"
    readme = tmp_path / "vault" / "开发工具" / "CLI" / "acme-tool" / "README.md"
    assert readme.read_text(encoding="utf-8") == "# Original README\n\nEnglish content.\n"


def test_readme_backfill_syncs_existing_github_items_from_remote_when_repo_missing(tmp_path: Path):
    settings = AppSettings(
        project_root=tmp_path,
        db_path=tmp_path / "data" / "knowledge.db",
        vault_root=tmp_path / "vault",
        repos_root=tmp_path / "repos",
    )
    syncer = RecordingReadmeSyncer(tmp_path)
    app = create_app(settings=settings, classifier=FakeClassifier(), metadata_fetcher=FakeMetadataFetcher(), readme_syncer=syncer)
    client = TestClient(app)
    response = client.post("/api/links", json={"urls": "https://github.com/acme/tool"})
    item_id = response.json()["items"][0]["id"]
    syncer.calls.clear()
    generated_note = tmp_path / "vault" / "old" / "README.md"
    generated_note.parent.mkdir(parents=True)
    generated_note.write_text("---\ntitle: old\n---\n\n## 为什么值得保存\n", encoding="utf-8")
    KnowledgeStore(settings.db_path).update_item(
        item_id,
        {
            "note_path": str(generated_note),
            "repo_path": str(tmp_path / "repos" / "missing-repo"),
        },
    )

    backfill = client.post("/api/readme/backfill?wait=1")

    assert backfill.status_code == 200
    payload = backfill.json()
    assert payload["total"] == 1
    assert payload["updated"] == 1
    assert payload["results"][0]["source"] == "remote"
    assert syncer.calls == [("remote", "https://github.com/acme/tool")]
    item = KnowledgeStore(settings.db_path).get_item(item_id)
    assert Path(item["note_path"]).read_text(encoding="utf-8") == "# Remote Native README\n"


def test_readme_backfill_uses_local_repo_when_available(tmp_path: Path):
    settings = AppSettings(
        project_root=tmp_path,
        db_path=tmp_path / "data" / "knowledge.db",
        vault_root=tmp_path / "vault",
        repos_root=tmp_path / "repos",
    )
    syncer = RecordingReadmeSyncer(tmp_path)
    app = create_app(settings=settings, classifier=FakeClassifier(), metadata_fetcher=FakeMetadataFetcher(), readme_syncer=syncer)
    client = TestClient(app)
    response = client.post("/api/links", json={"urls": "https://github.com/acme/tool"})
    item_id = response.json()["items"][0]["id"]
    syncer.calls.clear()
    repo_path = tmp_path / "repos" / "acme-tool"
    repo_path.mkdir(parents=True)
    (repo_path / "README.md").write_text("# Native\n", encoding="utf-8")
    KnowledgeStore(settings.db_path).update_item(item_id, {"repo_path": str(repo_path)})

    backfill = client.post("/api/readme/backfill?wait=1")

    assert backfill.status_code == 200
    assert backfill.json()["results"][0]["source"] == "local"
    assert syncer.calls == [("local", str(repo_path))]


def test_readme_backfill_can_retry_only_failed_items(tmp_path: Path):
    settings = AppSettings(
        project_root=tmp_path,
        db_path=tmp_path / "data" / "knowledge.db",
        vault_root=tmp_path / "vault",
        repos_root=tmp_path / "repos",
    )
    syncer = RecordingReadmeSyncer(tmp_path)
    app = create_app(settings=settings, classifier=FakeClassifier(), metadata_fetcher=FakeMetadataFetcher(), readme_syncer=syncer)
    client = TestClient(app)
    response = client.post("/api/links", json={"urls": "https://github.com/acme/tool\nhttps://github.com/acme/other"})
    failed_id = response.json()["items"][0]["id"]
    ok_id = response.json()["items"][1]["id"]
    store = KnowledgeStore(settings.db_path)
    store.update_item(failed_id, {"error": "No remote README markdown found"})
    store.update_item(ok_id, {"error": ""})
    syncer.calls.clear()

    backfill = client.post("/api/readme/backfill?failed_only=1&wait=1")

    assert backfill.status_code == 200
    assert backfill.json()["total"] == 1
    assert syncer.calls == [("remote", "https://github.com/acme/tool")]


def test_readme_backfill_failed_only_retries_failed_translation_files(tmp_path: Path):
    settings = AppSettings(
        project_root=tmp_path,
        db_path=tmp_path / "data" / "knowledge.db",
        vault_root=tmp_path / "vault",
        repos_root=tmp_path / "repos",
    )
    syncer = RecordingReadmeSyncer(tmp_path)
    app = create_app(settings=settings, classifier=FakeClassifier(), metadata_fetcher=FakeMetadataFetcher(), readme_syncer=syncer)
    client = TestClient(app)
    response = client.post("/api/links", json={"urls": "https://github.com/acme/tool\nhttps://github.com/acme/other"})
    failed_id = response.json()["items"][0]["id"]
    ok_id = response.json()["items"][1]["id"]
    store = KnowledgeStore(settings.db_path)
    failed_note = tmp_path / "vault" / "failed" / "README.md"
    ok_note = tmp_path / "vault" / "ok" / "README.md"
    failed_note.parent.mkdir(parents=True)
    ok_note.parent.mkdir(parents=True)
    failed_note.write_text("# Failed\n", encoding="utf-8")
    ok_note.write_text("# OK\n", encoding="utf-8")
    (failed_note.parent / "README_ZH.md").write_text(
        "# README 中文翻译\n\n翻译失败：Llama.from_pretrained requires the huggingface-hub package.\n",
        encoding="utf-8",
    )
    (ok_note.parent / "README_ZH.md").write_text("# 中文 README\n", encoding="utf-8")
    store.update_item(failed_id, {"note_path": str(failed_note), "error": ""})
    store.update_item(ok_id, {"note_path": str(ok_note), "error": ""})
    syncer.calls.clear()

    backfill = client.post("/api/readme/backfill?failed_only=1&wait=1")

    assert backfill.status_code == 200
    assert backfill.json()["total"] == 1
    assert syncer.calls == [("translation", str(failed_note))]


def test_readme_backfill_default_runs_as_realtime_job(tmp_path: Path):
    settings = AppSettings(
        project_root=tmp_path,
        db_path=tmp_path / "data" / "knowledge.db",
        vault_root=tmp_path / "vault",
        repos_root=tmp_path / "repos",
    )
    syncer = BlockingReadmeSyncer(tmp_path)
    app = create_app(settings=settings, classifier=FakeClassifier(), metadata_fetcher=FakeMetadataFetcher(), readme_syncer=syncer)
    client = TestClient(app)
    store = KnowledgeStore(settings.db_path)
    item = store.upsert_url("https://github.com/acme/tool")
    store.save_classification(
        item["id"],
        {"url": "https://github.com/acme/tool"},
        ClassificationResult(
            resource_type="github",
            title="Acme Tool",
            summary="Summary.",
            category="开发工具",
            subcategory="CLI",
            slug="acme-tool",
            tags=["cli"],
            save_reason="Useful.",
            confidence=0.8,
            status="ready",
        ),
        tmp_path / "vault" / "old.md",
        repo_url="https://github.com/acme/tool",
        clone_url="https://github.com/acme/tool.git",
        repo_path=str(tmp_path / "repos" / "missing-repo"),
    )

    start = client.post("/api/readme/backfill")

    assert start.status_code == 200
    payload = start.json()
    assert payload["job_id"]
    assert payload["status"] == "running"
    assert payload["total"] == 1
    assert syncer.started.wait(timeout=2)
    running = client.get(f"/api/readme/jobs/{payload['job_id']}").json()
    assert running["status"] == "running"
    assert running["completed"] == 0

    syncer.release.set()
    completed = None
    for _ in range(20):
        completed = client.get(f"/api/readme/jobs/{payload['job_id']}").json()
        if completed["status"] == "completed":
            break
        time.sleep(0.05)

    assert completed is not None
    assert completed["status"] == "completed"
    assert completed["updated"] == 1
    assert completed["completed"] == 1
    assert completed["results"][0]["ok"] is True
    item = KnowledgeStore(settings.db_path).get_item(item["id"])
    assert Path(item["note_path"]).read_text(encoding="utf-8") == "# Remote Native README\n"


def test_readme_backfill_job_writes_final_translation_without_pending_placeholder(tmp_path: Path):
    settings = AppSettings(
        project_root=tmp_path,
        db_path=tmp_path / "data" / "knowledge.db",
        vault_root=tmp_path / "vault",
        repos_root=tmp_path / "repos",
    )
    repo = tmp_path / "repos" / "acme-tool"
    repo.mkdir(parents=True)
    (repo / "README.md").write_text("# English README\n\nUseful project.\n", encoding="utf-8")
    syncer = ReadmeSyncService(VaultWriter(settings.vault_root), translator=InstantTranslator(), background_translation=True)
    app = create_app(settings=settings, classifier=FakeClassifier(), metadata_fetcher=FakeMetadataFetcher(), readme_syncer=syncer)
    client = TestClient(app)
    store = KnowledgeStore(settings.db_path)
    item = store.upsert_url("https://github.com/acme/tool")
    store.save_classification(
        item["id"],
        {"url": "https://github.com/acme/tool"},
        ClassificationResult(
            resource_type="github",
            title="Acme Tool",
            summary="Summary.",
            category="开发工具",
            subcategory="CLI",
            slug="acme-tool",
            tags=["cli"],
            save_reason="Useful.",
            confidence=0.8,
            status="ready",
        ),
        tmp_path / "vault" / "old.md",
        repo_url="https://github.com/acme/tool",
        clone_url="https://github.com/acme/tool.git",
        repo_path=str(repo),
    )

    start = client.post("/api/readme/backfill")
    job_id = start.json()["job_id"]
    completed = None
    for _ in range(20):
        completed = client.get(f"/api/readme/jobs/{job_id}").json()
        if completed["status"] == "completed":
            break
        time.sleep(0.05)

    assert completed is not None
    assert completed["status"] == "completed"
    assert completed["results"][0]["ok"] is True
    note_path = Path(KnowledgeStore(settings.db_path).get_item(item["id"])["note_path"])
    translated = (note_path.parent / "README_ZH.md").read_text(encoding="utf-8")
    assert "中文 README" in translated
    assert "翻译生成中" not in translated


def test_api_ingests_lists_and_updates_items(tmp_path: Path):
    settings = AppSettings(
        project_root=tmp_path,
        db_path=tmp_path / "data" / "knowledge.db",
        vault_root=tmp_path / "vault",
        repos_root=tmp_path / "repos",
    )
    app = create_app(
        settings=settings,
        classifier=FakeClassifier(),
        metadata_fetcher=FakeMetadataFetcher(),
        readme_syncer=NoopReadmeSyncer(),
    )
    client = TestClient(app)

    response = client.post("/api/links", json={"urls": "https://github.com/acme/tool\nhttps://example.com/post"})
    assert response.status_code == 200
    payload = response.json()
    assert len(payload["items"]) == 2

    list_response = client.get("/api/items?q=acme")
    assert list_response.status_code == 200
    assert list_response.json()["total"] == 2

    item_id = payload["items"][0]["id"]
    patch_response = client.patch(
        f"/api/items/{item_id}",
        json={"category": "开发工具", "subcategory": "CLI", "tags": ["cli", "tools"]},
    )
    assert patch_response.status_code == 200
    assert patch_response.json()["item"]["category"] == "开发工具"
    assert (tmp_path / "vault" / "开发工具" / "CLI" / "acme-tool" / "README.md").exists()


def test_api_and_home_page_support_subcategory_filter(tmp_path: Path):
    settings = AppSettings(
        project_root=tmp_path,
        db_path=tmp_path / "data" / "knowledge.db",
        vault_root=tmp_path / "vault",
        repos_root=tmp_path / "repos",
    )
    app = create_app(
        settings=settings,
        classifier=FakeClassifier(),
        metadata_fetcher=FakeMetadataFetcher(),
        readme_syncer=NoopReadmeSyncer(),
    )
    client = TestClient(app)
    response = client.post("/api/links", json={"urls": "https://github.com/acme/tool\nhttps://example.com/post"})
    article_id = response.json()["items"][1]["id"]
    client.patch(
        f"/api/items/{article_id}",
        json={"category": "资料", "subcategory": "长文", "title": "Long Article"},
    )

    filtered = client.get("/api/items?subcategory=长文")
    resources = client.get("/resources?category=资料&subcategory=长文")

    assert filtered.status_code == 200
    assert filtered.json()["total"] == 1
    assert filtered.json()["items"][0]["title"] == "Long Article"
    assert resources.status_code == 200
    assert "resource-nav" in resources.text
    assert "长文" in resources.text
    assert "Long Article" in resources.text
    assert resources.text.count('<article class="resource-card">') == 1


def test_api_skips_duplicate_urls_without_refetching(tmp_path: Path):
    settings = AppSettings(
        project_root=tmp_path,
        db_path=tmp_path / "data" / "knowledge.db",
        vault_root=tmp_path / "vault",
        repos_root=tmp_path / "repos",
    )
    fetcher = CountingMetadataFetcher()
    app = create_app(settings=settings, classifier=FakeClassifier(), metadata_fetcher=fetcher, readme_syncer=NoopReadmeSyncer())
    client = TestClient(app)

    first = client.post(
        "/api/links",
        json={
            "urls": " https://github.com/acme/tool/#readme\n"
            "https://github.com/acme/tool\n"
            "https://github.com/acme/tool/"
        },
    )
    second = client.post("/api/links", json={"urls": "https://github.com/acme/tool"})

    assert first.status_code == 200
    assert len(first.json()["items"]) == 1
    assert first.json()["skipped_count"] == 2
    assert second.status_code == 200
    assert second.json()["items"] == []
    assert second.json()["skipped_count"] == 1
    assert fetcher.calls == ["https://github.com/acme/tool"]
    assert KnowledgeStore(settings.db_path).count_items() == 1


def test_api_moves_items_to_trash_and_restores_them(tmp_path: Path):
    settings = AppSettings(
        project_root=tmp_path,
        db_path=tmp_path / "data" / "knowledge.db",
        vault_root=tmp_path / "vault",
        repos_root=tmp_path / "repos",
    )
    app = create_app(settings=settings, classifier=FakeClassifier(), metadata_fetcher=FakeMetadataFetcher(), readme_syncer=NoopReadmeSyncer())
    client = TestClient(app)
    response = client.post("/api/links", json={"urls": "https://github.com/acme/tool\nhttps://example.com/post"})
    item_id = response.json()["items"][0]["id"]

    trash_response = client.delete(f"/api/items/{item_id}")

    assert trash_response.status_code == 200
    assert trash_response.json()["item"]["deleted_at"]
    assert client.get("/api/items").json()["total"] == 1
    trash_items = client.get("/api/items?trash=1").json()["items"]
    assert [item["id"] for item in trash_items] == [item_id]
    assert "https://github.com/acme/tool" not in client.get("/").text
    assert "https://github.com/acme/tool" in client.get("/trash").text

    restore_response = client.post(f"/api/items/{item_id}/restore")

    assert restore_response.status_code == 200
    assert restore_response.json()["item"]["deleted_at"] == ""
    assert client.get("/api/items").json()["total"] == 2
    assert client.get("/api/items?trash=1").json()["total"] == 0


def test_api_permanently_deletes_items_from_trash(tmp_path: Path):
    settings = AppSettings(
        project_root=tmp_path,
        db_path=tmp_path / "data" / "knowledge.db",
        vault_root=tmp_path / "vault",
        repos_root=tmp_path / "repos",
    )
    app = create_app(settings=settings, classifier=FakeClassifier(), metadata_fetcher=FakeMetadataFetcher(), readme_syncer=NoopReadmeSyncer())
    client = TestClient(app)
    response = client.post("/api/links", json={"urls": "https://github.com/acme/tool"})
    item_id = response.json()["items"][0]["id"]
    client.delete(f"/api/items/{item_id}")

    delete_response = client.delete(f"/api/items/{item_id}/permanent")

    assert delete_response.status_code == 200
    assert delete_response.json()["deleted"] is True
    assert client.get("/api/items").json()["total"] == 0
    assert client.get("/api/items?trash=1").json()["total"] == 0
    assert client.get(f"/items/{item_id}").status_code == 404


def test_ingest_repairs_low_quality_llm_result_with_github_metadata(tmp_path: Path):
    settings = AppSettings(
        project_root=tmp_path,
        db_path=tmp_path / "data" / "knowledge.db",
        vault_root=tmp_path / "vault",
        repos_root=tmp_path / "repos",
    )
    app = create_app(
        settings=settings,
        classifier=LowQualityClassifier(),
        metadata_fetcher=NanobotMetadataFetcher(),
        readme_syncer=NoopReadmeSyncer(),
    )
    client = TestClient(app)

    response = client.post("/api/links", json={"urls": "https://github.com/HKUDS/nanobot"})

    assert response.status_code == 200
    item = response.json()["items"][0]
    assert item["title"] == "HKUDS/nanobot"
    assert item["summary"] == '"nanobot: The Ultra-Lightweight Personal AI Agent"'
    assert item["category"] == "AI \u5de5\u5177"
    assert item["subcategory"] == "Agent \u6846\u67b6"
    assert item["status"] == "ready"
    assert item["slug"] == "hkuds-nanobot"
    assert item["tags"][:3] == ["ai", "ai-agent", "llm"]
    assert item["save_reason"] == "\u4ece\u8d44\u6e90\u5143\u4fe1\u606f\u81ea\u52a8\u8865\u5168\uff0c\u540e\u7eed\u53ef\u7ee7\u7eed\u8865\u5145\u4e2a\u4eba\u4f7f\u7528\u7b14\u8bb0\u3002"
    assert item["confidence"] == 0.35
    assert item["classification_source"] == "rule"
    assert item["classification_provider"] == ""
    assert item["classification_attempts"] == 0


def test_api_exposes_classification_trace_in_detail_page(tmp_path: Path):
    settings = AppSettings(
        project_root=tmp_path,
        db_path=tmp_path / "data" / "knowledge.db",
        vault_root=tmp_path / "vault",
        repos_root=tmp_path / "repos",
    )
    app = create_app(settings=settings, classifier=FakeClassifier(), metadata_fetcher=FakeMetadataFetcher(), readme_syncer=NoopReadmeSyncer())
    client = TestClient(app)

    response = client.post("/api/links", json={"urls": "https://github.com/acme/tool"})
    item = response.json()["items"][0]
    KnowledgeStore(settings.db_path).update_item(
        item["id"],
        {
            "classification_source": "ai",
            "classification_provider": "deepseek",
            "classification_model": "deepseek-v4-pro",
            "classification_attempts": 2,
            "classification_errors": ["first output was invalid"],
        },
    )

    api_response = client.get("/api/items")
    page_response = client.get(f"/items/{item['id']}")

    api_item = api_response.json()["items"][0]
    assert api_item["classification_source"] == "ai"
    assert api_item["classification_provider"] == "deepseek"
    assert api_item["classification_model"] == "deepseek-v4-pro"
    assert api_item["classification_attempts"] == 2
    assert api_item["classification_errors"] == ["first output was invalid"]
    assert "分类来源" in page_response.text
    assert "deepseek-v4-pro" in page_response.text


def test_web_pages_render_with_current_starlette_signature(tmp_path: Path):
    settings = AppSettings(
        project_root=tmp_path,
        db_path=tmp_path / "data" / "knowledge.db",
        vault_root=tmp_path / "vault",
        repos_root=tmp_path / "repos",
    )
    app = create_app(settings=settings, classifier=FakeClassifier(), metadata_fetcher=FakeMetadataFetcher(), readme_syncer=NoopReadmeSyncer())
    client = TestClient(app)

    home = client.get("/")
    resources = client.get("/resources")
    settings_page = client.get("/settings")

    assert home.status_code == 200
    assert "RepoVault" in home.text
    assert "global-nav" in home.text
    assert "product-tile-parchment" in home.text
    assert 'id="sync-readmes"' in home.text
    assert 'id="paste-links"' in home.text
    assert 'id="link-meter"' in home.text
    assert 'id="import-browser-history"' in home.text
    assert 'id="import-github-account"' in home.text
    assert "resource-grid" not in home.text
    assert resources.status_code == 200
    assert "resource-library" in resources.text
    assert "resource-nav" in resources.text
    assert "resource-toolbar" in resources.text
    assert 'id="search-suggestions"' in resources.text
    assert 'name="sort"' in resources.text
    assert '<select name="type"' not in resources.text
    assert '<select name="category"' not in resources.text
    assert 'id="link-form"' not in resources.text
    assert settings_page.status_code == 200
    assert "settings-form" in settings_page.text
    assert 'name="github_token"' in settings_page.text
    assert 'id="github-token-guide"' in settings_page.text
    assert 'id="github-validate"' in settings_page.text
    assert "Device Flow" not in settings_page.text
    assert "zdoc" in settings_page.text
    assert "modelscope_translation_model_id" not in settings_page.text
    assert "local_translation_api_base_url" not in settings_page.text
    assert "sub-nav-frosted" in settings_page.text
    assert "Hy-MT1.5-1.8B-1.25bit" not in settings_page.text


def test_startup_migrates_obsolete_angelslim_translation_settings(tmp_path: Path):
    settings = AppSettings(
        project_root=tmp_path,
        db_path=tmp_path / "data" / "knowledge.db",
        vault_root=tmp_path / "vault",
        repos_root=tmp_path / "repos",
    )
    store = KnowledgeStore(settings.db_path)
    store.save_settings(
        {
            "translation_provider": "angelslim",
            "local_translation_api_base_url": "http://127.0.0.1:8080/v1",
            "local_translation_api_model": "AngelSlim/Hy-MT1.5-1.8B-1.25bit-GGUF",
        }
    )

    app = create_app(settings=settings, classifier=FakeClassifier(), metadata_fetcher=FakeMetadataFetcher(), readme_syncer=NoopReadmeSyncer())
    client = TestClient(app)

    response = client.get("/api/settings")

    assert response.status_code == 200
    data = response.json()
    assert data["translation_provider"] == "zdoc"
    assert "local_translation_api_base_url" not in data
    assert KnowledgeStore(settings.db_path).get_settings()["translation_provider"] == "zdoc"
    assert "local_translation_api_base_url" not in KnowledgeStore(settings.db_path).get_settings()


def test_settings_api_masks_api_keys(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("DEEPSEEK_API_KEY", "secret-value")
    settings = AppSettings(
        project_root=tmp_path,
        db_path=tmp_path / "data" / "knowledge.db",
        vault_root=tmp_path / "vault",
        repos_root=tmp_path / "repos",
    )
    app = create_app(settings=settings, classifier=FakeClassifier(), metadata_fetcher=FakeMetadataFetcher(), readme_syncer=NoopReadmeSyncer())
    client = TestClient(app)

    response = client.get("/api/settings")

    assert response.status_code == 200
    data = response.json()
    assert data["api_keys"]["deepseek"] == "configured"
    assert "secret-value" not in str(data)
