#!/usr/bin/env python3
"""Host CLI for generating a new DailyWorkRecords plugin package under ./plugins/."""

from __future__ import annotations

import argparse
import importlib.util
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
GENERATOR_PATH = REPO_ROOT / "plugins" / "plugin-scaffold" / "backend" / "generator.py"


def _load_generator():
    spec = importlib.util.spec_from_file_location("dailyworkrecords_plugin_generator", GENERATOR_PATH)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"Cannot load generator module at {GENERATOR_PATH}")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


def main(argv: list[str] | None = None) -> int:
    gen = _load_generator()
    parser = argparse.ArgumentParser(description="生成标准 DailyWorkRecords 插件脚手架目录")
    parser.add_argument("--id", required=True, dest="plugin_id", help="插件 ID（kebab-case，如 focus-timer）")
    parser.add_argument("--name", required=True, help="插件中文/显示名称")
    parser.add_argument("--version", default="0.1.0", help="初始版本号（默认 0.1.0）")
    parser.add_argument("--author", default="local", help="作者署名（默认 local）")
    parser.add_argument("--description", default="", help="插件功能描述")
    parser.add_argument(
        "--preset",
        choices=sorted(gen.PRESETS.keys()),
        default="full",
        help="预设模板（full / dashboard-widget / scheduler-worker / frontend-only）",
    )
    parser.add_argument(
        "--perm",
        action="append",
        dest="permissions",
        default=None,
        help="额外或覆盖声明的权限（可重复传参）",
    )
    parser.add_argument("--route", default="", help="前端路由路径（默认与插件 ID 相同）")
    parser.add_argument("--icon", default="🧩", help="导航/卡片图标")
    parser.add_argument("--no-tests", action="store_true", help="不生成 pytest 测试模板")
    parser.add_argument("--overwrite", action="store_true", help="覆盖已有同名插件目录")
    parser.add_argument("--plugins-dir", default=str(REPO_ROOT / "plugins"), help="目标插件根目录")

    args = parser.parse_args(argv)
    preset = gen.PRESETS[args.preset]
    raw = {
        "plugin_id": args.plugin_id,
        "name": args.name,
        "version": args.version,
        "author": args.author,
        "description": args.description,
        "include_backend": preset["include_backend"],
        "include_frontend": preset["include_frontend"],
        "include_route": preset["include_route"],
        "include_widget": preset["include_widget"],
        "include_style": preset["include_style"],
        "include_tests": False if args.no_tests else preset["include_tests"],
        "permissions": args.permissions if args.permissions is not None else list(preset["permissions"]),
        "route_path": args.route or args.plugin_id,
        "nav_icon": args.icon,
    }

    try:
        spec = gen.validate_scaffold_spec(raw)
        written = gen.write_plugin_scaffold_to_dir(spec, Path(args.plugins_dir), overwrite=args.overwrite)
    except gen.ScaffoldValidationError as exc:
        print(f"错误: {exc}", file=sys.stderr)
        return 1

    print(f"已生成插件 '{spec.plugin_id}' ({len(written)} 个文件):")
    for path in written:
        print(f"  - {path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
