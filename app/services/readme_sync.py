from __future__ import annotations

import base64
import json
import re
import threading
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from inspect import signature
from pathlib import Path, PurePosixPath
from typing import Any
from urllib.parse import quote, urlparse

import requests
try:
    from huggingface_hub import hf_hub_download
except ImportError:  # pragma: no cover - exercised through runtime error path.
    hf_hub_download = None

from app.config import AppSettings
from app.services.classifier import ClassificationResult
from app.services.url_tools import parse_github_url
from app.services.vault import VaultWriter


README_CANDIDATES = [
    "README.md",
    "readme.md",
    "Readme.md",
]

ZH_README_CANDIDATES = [
    "README_ZH.md",
    "README.zh.md",
    "README_zh.md",
    "README-CN.md",
    "README_CN.md",
    "README.zh-CN.md",
    "README_zh-CN.md",
    "README-zh-CN.md",
    "README_zh_CN.md",
    "README-中文.md",
    "README_中文.md",
]


@dataclass
class ReadmeSyncResult:
    ok: bool
    note_path: Path
    readme_zh_path: Path | None = None
    source: str = ""
    zh_source: str = ""
    error: str = ""


class MarkdownTranslator:
    def __init__(self, settings: AppSettings):
        self.settings = settings
        self._local_llm: Any | None = None
        self._local_llm_lock = threading.Lock()
        self._modelscope_runtime: tuple[Any, Any, Any] | None = None
        self._modelscope_lock = threading.Lock()

    def translate(self, markdown: str, progress: Any | None = None) -> str:
        provider = (self.settings.translation_provider or "modelscope").lower()
        if provider == "modelscope":
            return self._translate_modelscope(markdown, progress=progress)
        if provider == "local":
            return self._translate_local(markdown)
        if provider == "disabled":
            raise RuntimeError("README translation is disabled")
        if self.settings.effective_provider == "deepseek":
            return self._translate_deepseek(markdown)
        if self.settings.effective_provider == "openai":
            return self._translate_openai(markdown)
        raise RuntimeError("No model provider configured for README translation")

    def _translate_local(self, markdown: str) -> str:
        chunks = _split_markdown(markdown, max_chars=3500)
        return "\n\n".join(self._translate_local_chunk(chunk) for chunk in chunks)

    def _translate_local_chunk(self, markdown: str) -> str:
        llm = self._local_model()
        response = llm.create_chat_completion(
            messages=[{"role": "user", "content": _local_translation_prompt(markdown)}],
            temperature=0,
            max_tokens=self.settings.local_translation_max_tokens,
            stream=False,
        )
        return _clean_local_translation(response["choices"][0]["message"]["content"])

    def _local_model(self) -> Any:
        if self._local_llm is not None:
            return self._local_llm
        with self._local_llm_lock:
            if self._local_llm is not None:
                return self._local_llm
            Llama = _import_llama_cpp()
            kwargs: dict[str, Any] = {
                "n_ctx": self.settings.local_translation_n_ctx,
                "verbose": False,
            }
            if self.settings.local_translation_n_threads:
                kwargs["n_threads"] = self.settings.local_translation_n_threads
            if self.settings.local_translation_model_path:
                self._local_llm = Llama(model_path=str(Path(self.settings.local_translation_model_path).expanduser()), **kwargs)
            else:
                self._local_llm = Llama(model_path=str(_download_local_translation_model(self.settings)), **kwargs)
            return self._local_llm

    def _translate_deepseek(self, markdown: str) -> str:
        chunks = _split_markdown(markdown)
        return "\n\n".join(self._translate_deepseek_chunk(chunk) for chunk in chunks)

    def _translate_deepseek_chunk(self, markdown: str) -> str:
        response = requests.post(
            f"{self.settings.deepseek_base_url.rstrip('/')}/chat/completions",
            headers={"Authorization": f"Bearer {self.settings.deepseek_api_key}", "Content-Type": "application/json"},
            json={
                "model": self.settings.deepseek_model,
                "messages": _translation_messages(markdown),
                "response_format": {"type": "json_object"},
                "max_tokens": 8000,
                "stream": False,
            },
            timeout=max(self.settings.request_timeout_seconds, 90),
        )
        response.raise_for_status()
        content = response.json()["choices"][0]["message"]["content"]
        return json.loads(content)["markdown"]

    def _translate_openai(self, markdown: str) -> str:
        chunks = _split_markdown(markdown)
        return "\n\n".join(self._translate_openai_chunk(chunk) for chunk in chunks)

    def _translate_openai_chunk(self, markdown: str) -> str:
        response = requests.post(
            f"{self.settings.openai_base_url.rstrip('/')}/responses",
            headers={"Authorization": f"Bearer {self.settings.openai_api_key}", "Content-Type": "application/json"},
            json={
                "model": self.settings.openai_model,
                "input": [
                    {"role": "developer", "content": _translation_messages(markdown)[0]["content"]},
                    {"role": "user", "content": _translation_messages(markdown)[1]["content"]},
                ],
                "max_output_tokens": 8000,
                "text": {
                    "format": {
                        "type": "json_schema",
                        "name": "markdown_translation",
                        "schema": {
                            "type": "object",
                            "additionalProperties": False,
                            "required": ["markdown"],
                            "properties": {"markdown": {"type": "string"}},
                        },
                        "strict": True,
                    }
                },
            },
            timeout=max(self.settings.request_timeout_seconds, 90),
        )
        response.raise_for_status()
        payload = response.json()
        text = payload.get("output_text", "")
        if not text:
            for item in payload.get("output", []):
                for content in item.get("content", []):
                    text = content.get("text", "")
                    if text:
                        break
        return json.loads(text)["markdown"]

    def _translate_modelscope(self, markdown: str, progress: Any | None = None) -> str:
        chunks = _split_markdown(markdown, max_chars=1200)
        translated: list[str] = []
        total = len(chunks)
        for index, chunk in enumerate(chunks, 1):
            if progress:
                progress({"phase": "translating", "chunk": index, "chunks": total})
            translated.append(self._translate_modelscope_chunk(chunk))
        return "\n\n".join(translated)

    def _translate_modelscope_chunk(self, markdown: str) -> str:
        tokenizer, model, torch = self._modelscope_model()
        prompt = _modelscope_translation_prompt(markdown)
        if hasattr(tokenizer, "apply_chat_template"):
            prompt = tokenizer.apply_chat_template(
                [{"role": "user", "content": prompt}],
                tokenize=False,
                add_generation_prompt=True,
            )
        inputs = tokenizer(prompt, return_tensors="pt")
        device = getattr(model, "device", None)
        if device is not None and hasattr(inputs, "to"):
            inputs = inputs.to(device)
        generate_kwargs = dict(inputs)
        input_len = _input_token_length(generate_kwargs.get("input_ids"))

        with torch.no_grad():
            generated = model.generate(
                **generate_kwargs,
                max_new_tokens=_translation_max_new_tokens(markdown, self.settings.local_translation_max_tokens),
                do_sample=False,
                **_generation_token_kwargs(tokenizer, model),
            )
        output_ids = generated[0]
        try:
            output_ids = output_ids[input_len:]
        except TypeError:
            pass
        return _clean_local_translation(_decode_modelscope_output(tokenizer, output_ids))

    def _modelscope_model(self) -> tuple[Any, Any, Any]:
        if self._modelscope_runtime is not None:
            return self._modelscope_runtime
        with self._modelscope_lock:
            if self._modelscope_runtime is not None:
                return self._modelscope_runtime
            snapshot_download, AutoTokenizer, AutoModelForCausalLM, torch = _import_modelscope_stack()
            model_dir = (
                Path(self.settings.modelscope_translation_model_dir).expanduser()
                if self.settings.modelscope_translation_model_dir
                else Path(
                    snapshot_download(
                        self.settings.modelscope_translation_model_id,
                        revision=self.settings.modelscope_translation_model_revision or "master",
                    )
                )
            )
            tokenizer = AutoTokenizer.from_pretrained(str(model_dir), trust_remote_code=True)
            model = AutoModelForCausalLM.from_pretrained(
                str(model_dir),
                device_map="auto",
                torch_dtype="auto",
                trust_remote_code=True,
            )
            evaluated = model.eval()
            if evaluated is not None:
                model = evaluated
            self._modelscope_runtime = (tokenizer, model, torch)
            return self._modelscope_runtime


class ReadmeSyncService:
    def __init__(
        self,
        vault_writer: VaultWriter,
        translator: Any | None = None,
        background_translation: bool = False,
        github_client: Any | None = None,
        progress_callback: Any | None = None,
    ):
        self.vault_writer = vault_writer
        self.translator = translator
        self.background_translation = background_translation
        self.github_client = github_client
        self.progress_callback = progress_callback
        self.translation_executor = ThreadPoolExecutor(max_workers=1) if background_translation else None

    def sync_from_local_repo(
        self,
        record: dict[str, Any],
        classification: ClassificationResult,
        repo_path: Path,
    ) -> ReadmeSyncResult:
        folder = self.vault_writer.resource_folder(classification)
        folder.mkdir(parents=True, exist_ok=True)
        note_path = folder / "README.md"
        readme_path = _find_readme(Path(repo_path), record.get("url", ""))
        if readme_path is None:
            return ReadmeSyncResult(False, note_path, error=f"No README markdown found in {repo_path}")

        original = readme_path.read_text(encoding="utf-8", errors="replace")
        note_path.write_text(original, encoding="utf-8")
        zh_path = None
        zh_error = ""
        try:
            zh_path = self._write_zh_readme(folder, original, readme_path.parent, readme_path)
        except Exception as exc:  # noqa: BLE001 - original README is still useful if translation fails.
            zh_error = f"README_ZH sync failed: {exc}"
        self.vault_writer.refresh_indexes()
        return ReadmeSyncResult(True, note_path, zh_path, source=str(readme_path), zh_source="local", error=zh_error)

    def sync_from_remote(
        self,
        record: dict[str, Any],
        classification: ClassificationResult,
    ) -> ReadmeSyncResult:
        folder = self.vault_writer.resource_folder(classification)
        folder.mkdir(parents=True, exist_ok=True)
        note_path = folder / "README.md"
        original = self._fetch_remote_readme(record.get("url", ""))
        if original is None:
            return ReadmeSyncResult(False, note_path, error="No remote README markdown found")
        note_path.write_text(original["content"], encoding="utf-8")
        zh_path = None
        zh_error = ""
        try:
            zh_content = self._fetch_remote_zh_readme(original)
            if _looks_chinese(original["content"]):
                zh_path = None
            elif zh_content:
                zh_path = folder / "README_ZH.md"
                zh_path.write_text(zh_content, encoding="utf-8")
            elif self.translator:
                zh_path = folder / "README_ZH.md"
                self._write_translation(zh_path, original["content"])
        except Exception as exc:  # noqa: BLE001 - original README is still useful if translation fails.
            zh_error = f"README_ZH sync failed: {exc}"
        self.vault_writer.refresh_indexes()
        return ReadmeSyncResult(True, note_path, zh_path, source=original["source"], zh_source="remote", error=zh_error)

    def retry_translation_from_note(self, note_path: Path) -> ReadmeSyncResult:
        note_path = Path(note_path)
        if not note_path.exists():
            return ReadmeSyncResult(False, note_path, error=f"README markdown not found: {note_path}")
        if not self.translator:
            return ReadmeSyncResult(False, note_path, error="README translation is disabled")
        original = note_path.read_text(encoding="utf-8", errors="replace")
        if _looks_chinese(original):
            return ReadmeSyncResult(True, note_path, None, source=str(note_path), zh_source="skipped")
        zh_path = note_path.parent / "README_ZH.md"
        try:
            self._write_translation(zh_path, original)
        except Exception as exc:  # noqa: BLE001 - keep retry visible to the user.
            return ReadmeSyncResult(False, note_path, zh_path, source=str(note_path), error=f"README_ZH sync failed: {exc}")
        return ReadmeSyncResult(True, note_path, zh_path, source=str(note_path), zh_source="retry")

    def _write_zh_readme(self, folder: Path, original: str, readme_dir: Path, readme_path: Path) -> Path | None:
        if _looks_chinese(original):
            return None
        linked = _find_linked_zh_markdown(original, readme_dir)
        candidate = linked or _find_chinese_readme(readme_dir, readme_path.parent)
        zh_path = folder / "README_ZH.md"
        if candidate:
            zh_path.write_text(candidate.read_text(encoding="utf-8", errors="replace"), encoding="utf-8")
            return zh_path
        if self.translator:
            self._write_translation(zh_path, original)
            return zh_path
        return None

    def _write_translation(self, zh_path: Path, original: str) -> None:
        if not self.background_translation:
            zh_path.write_text(self._translate(original), encoding="utf-8")
            return
        zh_path.write_text("# README 中文翻译\n\n翻译生成中，稍后自动更新。\n", encoding="utf-8")

        def run_translation() -> None:
            try:
                zh_path.write_text(self._translate(original), encoding="utf-8")
            except Exception as exc:  # noqa: BLE001 - keep original README and make failure visible.
                zh_path.write_text(f"# README 中文翻译\n\n翻译失败：{exc}\n", encoding="utf-8")

        if self.translation_executor:
            self.translation_executor.submit(run_translation)
        else:
            threading.Thread(target=run_translation, daemon=True).start()

    def _translate(self, original: str) -> str:
        translate = self.translator.translate
        try:
            parameters = signature(translate).parameters
        except (TypeError, ValueError):
            parameters = {}
        if self.progress_callback and "progress" in parameters:
            return translate(original, progress=self.progress_callback)
        return translate(original)

    def _fetch_remote_readme(self, url: str) -> dict[str, str] | None:
        github = parse_github_url(url)
        if github is None:
            return None
        blob = _parse_github_blob_path(url)
        if blob:
            owner, repo, ref, path = blob
            raw_url = _raw_github_url(owner, repo, ref, path)
            response = requests.get(raw_url, timeout=30)
            if response.ok:
                return {"content": response.text, "source": raw_url, "owner": owner, "repo": repo, "ref": ref, "path": path}
        try:
            if self.github_client:
                payload = self.github_client.get_json(f"/repos/{github.owner}/{github.repo}/readme", timeout=30)
            else:
                response = requests.get(
                    f"https://api.github.com/repos/{github.owner}/{github.repo}/readme",
                    headers={"Accept": "application/vnd.github+json", "User-Agent": "RepoVault/0.1"},
                    timeout=30,
                )
                if not response.ok:
                    return _fetch_raw_readme_candidates(github.owner, github.repo)
                payload = response.json()
        except requests.RequestException:
            return _fetch_raw_readme_candidates(github.owner, github.repo)
        content = base64.b64decode(payload["content"]).decode("utf-8", errors="replace")
        ref = payload.get("download_url", "").split(f"/{github.owner}/{github.repo}/", 1)[-1].split("/", 1)[0] or "HEAD"
        return {
            "content": content,
            "source": payload.get("download_url") or "",
            "owner": github.owner,
            "repo": github.repo,
            "ref": ref,
            "path": payload.get("path") or "README.md",
        }

    def _fetch_remote_zh_readme(self, original: dict[str, str]) -> str | None:
        for href in _markdown_links(original["content"]):
            content = _fetch_relative_raw(original, href)
            if content:
                return content
        base = PurePosixPath(original.get("path") or "README.md").parent
        for candidate in ZH_README_CANDIDATES:
            href = str(base / candidate) if str(base) != "." else candidate
            content = _fetch_relative_raw(original, href)
            if content:
                return content
        return None


def _find_readme(repo_path: Path, source_url: str = "") -> Path | None:
    blob = _parse_github_blob_path(source_url)
    if blob:
        path = repo_path / Path(blob[3])
        if path.exists() and path.suffix.lower() == ".md":
            return path
    for candidate in README_CANDIDATES:
        path = repo_path / candidate
        if path.exists():
            return path
    for path in repo_path.iterdir():
        if path.is_file() and path.name.lower() == "readme.md":
            return path
    return None


def _find_chinese_readme(readme_dir: Path, repo_root: Path) -> Path | None:
    for base in [readme_dir, repo_root]:
        for candidate in ZH_README_CANDIDATES:
            path = base / candidate
            if path.exists():
                return path
    return None


def _find_linked_zh_markdown(markdown: str, readme_dir: Path) -> Path | None:
    for href in _markdown_links(markdown):
        target = (readme_dir / href.split("#", 1)[0]).resolve()
        try:
            target.relative_to(readme_dir.parent.resolve())
        except ValueError:
            continue
        if target.exists() and target.suffix.lower() == ".md":
            return target
    return None


def _markdown_links(markdown: str) -> list[str]:
    tokens = ("中文", "简体", "繁體", "繁体", "chinese", "zh", "cn")
    links: list[str] = []
    for label, href in re.findall(r"\[([^\]]+)\]\(([^)]+)\)", markdown):
        clean_href = href.strip().strip("<>")
        path = clean_href.split("#", 1)[0].split("?", 1)[0]
        if not path.lower().endswith(".md"):
            continue
        haystack = f"{label} {clean_href}".lower()
        if any(token in haystack for token in tokens):
            links.append(clean_href)
    return links


def _is_zh_markdown_name(value: str) -> bool:
    lowered = value.lower()
    return lowered.endswith(".md") and any(token in lowered for token in ["zh", "cn", "chinese", "中文", "简体", "繁體"])


def _looks_chinese(markdown: str) -> bool:
    sample = re.sub(r"```.*?```", "", markdown, flags=re.S)
    chinese = len(re.findall(r"[\u4e00-\u9fff]", sample))
    latin = len(re.findall(r"[A-Za-z]", sample))
    return chinese >= 80 or (chinese > 0 and chinese / max(chinese + latin, 1) > 0.25)


def _parse_github_blob_path(url: str) -> tuple[str, str, str, str] | None:
    parsed = urlparse(url)
    if parsed.netloc.lower() != "github.com":
        return None
    parts = [part for part in parsed.path.split("/") if part]
    if len(parts) >= 5 and parts[2] == "blob":
        return parts[0], parts[1].removesuffix(".git"), parts[3], "/".join(parts[4:])
    return None


def _raw_github_url(owner: str, repo: str, ref: str, path: str) -> str:
    return f"https://raw.githubusercontent.com/{owner}/{repo}/{quote(ref)}/{quote(path)}"


def _fetch_raw_readme_candidates(owner: str, repo: str) -> dict[str, str] | None:
    for ref in ["main", "master", "develop", "dev"]:
        for candidate in README_CANDIDATES:
            raw_url = _raw_github_url(owner, repo, ref, candidate)
            response = requests.get(raw_url, timeout=30)
            if response.ok and not response.text.lstrip().startswith("404: Not Found"):
                return {"content": response.text, "source": raw_url, "owner": owner, "repo": repo, "ref": ref, "path": candidate}
    return None


def _fetch_relative_raw(original: dict[str, str], href: str) -> str | None:
    href = href.split("#", 1)[0]
    if href.startswith("http://") or href.startswith("https://"):
        response = requests.get(href, timeout=30)
        return response.text if response.ok else None
    base = PurePosixPath(original.get("path") or "README.md").parent
    path = str((base / href).as_posix())
    response = requests.get(
        _raw_github_url(original["owner"], original["repo"], original.get("ref") or "HEAD", path),
        timeout=30,
    )
    return response.text if response.ok else None


def _translation_messages(markdown: str) -> list[dict[str, str]]:
    system = (
        "你是严谨的 Markdown 技术文档翻译器。把英文 README 翻译为简体中文，必须保留原生 Markdown 排版布局。"
        "不要改代码块、表格结构、链接 URL、图片 URL、徽章、HTML 标签、frontmatter key、目录层级和列表缩进。"
        "只翻译自然语言文本。必须输出 JSON：{\"markdown\":\"...\"}。"
    )
    user = "请翻译下面 Markdown，并保持排版不变：\n\n" + markdown
    return [{"role": "system", "content": system}, {"role": "user", "content": user}]


def _local_translation_prompt(markdown: str) -> str:
    return (
        "把下面的 Markdown README 翻译成简体中文。保持 Markdown 排版、标题层级、表格列数、列表缩进、"
        "链接 URL、图片 URL、徽章、HTML 标签、代码块和 frontmatter key 不变。只输出翻译后的 Markdown，"
        "不要解释，不要包裹代码围栏。\n\n"
        f"{markdown}"
    )


def _modelscope_translation_prompt(markdown: str) -> str:
    return (
        "Translate this Markdown README into Simplified Chinese. Preserve the original Markdown structure exactly: "
        "heading levels, tables, list indentation, blockquotes, badges, image URLs, links, HTML tags, code blocks, "
        "frontmatter keys, and relative paths. Translate natural-language prose only. Return only the translated "
        "Markdown, with no explanations and no fenced wrapper.\n\n"
        f"{markdown}"
    )


def _clean_local_translation(text: str) -> str:
    cleaned = text.strip()
    if cleaned.startswith("```markdown"):
        cleaned = cleaned.removeprefix("```markdown").strip()
    if cleaned.startswith("```"):
        cleaned = cleaned.removeprefix("```").strip()
    if cleaned.endswith("```"):
        cleaned = cleaned.removesuffix("```").strip()
    return cleaned


def _input_token_length(input_ids: Any) -> int:
    shape = getattr(input_ids, "shape", None)
    if shape is not None and len(shape) > 0:
        return int(shape[-1])
    try:
        first = input_ids[0]
    except (TypeError, KeyError, IndexError):
        return 0
    try:
        return len(first)
    except TypeError:
        return 0


def _translation_max_new_tokens(markdown: str, configured_limit: int) -> int:
    estimated = int(len(markdown) * 0.9) + 160
    return min(max(384, estimated), max(configured_limit, 384))


def _generation_token_kwargs(tokenizer: Any, model: Any) -> dict[str, Any]:
    config = getattr(model, "generation_config", None) or getattr(model, "config", None)
    kwargs: dict[str, Any] = {}
    eos_token_id = getattr(config, "eos_token_id", None) or getattr(tokenizer, "eos_token_id", None)
    pad_token_id = getattr(config, "pad_token_id", None) or getattr(tokenizer, "pad_token_id", None)
    if eos_token_id is not None:
        kwargs["eos_token_id"] = eos_token_id
    if pad_token_id is not None:
        kwargs["pad_token_id"] = pad_token_id
    return kwargs


def _decode_modelscope_output(tokenizer: Any, output_ids: Any) -> str:
    try:
        return tokenizer.decode(output_ids, skip_special_tokens=True, clean_up_tokenization_spaces=False)
    except TypeError:
        return tokenizer.decode(output_ids, skip_special_tokens=True)


def _import_modelscope_stack() -> tuple[Any, Any, Any, Any]:
    try:
        from modelscope import snapshot_download
        from transformers import AutoModelForCausalLM, AutoTokenizer
        import torch
    except ImportError as exc:
        raise RuntimeError(
            "ModelScope README translation needs modelscope, transformers, torch, and accelerate. "
            "Run: py -m pip install -r requirements.txt"
        ) from exc
    return snapshot_download, AutoTokenizer, AutoModelForCausalLM, torch


def _import_llama_cpp() -> Any:
    try:
        from llama_cpp import Llama
    except ImportError as exc:
        raise RuntimeError(
            "本地 README 翻译需要 llama-cpp-python。请先安装：pip install llama-cpp-python，"
            "或在设置页把 README 翻译模式切到 api/disabled。"
        ) from exc
    return Llama


def _download_local_translation_model(settings: AppSettings) -> Path:
    if hf_hub_download is None:
        raise RuntimeError(
            "本地 README 翻译需要 huggingface-hub。请先安装：pip install huggingface-hub，"
            "或在设置页填写 LOCAL_TRANSLATION_MODEL_PATH 指向本地 .gguf 文件。"
        )
    repo_dir = re.sub(r"[^A-Za-z0-9_.-]+", "-", settings.local_translation_model_repo).strip("-")
    local_dir = settings.project_root / "models" / repo_dir
    local_dir.mkdir(parents=True, exist_ok=True)
    return Path(
        hf_hub_download(
            repo_id=settings.local_translation_model_repo,
            filename=settings.local_translation_model_filename,
            local_dir=str(local_dir),
        )
    )


def _split_markdown(markdown: str, max_chars: int = 12000) -> list[str]:
    if len(markdown) <= max_chars:
        return [markdown]
    chunks: list[str] = []
    current: list[str] = []
    current_len = 0
    for block in re.split(r"(\n(?=##?#+\s))", markdown):
        if len(block) > max_chars:
            if current:
                chunks.append("".join(current).strip())
                current = []
                current_len = 0
            chunks.extend(_split_oversized_markdown_block(block, max_chars))
            continue
        if current_len + len(block) > max_chars and current:
            chunks.append("".join(current).strip())
            current = []
            current_len = 0
        current.append(block)
        current_len += len(block)
    if current:
        chunks.append("".join(current).strip())
    return [chunk for chunk in chunks if chunk]


def _split_oversized_markdown_block(block: str, max_chars: int) -> list[str]:
    chunks: list[str] = []
    current: list[str] = []
    current_len = 0
    for part in re.split(r"(\n\s*\n)", block):
        if len(part) > max_chars:
            if current:
                chunks.append("".join(current).strip())
                current = []
                current_len = 0
            chunks.extend(_split_long_text(part, max_chars))
            continue
        if current_len + len(part) > max_chars and current:
            chunks.append("".join(current).strip())
            current = []
            current_len = 0
        current.append(part)
        current_len += len(part)
    if current:
        chunks.append("".join(current).strip())
    return [chunk for chunk in chunks if chunk]


def _split_long_text(text: str, max_chars: int) -> list[str]:
    chunks: list[str] = []
    current: list[str] = []
    current_len = 0
    for line in text.splitlines(keepends=True):
        if len(line) > max_chars:
            if current:
                chunks.append("".join(current).strip())
                current = []
                current_len = 0
            chunks.extend(line[index : index + max_chars].strip() for index in range(0, len(line), max_chars))
            continue
        if current_len + len(line) > max_chars and current:
            chunks.append("".join(current).strip())
            current = []
            current_len = 0
        current.append(line)
        current_len += len(line)
    if current:
        chunks.append("".join(current).strip())
    return [chunk for chunk in chunks if chunk]
