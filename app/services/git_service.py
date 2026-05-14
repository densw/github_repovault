from __future__ import annotations

import subprocess
import shutil
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path


@dataclass
class GitResult:
    ok: bool
    action: str
    repo_path: Path
    output: str


class GitService:
    def __init__(self, repos_root: Path):
        self.repos_root = Path(repos_root)
        self.repos_root.mkdir(parents=True, exist_ok=True)

    def sync_repo(self, repo_url: str, slug: str) -> GitResult:
        target = self.repos_root / slug
        if (target / ".git").exists():
            if not self._is_valid_checkout(target):
                backup = self._move_broken_checkout(target)
                completed = self._run(["git", "clone", repo_url, str(target)])
                output = _combined_output(completed)
                if backup:
                    output = f"Moved broken checkout to {backup}\n{output}".strip()
                return GitResult(completed.returncode == 0, "reclone", target, output)
            completed = self._run(["git", "-C", str(target), "pull", "--ff-only"])
            return GitResult(completed.returncode == 0, "pull", target, _combined_output(completed))
        if target.exists() and any(target.iterdir()):
            return GitResult(False, "skip", target, f"Target exists and is not an empty git repo: {target}")
        target.parent.mkdir(parents=True, exist_ok=True)
        completed = self._run(["git", "clone", repo_url, str(target)])
        return GitResult(completed.returncode == 0, "clone", target, _combined_output(completed))

    def _run(self, command: list[str]) -> subprocess.CompletedProcess[str]:
        return subprocess.run(command, capture_output=True, text=True, timeout=180)

    def _is_valid_checkout(self, target: Path) -> bool:
        completed = self._run(["git", "-C", str(target), "rev-parse", "--is-inside-work-tree"])
        return completed.returncode == 0 and completed.stdout.strip() == "true"

    def _move_broken_checkout(self, target: Path) -> Path:
        resolved_target = target.resolve()
        resolved_root = self.repos_root.resolve()
        resolved_target.relative_to(resolved_root)
        backup = target.with_name(f"{target.name}.broken-{datetime.now().strftime('%Y%m%d%H%M%S')}")
        shutil.move(str(target), str(backup))
        return backup


def _combined_output(completed: subprocess.CompletedProcess[str]) -> str:
    return "\n".join(part for part in [completed.stdout.strip(), completed.stderr.strip()] if part).strip()
