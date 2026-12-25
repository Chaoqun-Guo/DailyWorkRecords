"""Declarative, plugin-local reset plans. No paths or callbacks from the client."""
from __future__ import annotations

import hashlib
import json
import re
import shutil
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field, StrictBool, ValidationError

from app.exceptions import AppError
from app.plugins.install_tx import PLUGIN_ID_RE
from app.utils.file_utils import atomic_write_text


class PluginTarget(BaseModel, extra="forbid"):
    id: str = Field(pattern=r"^[a-z0-9][a-z0-9-]{0,47}$")
    revision: str = Field(pattern=r"^[0-9a-f]{64}$")
    clear_definitions: StrictBool = False


class PluginDataSelection(BaseModel, extra="forbid"):
    id: Literal["plugins_data"]
    targets: list[PluginTarget] = Field(min_length=1)


class ResetPolicy(BaseModel, extra="forbid"):
    label: str = Field(min_length=1, max_length=80)
    # null preserves a file byte-for-byte. A mapping resets fields in each JSON row.
    keep: dict[str, dict[str, int | str | None] | None] = Field(min_length=1)


@dataclass
class Plan:
    root: Path
    keep: set[str]
    updates: dict[Path, str]

    def apply(self) -> int:
        if self.root.is_symlink() or self.root.parent.is_symlink():
            raise AppError("E-5003", "插件数据目录不能是符号链接", 409)
        if not self.root.exists():
            return 0
        changed = bool(self.updates)
        for path, value in self.updates.items():
            atomic_write_text(path, value)
        for child in self.root.iterdir():
            if child.name in self.keep:
                continue
            if child.is_symlink():
                raise AppError("E-5003", "插件数据存在符号链接，已停止", 409)
            if child.is_dir():
                shutil.rmtree(child)
            else:
                child.unlink()
            changed = True
        return int(changed)


def _catalog(manager):
    if manager is None:
        return {}
    result = {}
    for pid, entry in sorted(manager.scan_plugins().items()):
        if not PLUGIN_ID_RE.fullmatch(pid) or entry.get("load_error"):
            continue
        manifest = entry["manifest"]
        policy = None
        unavailable = False
        if "reset_policy" in manifest:
            try:
                policy = ResetPolicy.model_validate(manifest["reset_policy"], strict=True)
                if not policy.label.strip() or len({name.lower() for name in policy.keep}) != len(policy.keep):
                    raise ValueError
                if not all(re.fullmatch(r"[a-zA-Z0-9_-]+\.json", name) for name in policy.keep):
                    raise ValueError
            except (ValidationError, ValueError):
                unavailable = True
        identity = json.dumps([entry["source"], manifest], sort_keys=True)
        result[pid] = {
            "id": pid, "name": str(manifest.get("name") or pid),
            "revision": hashlib.sha256(identity.encode()).hexdigest(),
            "definitions": policy.label if policy and not unavailable else "",
            "unavailable": unavailable,
            "policy": policy,
        }
    return result


def preview_plugins(manager) -> list[dict]:
    return [{k: v for k, v in item.items() if k != "policy"} for item in _catalog(manager).values()]


def _prepare(root: Path, policy: ResetPolicy | None) -> Plan:
    if root.is_symlink() or root.parent.is_symlink() or (root.exists() and not root.is_dir()):
        raise AppError("E-5003", "插件数据目录异常，已停止", 409)
    if root.exists() and any(p.is_symlink() for p in root.rglob("*")):
        raise AppError("E-5003", "插件数据存在符号链接，已停止", 409)
    keep = policy.keep if policy else {}
    # A different spelling may alias a protected file on a case-insensitive volume.
    protected = {name.lower() for name in keep}
    if root.exists() and any(p.name.lower() in protected and p.name not in keep for p in root.iterdir()):
        raise AppError("E-5003", "插件保留文件大小写不匹配，已停止", 409)
    updates = {}
    for name, defaults in keep.items():
        path = root / name
        if not path.exists():
            continue
        if not path.is_file() or path.stat().st_nlink != 1:
            raise AppError("E-5003", "插件保留文件异常，已停止", 409)
        if defaults is None:
            continue
        try:
            rows = json.loads(path.read_text(encoding="utf-8"))
            if not isinstance(rows, list) or not all(isinstance(row, dict) for row in rows):
                raise ValueError
            changed = False
            for row in rows:
                for key, value in defaults.items():
                    if key in row and row[key] != value:
                        row[key] = value
                        changed = True
            if changed:
                updates[path] = json.dumps(rows, ensure_ascii=False, indent=2, allow_nan=False) + "\n"
        except (OSError, ValueError) as exc:
            raise AppError("E-5003", "插件定义文件异常，未执行初始化", 409) from exc
    return Plan(root, set(keep), updates)


def prepare_plugins(manager, targets: list[PluginTarget], data_root: Path) -> dict[str, Plan]:
    available = _catalog(manager)
    plans = {}
    for target in targets:
        item = available.get(target.id)
        if (not item or item["unavailable"] or item["revision"] != target.revision
                or target.id in plans or (target.clear_definitions and not item["policy"])):
            raise AppError("E-4007", "插件重复、不可用或清单已变更，请刷新预览重新选择", 409)
        policy = None if target.clear_definitions else item["policy"]
        plans[target.id] = _prepare(data_root / target.id, policy)
    return plans
