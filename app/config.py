from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any


def _project_root() -> Path:
    return Path(__file__).resolve().parents[1]


def _normalize_translation_provider(provider: str) -> str:
    provider = (provider or "modelscope").lower()
    if provider == "angelslim":
        return "modelscope"
    return provider


def load_dotenv(path: Path) -> None:
    if not path.exists():
        return
    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        os.environ.setdefault(key, value)


def write_dotenv_values(path: Path, values: dict[str, str]) -> None:
    existing_lines = path.read_text(encoding="utf-8").splitlines() if path.exists() else []
    pending = {key: value for key, value in values.items()}
    output: list[str] = []
    for raw_line in existing_lines:
        stripped = raw_line.strip()
        if not stripped or stripped.startswith("#") or "=" not in raw_line:
            output.append(raw_line)
            continue
        key, _ = raw_line.split("=", 1)
        key = key.strip()
        if key not in pending:
            output.append(raw_line)
            continue
        value = pending.pop(key)
        if value:
            output.append(f"{key}={value}")
    for key, value in pending.items():
        if value:
            output.append(f"{key}={value}")
    path.write_text(("\n".join(output).rstrip() + "\n") if output else "", encoding="utf-8")


@dataclass
class AppSettings:
    project_root: Path = field(default_factory=_project_root)
    db_path: Path | None = None
    vault_root: Path | None = None
    repos_root: Path | None = None
    provider: str = "auto"
    openai_model: str = "gpt-5.5"
    deepseek_model: str = "deepseek-v4-pro"
    openai_base_url: str = "https://api.openai.com/v1"
    deepseek_base_url: str = "https://api.deepseek.com"
    github_api_base_url: str = "https://api.github.com"
    github_oauth_client_id: str = ""
    github_oauth_scope: str = "read:user public_repo"
    translation_provider: str = "modelscope"
    modelscope_translation_model_id: str = "AngelSlim/Hy-MT1.5-1.8B-1.25bit"
    modelscope_translation_model_revision: str = "master"
    modelscope_translation_model_dir: str = ""
    local_translation_model_repo: str = "AngelSlim/Hy-MT1.5-1.8B-1.25bit-GGUF"
    local_translation_model_filename: str = "Hy-MT1.5-1.8B-1.25bit.gguf"
    local_translation_model_path: str = ""
    local_translation_n_ctx: int = 8192
    local_translation_n_threads: int = 0
    local_translation_max_tokens: int = 4096
    request_timeout_seconds: int = 25
    classification_max_attempts: int = 3
    classification_min_confidence: float = 0.55

    def __post_init__(self) -> None:
        self.project_root = Path(self.project_root)
        load_dotenv(self.project_root / ".env")
        self.db_path = Path(self.db_path or self.project_root / "data" / "knowledge.db")
        self.vault_root = Path(self.vault_root or self.project_root / "vault")
        self.repos_root = Path(self.repos_root or self.project_root / "repos")
        self.openai_model = os.getenv("OPENAI_MODEL", self.openai_model)
        self.deepseek_model = os.getenv("DEEPSEEK_MODEL", self.deepseek_model)
        self.github_api_base_url = os.getenv("GITHUB_API_BASE_URL", self.github_api_base_url)
        self.github_oauth_client_id = os.getenv("GITHUB_OAUTH_CLIENT_ID", self.github_oauth_client_id)
        self.github_oauth_scope = os.getenv("GITHUB_OAUTH_SCOPE", self.github_oauth_scope)
        self.translation_provider = _normalize_translation_provider(os.getenv("TRANSLATION_PROVIDER", self.translation_provider))
        self.modelscope_translation_model_id = os.getenv(
            "MODELSCOPE_TRANSLATION_MODEL_ID",
            self.modelscope_translation_model_id,
        )
        self.modelscope_translation_model_revision = os.getenv(
            "MODELSCOPE_TRANSLATION_MODEL_REVISION",
            self.modelscope_translation_model_revision,
        )
        self.modelscope_translation_model_dir = os.getenv(
            "MODELSCOPE_TRANSLATION_MODEL_DIR",
            self.modelscope_translation_model_dir,
        )
        self.local_translation_model_repo = os.getenv("LOCAL_TRANSLATION_MODEL_REPO", self.local_translation_model_repo)
        self.local_translation_model_filename = os.getenv(
            "LOCAL_TRANSLATION_MODEL_FILENAME",
            self.local_translation_model_filename,
        )
        self.local_translation_model_path = os.getenv("LOCAL_TRANSLATION_MODEL_PATH", self.local_translation_model_path)

    def ensure_directories(self) -> None:
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.vault_root.mkdir(parents=True, exist_ok=True)
        self.repos_root.mkdir(parents=True, exist_ok=True)

    def apply_overrides(self, values: dict[str, Any]) -> None:
        for key in (
            "provider",
            "openai_model",
            "deepseek_model",
            "openai_base_url",
            "deepseek_base_url",
            "github_api_base_url",
            "github_oauth_client_id",
            "github_oauth_scope",
            "translation_provider",
            "modelscope_translation_model_id",
            "modelscope_translation_model_revision",
            "modelscope_translation_model_dir",
            "local_translation_model_repo",
            "local_translation_model_filename",
            "local_translation_model_path",
            "local_translation_n_ctx",
            "local_translation_n_threads",
            "local_translation_max_tokens",
            "request_timeout_seconds",
            "classification_max_attempts",
            "classification_min_confidence",
        ):
            if key in values and values[key] not in (None, ""):
                setattr(self, key, values[key])
        if values.get("vault_root"):
            self.vault_root = Path(values["vault_root"])
        if values.get("repos_root"):
            self.repos_root = Path(values["repos_root"])
        self.translation_provider = _normalize_translation_provider(self.translation_provider)
        self.ensure_directories()

    @property
    def deepseek_api_key(self) -> str:
        return os.getenv("DEEPSEEK_API_KEY", "")

    @property
    def openai_api_key(self) -> str:
        return os.getenv("OPENAI_API_KEY", "")

    @property
    def github_token(self) -> str:
        return os.getenv("GITHUB_TOKEN", "")

    @property
    def effective_provider(self) -> str:
        provider = (self.provider or "auto").lower()
        if provider == "auto":
            if self.deepseek_api_key:
                return "deepseek"
            if self.openai_api_key:
                return "openai"
            return "offline"
        if provider == "deepseek" and self.deepseek_api_key:
            return "deepseek"
        if provider == "openai" and self.openai_api_key:
            return "openai"
        return "offline"

    def public_dict(self) -> dict[str, Any]:
        return {
            "project_root": str(self.project_root),
            "db_path": str(self.db_path),
            "vault_root": str(self.vault_root),
            "repos_root": str(self.repos_root),
            "provider": self.provider,
            "effective_provider": self.effective_provider,
            "openai_model": self.openai_model,
            "deepseek_model": self.deepseek_model,
            "openai_base_url": self.openai_base_url,
            "deepseek_base_url": self.deepseek_base_url,
            "github_api_base_url": self.github_api_base_url,
            "github_oauth_client_id": self.github_oauth_client_id,
            "github_oauth_scope": self.github_oauth_scope,
            "translation_provider": self.translation_provider,
            "modelscope_translation_model_id": self.modelscope_translation_model_id,
            "modelscope_translation_model_revision": self.modelscope_translation_model_revision,
            "modelscope_translation_model_dir": self.modelscope_translation_model_dir,
            "local_translation_model_repo": self.local_translation_model_repo,
            "local_translation_model_filename": self.local_translation_model_filename,
            "local_translation_model_path": self.local_translation_model_path,
            "local_translation_n_ctx": self.local_translation_n_ctx,
            "local_translation_n_threads": self.local_translation_n_threads,
            "local_translation_max_tokens": self.local_translation_max_tokens,
            "request_timeout_seconds": self.request_timeout_seconds,
            "classification_max_attempts": self.classification_max_attempts,
            "classification_min_confidence": self.classification_min_confidence,
            "api_keys": {
                "deepseek": "configured" if self.deepseek_api_key else "missing",
                "openai": "configured" if self.openai_api_key else "missing",
            },
            "github": {
                "token": "configured" if self.github_token else "missing",
                "oauth_client": "configured" if self.github_oauth_client_id else "missing",
                "oauth_scope": self.github_oauth_scope,
                "api_base_url": self.github_api_base_url,
            },
        }
