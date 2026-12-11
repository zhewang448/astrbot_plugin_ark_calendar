from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any
from uuid import uuid4


class JsonCache:
    def __init__(self, root: Path):
        self.root = root
        self.root.mkdir(parents=True, exist_ok=True)
        self.root = self.root.resolve()

    def path(self, name: str) -> Path:
        """返回位于缓存根目录内的缓存路径。"""
        if not isinstance(name, str) or not name or "\x00" in name:
            raise ValueError("缓存文件名无效")

        candidate = self.root / name
        try:
            resolved = candidate.resolve(strict=False)
            resolved.relative_to(self.root)
        except (OSError, ValueError) as exc:
            raise ValueError(f"缓存路径越界：{name!r}") from exc
        return resolved

    def load(self, name: str) -> Any | None:
        path = self.path(name)
        if not path.exists():
            return None
        try:
            return json.loads(path.read_text("utf-8"))
        except (OSError, ValueError):
            return None

    def load_state(self, name: str) -> dict[str, Any]:
        """Read durable state without treating an I/O failure as an empty file.

        Args:
            name: Local state filename.

        Returns:
            The stored mapping, or an empty mapping on first use.

        Raises:
            ValueError: The state is corrupt.
            OSError: A required state file could not be read.
        """
        path = self.path(name)
        try:
            data = json.loads(path.read_text("utf-8"))
        except FileNotFoundError:
            if self.path(f"{name}.bak").exists():
                raise ValueError(f"Missing state file with existing backup: {name}")
            return {}
        if not isinstance(data, dict):
            raise ValueError(f"Invalid state mapping: {name}")
        return data

    def save_state(self, name: str, data: dict[str, Any]) -> None:
        """Keep a recoverable previous generation before replacing durable state.

        Args:
            name: Local state filename.
            data: Already validated state.
        """
        previous = self.load_state(name)
        if previous:
            self.save(f"{name}.bak", previous)
        self.save(name, data)

    def save(self, name: str, data: Any) -> None:
        path = self.path(name)
        temporary = path.with_name(f".{path.name}.{uuid4().hex}.tmp")
        try:
            temporary.write_text(
                json.dumps(data, ensure_ascii=False, indent=2),
                "utf-8",
            )
            os.replace(temporary, path)
        finally:
            try:
                temporary.unlink(missing_ok=True)
            except OSError:
                pass
