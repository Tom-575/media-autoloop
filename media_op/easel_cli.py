"""Shared subprocess bridge to cli-anything-easel."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
CLI_NAME = "cli-anything-easel"
FALLBACK_CLI_PATHS = (
    Path(r"E:\project\OPC\ai_media\services\easel\.venv\Scripts\cli-anything-easel.exe"),
    Path.home() / ".local" / "bin" / "cli-anything-easel.exe",
)


class EaselCliError(RuntimeError):
    def __init__(self, message: str, *, returncode: int | None = None, stdout: str = "", stderr: str = "") -> None:
        super().__init__(message)
        self.returncode = returncode
        self.stdout = stdout
        self.stderr = stderr


def resolve_cli_command() -> list[str]:
    found = shutil.which(CLI_NAME)
    if found:
        return [found]
    for candidate in FALLBACK_CLI_PATHS:
        if candidate.is_file():
            return [str(candidate)]
    raise FileNotFoundError(CLI_NAME + " not found on PATH or fallback locations")


def run_cli(args: list[str], *, timeout: float = 120.0, root: str | Path | None = None) -> Any:
    """Run cli-anything-easel with --json and return parsed JSON."""
    command = resolve_cli_command() + ["--json"]
    if root:
        command += ["--root", str(root)]
    command += list(args)
    env = dict(os.environ)
    env.setdefault("PYTHONIOENCODING", "utf-8")
    env.setdefault("PYTHONUTF8", "1")
    try:
        proc = subprocess.run(
            command,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            env=env,
        )
    except subprocess.TimeoutExpired as exc:
        raise EaselCliError(f"cli-anything-easel {' '.join(args)} timed out after {timeout:g}s") from exc
    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout or "").strip()
        try:
            parsed = json.loads(detail)
            if isinstance(parsed, dict) and parsed.get("error"):
                detail = str(parsed["error"])
        except ValueError:
            pass
        raise EaselCliError(
            f"cli-anything-easel {' '.join(args)} failed ({proc.returncode}): {detail[:500]}",
            returncode=proc.returncode,
            stdout=proc.stdout,
            stderr=proc.stderr,
        )
    stdout = proc.stdout.strip()
    if not stdout:
        return {}
    try:
        return json.loads(stdout)
    except ValueError as exc:
        raise EaselCliError(f"cli-anything-easel returned non-JSON: {stdout[:300]}", stdout=proc.stdout) from exc
