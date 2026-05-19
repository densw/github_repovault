import base64
import os
from pathlib import Path

from fastapi.testclient import TestClient

from app.config import AppSettings
from app.main import create_app
from app.services.classifier import ClassificationResult
from app.services.metadata import MetadataFetcher
from app.services.readme_sync import ReadmeSyncService
from app.services.vault import VaultWriter


class NoopClassifier:
    def classify(self, metadata):
        return ClassificationResult(
            resource_type=metadata.get("resource_type", "github"),
            title=metadata.get("title", "acme/tool"),
            summary=metadata.get("description", ""),
            category="开发工具",
            subcategory="CLI",
            slug="acme-tool",
            tags=["cli"],
            save_reason="Useful.",
            confidence=0.9,
            status="ready",
        )


class NoopReadmeSyncer:
    def sync_from_remote(self, record, classification):
        return type("Result", (), {"ok": False, "note_path": Path(""), "readme_zh_path": None, "error": ""})()


class FakeGitHubClient:
    def __init__(self, payload):
        self.payload = payload
        self.calls = []

    def get_json(self, path, timeout=30):
        self.calls.append((path, timeout))
        return self.payload


def test_github_client_sends_bearer_token_for_api_requests(tmp_path: Path, monkeypatch):
    from app.services.github_auth import GitHubClient

    monkeypatch.setenv("GITHUB_TOKEN", "test-token")
    settings = AppSettings(project_root=tmp_path)
    calls = []

    class FakeResponse:
        ok = True
        status_code = 200
        headers = {"x-ratelimit-limit": "5000", "x-ratelimit-remaining": "4999", "x-ratelimit-reset": "1900000000"}
        text = "{}"

        def json(self):
            return {"full_name": "acme/tool"}

        def raise_for_status(self):
            return None

    def fake_get(url, headers=None, timeout=30):
        calls.append({"url": url, "headers": headers, "timeout": timeout})
        return FakeResponse()

    monkeypatch.setattr("app.services.github_auth.requests.get", fake_get)

    payload = GitHubClient(settings).get_json("/repos/acme/tool", timeout=7)

    assert payload["full_name"] == "acme/tool"
    assert calls[0]["url"] == "https://api.github.com/repos/acme/tool"
    assert calls[0]["timeout"] == 7
    assert calls[0]["headers"]["Authorization"] == "Bearer test-token"
    assert calls[0]["headers"]["Accept"] == "application/vnd.github+json"


def test_github_token_endpoint_updates_runtime_token_and_masks_settings(tmp_path: Path, monkeypatch):
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)
    settings = AppSettings(
        project_root=tmp_path,
        db_path=tmp_path / "data" / "knowledge.db",
        vault_root=tmp_path / "vault",
        repos_root=tmp_path / "repos",
    )
    app = create_app(settings=settings, classifier=NoopClassifier(), readme_syncer=NoopReadmeSyncer())
    client = TestClient(app)

    saved = client.post("/api/github/token", json={"token": "runtime-token"})
    settings_response = client.get("/api/settings")
    process_env_after_save = os.environ.get("GITHUB_TOKEN")
    cleared = client.delete("/api/github/token")

    assert saved.status_code == 200
    assert saved.json()["github"]["token"] == "configured"
    assert not (tmp_path / ".env").exists()
    assert process_env_after_save is None
    assert settings_response.json()["github"]["token"] == "configured"
    assert settings_response.json()["github_token_configured"] is True
    assert "runtime-token" not in str(settings_response.json())
    assert cleared.status_code == 200
    assert cleared.json()["github"]["token"] == "missing"
    assert not (tmp_path / ".env").exists()


def test_settings_update_accepts_runtime_github_token_without_persisting_it(tmp_path: Path, monkeypatch):
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)
    settings = AppSettings(
        project_root=tmp_path,
        db_path=tmp_path / "data" / "knowledge.db",
        vault_root=tmp_path / "vault",
        repos_root=tmp_path / "repos",
    )
    app = create_app(settings=settings, classifier=NoopClassifier(), readme_syncer=NoopReadmeSyncer())
    client = TestClient(app)

    response = client.put("/api/settings", json={"github_token": "runtime-token", "github_api_base_url": "https://api.github.com"})
    stored_settings = client.app.state.store.get_settings()

    assert response.status_code == 200
    assert response.json()["github"]["token"] == "configured"
    assert response.json()["github_token_configured"] is True
    assert "runtime-token" not in str(response.json())
    assert "github_token" not in stored_settings
    assert settings.github_token == "runtime-token"


def test_settings_token_guide_returns_personal_access_token_url(tmp_path: Path, monkeypatch):
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)
    settings = AppSettings(
        project_root=tmp_path,
        db_path=tmp_path / "data" / "knowledge.db",
        vault_root=tmp_path / "vault",
        repos_root=tmp_path / "repos",
    )
    app = create_app(settings=settings, classifier=NoopClassifier(), readme_syncer=NoopReadmeSyncer())
    client = TestClient(app)

    response = client.get("/api/settings/token-guide")

    assert response.status_code == 200
    assert response.json()["obtain_url"] == "https://github.com/settings/personal-access-tokens"
    assert "personal access token" in response.json()["token_type"]


def test_settings_validate_uses_runtime_github_token(tmp_path: Path, monkeypatch):
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)
    settings = AppSettings(
        project_root=tmp_path,
        db_path=tmp_path / "data" / "knowledge.db",
        vault_root=tmp_path / "vault",
        repos_root=tmp_path / "repos",
    )
    app = create_app(settings=settings, classifier=NoopClassifier(), readme_syncer=NoopReadmeSyncer())
    client = TestClient(app)
    calls = []

    class FakeResponse:
        ok = True
        status_code = 200
        headers = {"x-ratelimit-limit": "5000", "x-ratelimit-remaining": "4998", "x-ratelimit-reset": "1900000000"}
        text = '{"resources": {"core": {"limit": 5000, "remaining": 4998, "reset": 1900000000}}}'

        def json(self):
            return {"resources": {"core": {"limit": 5000, "remaining": 4998, "reset": 1900000000}}, "login": "octo"}

        def raise_for_status(self):
            return None

    def fake_get(url, headers=None, timeout=30):
        calls.append({"url": url, "headers": headers, "timeout": timeout})
        return FakeResponse()

    monkeypatch.setattr("app.services.github_auth.requests.get", fake_get)

    response = client.post("/api/settings/validate", json={"github_token": "validate-token"})

    assert response.status_code == 200
    assert response.json()["github"]["token"] == "configured"
    assert response.json()["status"]["rate"]["remaining"] == 4998
    assert calls[0]["url"] == "https://api.github.com/rate_limit"
    assert calls[0]["headers"]["Authorization"] == "Bearer validate-token"


def test_metadata_fetcher_uses_authenticated_github_client_for_repo_api():
    github_client = FakeGitHubClient(
        {
            "full_name": "acme/tool",
            "description": "A useful CLI.",
            "stargazers_count": 42,
            "language": "Python",
            "topics": ["cli", "agent"],
            "homepage": "https://example.com",
            "license": {"spdx_id": "MIT"},
        }
    )

    metadata = MetadataFetcher(timeout_seconds=11, github_client=github_client).fetch("https://github.com/acme/tool")

    assert metadata["title"] == "acme/tool"
    assert metadata["stars"] == 42
    assert metadata["license"] == "MIT"
    assert github_client.calls == [("/repos/acme/tool", 11)]


def test_readme_sync_uses_authenticated_github_client_for_readme_api(tmp_path: Path):
    payload = {
        "content": base64.b64encode(b"# Native README\n").decode(),
        "download_url": "https://raw.githubusercontent.com/acme/tool/main/README.md",
        "path": "README.md",
    }
    github_client = FakeGitHubClient(payload)
    service = ReadmeSyncService(VaultWriter(tmp_path / "vault"), translator=None, github_client=github_client)

    result = service.sync_from_remote({"url": "https://github.com/acme/tool"}, NoopClassifier().classify({"title": "acme/tool"}))

    assert result.ok
    assert result.note_path.read_text(encoding="utf-8") == "# Native README\n"
    assert github_client.calls == [("/repos/acme/tool/readme", 30)]
