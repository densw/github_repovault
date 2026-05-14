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

    monkeypatch.setenv("GITHUB_TOKEN", "ghp_test_token")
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
    assert calls[0]["headers"]["Authorization"] == "Bearer ghp_test_token"
    assert calls[0]["headers"]["Accept"] == "application/vnd.github+json"


def test_github_token_endpoint_writes_env_and_masks_settings(tmp_path: Path, monkeypatch):
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)
    settings = AppSettings(
        project_root=tmp_path,
        db_path=tmp_path / "data" / "knowledge.db",
        vault_root=tmp_path / "vault",
        repos_root=tmp_path / "repos",
    )
    app = create_app(settings=settings, classifier=NoopClassifier(), readme_syncer=NoopReadmeSyncer())
    client = TestClient(app)

    saved = client.post("/api/github/token", json={"token": "ghp_saved_token"})
    settings_response = client.get("/api/settings")
    env_after_save = (tmp_path / ".env").read_text(encoding="utf-8")
    process_env_after_save = os.environ.get("GITHUB_TOKEN")
    cleared = client.delete("/api/github/token")

    assert saved.status_code == 200
    assert saved.json()["github"]["token"] == "configured"
    assert env_after_save.splitlines() == ["GITHUB_TOKEN=ghp_saved_token"]
    assert process_env_after_save == "ghp_saved_token"
    assert settings_response.json()["github"]["token"] == "configured"
    assert "ghp_saved_token" not in str(settings_response.json())
    assert cleared.status_code == 200
    assert cleared.json()["github"]["token"] == "missing"
    assert "GITHUB_TOKEN" not in (tmp_path / ".env").read_text(encoding="utf-8")


def test_github_device_flow_stores_access_token(tmp_path: Path, monkeypatch):
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)
    settings = AppSettings(
        project_root=tmp_path,
        db_path=tmp_path / "data" / "knowledge.db",
        vault_root=tmp_path / "vault",
        repos_root=tmp_path / "repos",
    )
    app = create_app(settings=settings, classifier=NoopClassifier(), readme_syncer=NoopReadmeSyncer())
    client = TestClient(app)
    client.put("/api/settings", json={"github_oauth_client_id": "client-123"})
    posts = []

    class FakeResponse:
        def __init__(self, payload):
            self._payload = payload
            self.ok = True
            self.status_code = 200
            self.text = str(payload)

        def json(self):
            return self._payload

        def raise_for_status(self):
            return None

    def fake_post(url, headers=None, data=None, timeout=30):
        posts.append({"url": url, "headers": headers, "data": data, "timeout": timeout})
        if url.endswith("/login/device/code"):
            return FakeResponse(
                {
                    "device_code": "device-code",
                    "user_code": "ABCD-1234",
                    "verification_uri": "https://github.com/login/device",
                    "expires_in": 900,
                    "interval": 5,
                }
            )
        return FakeResponse({"access_token": "gho_device_token", "token_type": "bearer", "scope": "read:user"})

    monkeypatch.setattr("app.services.github_auth.requests.post", fake_post)

    start = client.post("/api/github/device/start")
    poll = client.post("/api/github/device/poll", json={"device_code": "device-code"})

    assert start.status_code == 200
    assert start.json()["user_code"] == "ABCD-1234"
    assert poll.status_code == 200
    assert poll.json()["authenticated"] is True
    assert poll.json()["github"]["token"] == "configured"
    assert posts[0]["data"]["client_id"] == "client-123"
    assert posts[1]["data"]["grant_type"] == "urn:ietf:params:oauth:grant-type:device_code"
    assert "GITHUB_TOKEN=gho_device_token" in (tmp_path / ".env").read_text(encoding="utf-8")


def test_github_device_flow_rejects_start_response_without_user_code(tmp_path: Path, monkeypatch):
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)
    settings = AppSettings(
        project_root=tmp_path,
        db_path=tmp_path / "data" / "knowledge.db",
        vault_root=tmp_path / "vault",
        repos_root=tmp_path / "repos",
    )
    app = create_app(settings=settings, classifier=NoopClassifier(), readme_syncer=NoopReadmeSyncer())
    client = TestClient(app)
    client.put("/api/settings", json={"github_oauth_client_id": "client-123"})

    class FakeResponse:
        ok = True
        status_code = 200
        text = "{}"

        def json(self):
            return {
                "error": "device_flow_disabled",
                "error_description": "Device Flow is not enabled for this OAuth App.",
            }

        def raise_for_status(self):
            return None

    monkeypatch.setattr("app.services.github_auth.requests.post", lambda *args, **kwargs: FakeResponse())

    response = client.post("/api/github/device/start")

    assert response.status_code == 400
    assert "Device Flow is not enabled" in response.json()["detail"]
    assert "user_code" not in str(response.json())


def test_github_device_flow_accepts_verification_uri_complete(tmp_path: Path, monkeypatch):
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)
    settings = AppSettings(
        project_root=tmp_path,
        db_path=tmp_path / "data" / "knowledge.db",
        vault_root=tmp_path / "vault",
        repos_root=tmp_path / "repos",
    )
    app = create_app(settings=settings, classifier=NoopClassifier(), readme_syncer=NoopReadmeSyncer())
    client = TestClient(app)
    client.put("/api/settings", json={"github_oauth_client_id": "client-123"})

    class FakeResponse:
        ok = True
        status_code = 200
        text = "{}"

        def json(self):
            return {
                "device_code": "device-code",
                "user_code": "ABCD-1234",
                "verification_uri_complete": "https://github.com/login/device?user_code=ABCD-1234",
                "expires_in": 900,
                "interval": 5,
            }

        def raise_for_status(self):
            return None

    monkeypatch.setattr("app.services.github_auth.requests.post", lambda *args, **kwargs: FakeResponse())

    response = client.post("/api/github/device/start")

    assert response.status_code == 200
    assert response.json()["verification_uri"] == "https://github.com/login/device?user_code=ABCD-1234"
    assert response.json()["user_code"] == "ABCD-1234"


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
