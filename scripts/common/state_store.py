"""GUI の前回設定・編集中データをメニュー別 JSON へ永続化・復元するモジュール。

各メニュー（section）ごとに ``state/<section>.json`` へ分離保存し、
一時ファイル経由のアトミック置換（os.replace）により他メニューへの破損波及を防ぐ。
"""

from __future__ import annotations

import contextlib
import json
import os
import re
import threading
from pathlib import Path
from typing import Any

PROJECT_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_STATE_DIR = PROJECT_ROOT / "state"
LEGACY_STATE_PATH = PROJECT_ROOT / "work" / "ui_state.json"
_LOCK = threading.Lock()


def _safe_section_name(section: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9_.-]+", "_", section.strip())
    return cleaned or "default"


def get_section_state_path(section: str, state_dir: Path | None = None) -> Path:
    """メニュー別状態ファイルのパスを返す。"""
    base_dir = (state_dir or DEFAULT_STATE_DIR).resolve()
    return base_dir / f"{_safe_section_name(section)}.json"


def _atomic_write_json(target: Path, data: dict[str, Any]) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = target.parent / f".{target.name}.{os.getpid()}.tmp"
    payload = json.dumps(data, ensure_ascii=False, indent=2)
    tmp_path.write_text(payload, encoding="utf-8")
    os.replace(tmp_path, target)


def _read_json_dict(target: Path) -> dict[str, Any]:
    if not target.is_file():
        return {}
    try:
        data = json.loads(target.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def load_ui_state(path: Path | None = None) -> dict[str, Any]:
    """互換用: 指定パス（または統合旧ファイル）の辞書を読み込む。"""
    target = (path or LEGACY_STATE_PATH).resolve()
    with _LOCK:
        return _read_json_dict(target)


def save_ui_state(state: dict[str, Any], path: Path | None = None) -> None:
    """互換用: 指定パスへ辞書を書き込む。"""
    target = (path or LEGACY_STATE_PATH).resolve()
    with _LOCK:
        _atomic_write_json(target, state)


def get_ui_section(
    section: str,
    path: Path | None = None,
    *,
    state_dir: Path | None = None,
) -> dict[str, Any]:
    """指定メニュー（section）の状態辞書を読み込む。

    個別ファイルが未作成の場合のみ旧 ``work/ui_state.json`` から自動移行読み込みする。
    """
    if path is not None:
        with _LOCK:
            data = _read_json_dict(path.resolve())
            sec = data.get(section)
            return dict(sec) if isinstance(sec, dict) else {}

    sec_path = get_section_state_path(section, state_dir=state_dir)
    with _LOCK:
        if sec_path.is_file():
            return _read_json_dict(sec_path)
        if state_dir is None and LEGACY_STATE_PATH.is_file():
            legacy = _read_json_dict(LEGACY_STATE_PATH)
            sec = legacy.get(section)
            if isinstance(sec, dict) and sec:
                with contextlib.suppress(Exception):
                    _atomic_write_json(sec_path, sec)
                return dict(sec)
        return {}


def update_ui_section(
    section: str,
    updates: dict[str, Any],
    path: Path | None = None,
    *,
    state_dir: Path | None = None,
) -> None:
    """指定メニュー（section）の状態をマージ更新して分離保存する。"""
    if path is not None:
        target = path.resolve()
        with _LOCK:
            data = _read_json_dict(target)
            cur = data.get(section)
            sec_dict = dict(cur) if isinstance(cur, dict) else {}
            sec_dict.update(updates)
            data[section] = sec_dict
            _atomic_write_json(target, data)
        return

    sec_path = get_section_state_path(section, state_dir=state_dir)
    with _LOCK:
        sec_dict = _read_json_dict(sec_path)
        sec_dict.update(updates)
        _atomic_write_json(sec_path, sec_dict)


def clear_ui_state(path: Path | None = None, *, state_dir: Path | None = None) -> None:
    """保存済み UI 状態を初期化する。"""
    if path is not None:
        target = path.resolve()
        with _LOCK:
            if target.is_file():
                target.unlink()
        return

    base_dir = (state_dir or DEFAULT_STATE_DIR).resolve()
    with _LOCK:
        if base_dir.is_dir():
            for item in base_dir.glob("*.json"):
                with contextlib.suppress(Exception):
                    item.unlink()
        if state_dir is None and LEGACY_STATE_PATH.is_file():
            with contextlib.suppress(Exception):
                LEGACY_STATE_PATH.unlink()
