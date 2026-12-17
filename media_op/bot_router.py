"""Multi-project, multi-bot Feishu router for a single local autoloop service."""

from __future__ import annotations

import json
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .feishu_card import FeishuClient


@dataclass(frozen=True)
class ProjectBotBinding:
    project: str
    workspace: Path
    app_id: str
    app_secret: str
    receive_id: str
    receive_id_type: str = "union_id"


class MultiBotRouter:
    """Routes outbound cards and inbound events across isolated project bots in one process."""

    def __init__(self, bindings: dict[str, ProjectBotBinding]) -> None:
        if not bindings:
            raise ValueError("At least one project bot binding is required")
        self.bindings = bindings
        self._by_app_id: dict[str, ProjectBotBinding] = {
            b.app_id: b for b in bindings.values() if b.app_id
        }

    @classmethod
    def from_config(cls, config_path: str | Path, environ: dict[str, str] | None = None) -> "MultiBotRouter":
        env = environ if environ is not None else dict(os.environ)
        raw = json.loads(Path(config_path).read_text(encoding="utf-8"))
        bindings: dict[str, ProjectBotBinding] = {}
        for name, cfg in (raw.get("projects") or {}).items():
            app_id = env.get(cfg.get("feishu_app_id_env", ""), "").strip()
            app_secret = env.get(cfg.get("feishu_app_secret_env", ""), "").strip()
            receive_id = env.get(cfg.get("receive_id_env", ""), "").strip()
            bindings[name] = ProjectBotBinding(
                project=name,
                workspace=Path(cfg["workspace"]),
                app_id=app_id,
                app_secret=app_secret,
                receive_id=receive_id,
                receive_id_type=str(cfg.get("receive_id_type") or "union_id"),
            )
        return cls(bindings)

    def get_client(self, project: str) -> FeishuClient:
        binding = self.bindings.get(project)
        if binding is None:
            raise KeyError(f"Unknown project: {project}")
        return FeishuClient(binding.app_id, binding.app_secret)

    def resolve_project_by_app_id(self, app_id: str) -> ProjectBotBinding:
        binding = self._by_app_id.get(app_id)
        if binding is None:
            raise KeyError(f"No project bound to Feishu app_id={app_id}")
        return binding
