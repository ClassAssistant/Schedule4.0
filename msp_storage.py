"""MSP 数据放在哪：跟着启动器走，独立运行时跟着课表走。

规则（2026-12 更新）：

    在启动器里（`<启动器>/plugins/schedule`，且 `<启动器>/msp_paths.py` 存在）
        <启动器>/.msp/schedule/
            nodes/          节点声明（实际由启动器的 msp_paths.nodes_dir() 决定）
            catalog.json    对外工具 / 信号清单
            settings.json   MSP 开关

    独立运行（课表自己双击启动，或放在别的目录）
        <课表>/.msp/
            nodes/
            catalog.json
            settings.json

旧版本把清单放在 `<课表>/Config/msp/catalog.json`、开关放在 `<课表>/Config/msp.json`，
第一次访问新路径时会自动迁移过去（老文件保留，作为新装默认模板）。
"""
from __future__ import annotations

import json
import shutil
import sys
from pathlib import Path
from typing import Optional

#: 课表插件自己的目录
PLUGIN_DIR: Path = Path(__file__).resolve().parent


def launcher_root() -> Optional[Path]:
    """若课表跑在课堂助手启动器的插件目录里，返回启动器根目录。"""
    try:
        base = PLUGIN_DIR.parents[1]          # <启动器>/plugins/schedule → <启动器>
    except IndexError:
        return None
    # 启动器根目录的特征：有 msp_paths.py（节点目录的唯一约定）
    if (base / 'msp_paths.py').is_file():
        return base
    return None


def in_launcher() -> bool:
    """当前是否作为启动器插件运行。"""
    return launcher_root() is not None


def msp_root() -> Path:
    """MSP 数据根目录：启动器里 → `<启动器>/.msp/schedule`；独立运行 → `<课表>/.msp`。"""
    launcher = launcher_root()
    if launcher is not None:
        return launcher / '.msp' / 'schedule'
    return PLUGIN_DIR / '.msp'


def nodes_dir(create: bool = True) -> str:
    """节点声明目录。

    在启动器里统一用启动器的 `<启动器>/.msp/nodes`（README 约定），
    独立运行时用 `<课表>/.msp/nodes`。
    """
    launcher = launcher_root()
    if launcher is not None:
        if str(launcher) not in sys.path:
            sys.path.insert(0, str(launcher))
        try:
            from msp_paths import nodes_dir as _launcher_nodes_dir

            return _launcher_nodes_dir()
        except ImportError:
            pass

    local = msp_root() / 'nodes'
    if create:
        try:
            local.mkdir(parents=True, exist_ok=True)
        except OSError:
            pass
    return str(local)


def catalog_path() -> Path:
    """对外工具 / 信号清单的路径（顺带做一次旧位置迁移）。"""
    _migrate_legacy()
    return msp_root() / 'catalog.json'


def settings_path() -> Path:
    """MSP 开关配置的路径（顺带做一次旧位置迁移）。"""
    _migrate_legacy()
    return msp_root() / 'settings.json'


# 旧位置 → 新位置；只在新位置缺失时复制一次
_LEGACY = (
    ('Config/msp/catalog.json', 'catalog.json'),
    ('Config/msp.json', 'settings.json'),
)


def _migrate_legacy() -> None:
    """把旧版 `Config/` 下的 MSP 数据搬到新目录（不覆盖已有文件）。"""
    target_root = msp_root()
    try:
        target_root.mkdir(parents=True, exist_ok=True)
    except OSError:
        return

    for rel, name in _LEGACY:
        source = PLUGIN_DIR / rel
        target = target_root / name
        if target.is_file() or not source.is_file():
            continue
        try:
            data = json.loads(source.read_text(encoding='utf-8-sig'))
        except (OSError, ValueError):
            continue
        try:
            target.write_text(
                json.dumps(data, ensure_ascii=False, indent=4) + '\n',
                encoding='utf-8')
        except OSError:
            continue


def describe() -> dict:
    """给设置页展示用：当前数据放哪、是不是在启动器里。"""
    return {
        'in_launcher': in_launcher(),
        'launcher_root': str(launcher_root() or ''),
        'msp_root': str(msp_root()),
        'nodes_dir': nodes_dir(create=False),
        'catalog': str(catalog_path()),
        'settings': str(settings_path()),
    }


__all__ = [
    'PLUGIN_DIR', 'launcher_root', 'in_launcher', 'msp_root', 'nodes_dir',
    'catalog_path', 'settings_path', 'describe',
]
