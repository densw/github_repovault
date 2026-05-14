import sqlite3
import time
from pathlib import Path

from fastapi.testclient import TestClient

from app.config import AppSettings
from app.main import create_app
from app.services.classifier import ClassificationResult
from app.services.import_sources import BrowserHistoryImporter, GitHubAccountImporter, ImportCandidate


class SimpleClassifier:
    def classify(self, metadata):
        title = metadata.get("title") or metadata["url"]
        return ClassificationResult(
            resource_type="github",
            title=title,
            summary="Imported repository.",
            category="GitHub",
            subcategory="Imported",
            slug=title.lower().replace("/", "-").replace(" ", "-")[:80],
            tags=["github"],
            save_reason="Imported from a connected source.",
            confidence=0.8,
            status="ready",
        )


class SimpleFetcher:
    def __init__(self):
        self.calls = []

    def fetch(self, url):
        self.calls.append(url)
        return {"url": url, "title": url.rsplit("/", 2)[-2] + "/" + url.rsplit("/", 1)[-1], "resource_type": "github"}


class NoopReadmeSyncer:
    def sync_from_remote(self, record, classification):
        return type("Result", (), {"ok": False, "note_path": Path(""), "readme_zh_path": None, "error": ""})()

    def sync_from_local_repo(self, record, classification, repo_path):
        return self.sync_from_remote(record, classification)


class FakeGitHubResponse:
    def __init__(self, payload, headers=None):
        self._payload = payload
        self.headers = headers or {}

    def raise_for_status(self):
        return None

    def json(self):
        return self._payload


class FakeGitHubClient:
    configured = True

    def __init__(self):
        self.calls = []

    def get(self, path, timeout=30):
        self.calls.append(path)
        if path.startswith("/user/starred"):
            return FakeGitHubResponse(
                [
                    {"html_url": "https://github.com/acme/tool", "full_name": "acme/tool"},
                    {"html_url": "https://github.com/acme/watched", "full_name": "acme/watched"},
                ]
            )
        if path.startswith("/user/subscriptions"):
            return FakeGitHubResponse(
                [
                    {"html_url": "https://github.com/acme/tool", "full_name": "acme/tool"},
                    {"html_url": "https://github.com/acme/watched", "full_name": "acme/watched"},
                ]
            )
        if path.startswith("/user/repos"):
            return FakeGitHubResponse(
                [
                    {"html_url": "https://github.com/acme/forked", "full_name": "acme/forked", "fork": True},
                    {"html_url": "https://github.com/acme/original", "full_name": "acme/original", "fork": False},
                ]
            )
        raise AssertionError(f"Unexpected GitHub API path: {path}")


def test_browser_history_importer_extracts_canonical_github_repositories(tmp_path: Path):
    local_app_data = tmp_path / "Local"
    history = local_app_data / "Microsoft" / "Edge" / "User Data" / "Default" / "History"
    history.parent.mkdir(parents=True)
    with sqlite3.connect(history) as conn:
        conn.execute("CREATE TABLE urls (url TEXT, title TEXT, visit_count INTEGER, last_visit_time INTEGER)")
        conn.executemany(
            "INSERT INTO urls VALUES (?, ?, ?, ?)",
            [
                ("https://github.com/acme/tool/issues/1", "Issue", 9, 30),
                ("https://github.com/acme/tool", "Tool", 5, 20),
                ("https://github.com/acme/other/blob/main/README.md", "README", 4, 10),
                ("https://github.com/topics/python", "Topic", 20, 40),
                ("https://example.com/nope", "Nope", 99, 50),
            ],
        )

    result = BrowserHistoryImporter(local_app_data=local_app_data, app_data=tmp_path / "Roaming").collect_github_repositories(limit=10)

    assert [candidate.url for candidate in result["candidates"]] == [
        "https://github.com/acme/tool",
        "https://github.com/acme/other",
    ]
    assert result["sources"][0]["browser"] == "Edge"
    assert result["sources"][0]["profile"] == "Default"
    assert result["errors"] == []


def test_github_account_importer_collects_starred_watching_and_forked_repos():
    client = FakeGitHubClient()

    result = GitHubAccountImporter(client).collect_repositories(limit=10)

    assert [candidate.url for candidate in result["candidates"]] == [
        "https://github.com/acme/tool",
        "https://github.com/acme/watched",
        "https://github.com/acme/forked",
    ]
    assert "/user/starred?per_page=100" in client.calls
    assert "/user/subscriptions?per_page=100" in client.calls
    assert "/user/repos?per_page=100&type=owner&sort=updated" in client.calls


def test_browser_history_import_endpoint_ingests_and_skips_duplicates(tmp_path: Path, monkeypatch):
    settings = AppSettings(
        project_root=tmp_path,
        db_path=tmp_path / "data" / "knowledge.db",
        vault_root=tmp_path / "vault",
        repos_root=tmp_path / "repos",
    )
    fetcher = SimpleFetcher()

    class FakeBrowserHistoryImporter:
        def collect_github_repositories(self, limit=100):
            assert limit == 2
            return {
                "candidates": [
                    ImportCandidate(url="https://github.com/acme/tool", source="browser:Edge:Default"),
                    ImportCandidate(url="https://github.com/acme/tool", source="browser:Chrome:Default"),
                ],
                "sources": [{"browser": "Edge", "profile": "Default", "path": "History"}],
                "errors": [],
            }

    monkeypatch.setattr("app.main.BrowserHistoryImporter", FakeBrowserHistoryImporter)
    app = create_app(settings=settings, classifier=SimpleClassifier(), metadata_fetcher=fetcher, readme_syncer=NoopReadmeSyncer())
    client = TestClient(app)

    response = client.post("/api/import/browser-history?wait=1", json={"limit": 2})

    assert response.status_code == 200
    payload = response.json()
    assert payload["discovered_count"] == 2
    assert payload["added_count"] == 1
    assert payload["skipped_count"] == 1
    assert payload["source_count"] == 1
    assert fetcher.calls == ["https://github.com/acme/tool"]


def test_github_account_import_endpoint_uses_authenticated_account_sources(tmp_path: Path):
    settings = AppSettings(
        project_root=tmp_path,
        db_path=tmp_path / "data" / "knowledge.db",
        vault_root=tmp_path / "vault",
        repos_root=tmp_path / "repos",
    )
    fetcher = SimpleFetcher()
    app = create_app(settings=settings, classifier=SimpleClassifier(), metadata_fetcher=fetcher, readme_syncer=NoopReadmeSyncer())
    app.state.github_client = FakeGitHubClient()
    client = TestClient(app)

    response = client.post("/api/import/github?wait=1", json={"starred": True, "forks": True, "watching": True, "limit": 10})

    assert response.status_code == 200
    payload = response.json()
    assert payload["discovered_count"] == 3
    assert payload["added_count"] == 3
    assert payload["skipped_count"] == 0
    assert fetcher.calls == [
        "https://github.com/acme/tool",
        "https://github.com/acme/watched",
        "https://github.com/acme/forked",
    ]


def test_import_endpoint_returns_realtime_job_by_default(tmp_path: Path, monkeypatch):
    settings = AppSettings(
        project_root=tmp_path,
        db_path=tmp_path / "data" / "knowledge.db",
        vault_root=tmp_path / "vault",
        repos_root=tmp_path / "repos",
    )

    class FakeBrowserHistoryImporter:
        def collect_github_repositories(self, limit=100):
            return {
                "candidates": [ImportCandidate(url="https://github.com/acme/tool", source="browser:Edge:Default")],
                "sources": [{"browser": "Edge", "profile": "Default", "path": "History"}],
                "errors": [],
            }

    monkeypatch.setattr("app.main.BrowserHistoryImporter", FakeBrowserHistoryImporter)
    app = create_app(settings=settings, classifier=SimpleClassifier(), metadata_fetcher=SimpleFetcher(), readme_syncer=NoopReadmeSyncer())
    client = TestClient(app)

    started = client.post("/api/import/browser-history", json={"limit": 1})

    assert started.status_code == 200
    payload = started.json()
    assert payload["job_id"]
    assert payload["status"] in {"running", "completed"}
    completed = None
    for _ in range(20):
        completed = client.get(f"/api/import/jobs/{payload['job_id']}").json()
        if completed["status"] == "completed":
            break
        time.sleep(0.05)

    assert completed is not None
    assert completed["status"] == "completed"
    assert completed["added_count"] == 1
    assert completed["completed"] == 1
