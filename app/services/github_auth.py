from __future__ import annotations

import os
from pathlib import Path
from typing import Any

import requests

from app.config import AppSettings, write_dotenv_values


USER_AGENT = "RepoVault/0.1"
DEVICE_GRANT_TYPE = "urn:ietf:params:oauth:grant-type:device_code"


class GitHubClient:
    def __init__(self, settings: AppSettings):
        self.settings = settings

    @property
    def token(self) -> str:
        return self.settings.github_token

    @property
    def configured(self) -> bool:
        return bool(self.token)

    def headers(self, accept: str = "application/vnd.github+json") -> dict[str, str]:
        headers = {
            "Accept": accept,
            "User-Agent": USER_AGENT,
            "X-GitHub-Api-Version": "2022-11-28",
        }
        if self.token:
            headers["Authorization"] = f"Bearer {self.token}"
        return headers

    def api_url(self, path: str) -> str:
        if path.startswith("http://") or path.startswith("https://"):
            return path
        return f"{self.settings.github_api_base_url.rstrip('/')}/{path.lstrip('/')}"

    def get(self, path: str, timeout: int = 30, accept: str = "application/vnd.github+json") -> requests.Response:
        return requests.get(self.api_url(path), headers=self.headers(accept), timeout=timeout)

    def get_json(self, path: str, timeout: int = 30) -> dict[str, Any]:
        response = self.get(path, timeout=timeout)
        response.raise_for_status()
        return response.json()

    def status(self) -> dict[str, Any]:
        result: dict[str, Any] = {
            "token": "configured" if self.token else "missing",
            "user": "",
            "rate": {},
            "error": "",
        }
        try:
            rate_response = self.get("/rate_limit", timeout=self.settings.request_timeout_seconds)
            result["rate"] = _rate_from_headers(rate_response)
            if rate_response.ok:
                core = (rate_response.json().get("resources") or {}).get("core") or {}
                result["rate"].update(
                    {
                        "limit": core.get("limit", result["rate"].get("limit")),
                        "remaining": core.get("remaining", result["rate"].get("remaining")),
                        "reset": core.get("reset", result["rate"].get("reset")),
                    }
                )
            else:
                result["error"] = _response_error(rate_response)
            if self.token:
                user_response = self.get("/user", timeout=self.settings.request_timeout_seconds)
                if user_response.ok:
                    result["user"] = user_response.json().get("login") or ""
                elif not result["error"]:
                    result["error"] = _response_error(user_response)
        except requests.RequestException as exc:
            result["error"] = str(exc)
        return result

    def start_device_flow(self) -> dict[str, Any]:
        if not self.settings.github_oauth_client_id:
            raise ValueError("GitHub OAuth Client ID is not configured")
        try:
            response = requests.post(
                "https://github.com/login/device/code",
                headers={"Accept": "application/json", "User-Agent": USER_AGENT},
                data={
                    "client_id": self.settings.github_oauth_client_id,
                    "scope": self.settings.github_oauth_scope,
                },
                timeout=self.settings.request_timeout_seconds,
            )
            response.raise_for_status()
            payload = response.json()
        except requests.RequestException as exc:
            raise ValueError(f"GitHub Device Flow request failed: {exc}") from exc
        except ValueError as exc:
            raise ValueError("GitHub Device Flow returned a non-JSON response") from exc
        return _validate_device_start_payload(payload)

    def poll_device_flow(self, device_code: str) -> dict[str, Any]:
        if not self.settings.github_oauth_client_id:
            raise ValueError("GitHub OAuth Client ID is not configured")
        try:
            response = requests.post(
                "https://github.com/login/oauth/access_token",
                headers={"Accept": "application/json", "User-Agent": USER_AGENT},
                data={
                    "client_id": self.settings.github_oauth_client_id,
                    "device_code": device_code,
                    "grant_type": DEVICE_GRANT_TYPE,
                },
                timeout=self.settings.request_timeout_seconds,
            )
            response.raise_for_status()
            return response.json()
        except requests.RequestException as exc:
            raise ValueError(f"GitHub Device Flow polling failed: {exc}") from exc
        except ValueError as exc:
            raise ValueError("GitHub Device Flow polling returned a non-JSON response") from exc


def save_github_token(project_root: Path, token: str) -> None:
    token = token.strip()
    if not token:
        raise ValueError("GitHub token is empty")
    write_dotenv_values(Path(project_root) / ".env", {"GITHUB_TOKEN": token})
    os.environ["GITHUB_TOKEN"] = token


def clear_github_token(project_root: Path) -> None:
    write_dotenv_values(Path(project_root) / ".env", {"GITHUB_TOKEN": ""})
    os.environ.pop("GITHUB_TOKEN", None)


def _rate_from_headers(response: requests.Response) -> dict[str, Any]:
    return {
        "limit": response.headers.get("x-ratelimit-limit", ""),
        "remaining": response.headers.get("x-ratelimit-remaining", ""),
        "reset": response.headers.get("x-ratelimit-reset", ""),
        "resource": response.headers.get("x-ratelimit-resource", ""),
    }


def _response_error(response: requests.Response) -> str:
    try:
        message = response.json().get("message") or response.text
    except ValueError:
        message = response.text
    return f"GitHub API {response.status_code}: {message}"


def _validate_device_start_payload(payload: dict[str, Any]) -> dict[str, Any]:
    if payload.get("error"):
        description = payload.get("error_description") or payload.get("error_uri") or payload["error"]
        raise ValueError(f"GitHub Device Flow failed: {description}")
    if not payload.get("verification_uri") and payload.get("verification_uri_complete"):
        payload["verification_uri"] = payload["verification_uri_complete"]
    required = ("device_code", "user_code", "verification_uri")
    missing = [key for key in required if not payload.get(key)]
    if missing:
        raise ValueError(f"GitHub Device Flow response is missing: {', '.join(missing)}")
    return payload
