"""GUI の前回設定状態（メディアパス・各タブパラメータ等）を JSON へ永続化・復元するモジュール。"""

from __future__ import annotations

import contextlib
import json
import threading
from pathlib import Path
from typing import Any

DEFAULT_STATE_PATH = Path(__file__).resolve().parents[2] / "work" / "ui_state.json"
_LOCK = threading.Lock()


def load_ui_state(path: Path | None = None) -> dict[str, Any]:
    """保存済みの UI 状態辞書を読み込む（未存在・破損時は空辞書を返す）。"""
    target = (path or DEFAULT_STATE_PATH).resolve()
    with _LOCK:
        if not target.is_file():
            return {}
        try:
            data = json.loads(target.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else {}
        except Exception:
            return {}


def save_ui_state(state: dict[str, Any], path: Path | None = None) -> None:
    """UI 状態辞書をファイルへ保存する。"""
    target = (path or DEFAULT_STATE_PATH).resolve()
    with _LOCK:
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")


def get_ui_section(section: str, path: Path | None = None) -> dict[str, Any]:
    """指定セクションの設定辞書を取得する。"""
    data = load_ui_state(path)
    sec = data.get(section)
    return dict(sec) if isinstance(sec, dict) else {}


def update_ui_section(section: str, updates: dict[str, Any], path: Path | None = None) -> None:
    """指定セクションの設定をマージ更新して保存する。"""
    target = (path or DEFAULT_STATE_PATH).resolve()
    with _LOCK:
        data: dict[str, Any] = {}
        if target.is_file():
            with contextlib.suppress(Exception):
                loaded = json.loads(target.read_text(encoding="utf-8"))
                if isinstance(loaded, dict):
                    data = loaded
        cur = data.get(section)
        sec_dict = dict(cur) if isinstance(cur, dict) else {}
        sec_dict.update(updates)
        data[section] = sec_dict
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


def clear_ui_state(path: Path | None = None) -> None:
    """保存済み UI 状態を初期化する。"""
    target = (path or DEFAULT_STATE_PATH).resolve()
    with _LOCK:
        if target.is_file():
            target.unlink()
