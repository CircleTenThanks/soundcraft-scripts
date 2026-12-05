"""SoundCraft 統合 GUI 全体で共有する Undo / Redo（元に戻す / 進める）基盤。"""

from __future__ import annotations

import copy
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any


@dataclass
class UndoAction:
    """Undo / Redo 可能な単一操作エントリ。"""

    menu_id: str
    label: str
    undo_fn: Callable[[], None]
    redo_fn: Callable[[], None]


class UndoRedoManager:
    """画面別（`menu_id` 単位）に Undo / Redo スタックを一元管理する。"""

    MAX_HISTORY = 40

    def __init__(self, on_change: Callable[[str], None] | None = None) -> None:
        self._stacks: dict[str, tuple[list[UndoAction], list[UndoAction]]] = {}
        self._restoring: set[str] = set()
        self._on_change = on_change

    def set_on_change(self, callback: Callable[[str], None] | None) -> None:
        """履歴変化時の通知コールバックを設定する。"""
        self._on_change = callback

    def _emit_change(self, menu_id: str) -> None:
        if self._on_change is not None:
            self._on_change(menu_id)

    def _pair(self, menu_id: str) -> tuple[list[UndoAction], list[UndoAction]]:
        if menu_id not in self._stacks:
            self._stacks[menu_id] = ([], [])
        return self._stacks[menu_id]

    def is_restoring(self, menu_id: str) -> bool:
        """該当メニューが現在 Undo/Redo 復元中であるかを返す（再入記録防止用）。"""
        return menu_id in self._restoring

    @contextmanager
    def restoring(self, menu_id: str) -> Iterator[None]:
        """復元実行中に誤って新規履歴を積まないためのコンテキスト。"""
        already = menu_id in self._restoring
        self._restoring.add(menu_id)
        try:
            yield
        finally:
            if not already:
                self._restoring.discard(menu_id)

    def push_action(
        self,
        menu_id: str,
        label: str,
        undo_fn: Callable[[], None],
        redo_fn: Callable[[], None],
    ) -> None:
        """カスタムの元に戻す／進める関数ペアを履歴へ積む。"""
        if not menu_id or self.is_restoring(menu_id):
            return
        undo_stack, redo_stack = self._pair(menu_id)
        undo_stack.append(
            UndoAction(
                menu_id=menu_id,
                label=label or "操作",
                undo_fn=undo_fn,
                redo_fn=redo_fn,
            )
        )
        if len(undo_stack) > self.MAX_HISTORY:
            undo_stack.pop(0)
        redo_stack.clear()
        self._emit_change(menu_id)

    def push_snapshot(
        self,
        menu_id: str,
        label: str,
        before: Any,
        after: Any,
        restore_fn: Callable[[Any], None],
    ) -> None:
        """前後スナップショットを複製保持し、変更がある場合のみ履歴へ積む。"""
        if not menu_id or self.is_restoring(menu_id) or before == after:
            return
        before_snap = copy.deepcopy(before)
        after_snap = copy.deepcopy(after)

        def _undo() -> None:
            restore_fn(copy.deepcopy(before_snap))

        def _redo() -> None:
            restore_fn(copy.deepcopy(after_snap))

        self.push_action(menu_id, label, _undo, _redo)

    def can_undo(self, menu_id: str) -> bool:
        undo_stack, _ = self._pair(menu_id)
        return bool(undo_stack)

    def can_redo(self, menu_id: str) -> bool:
        _, redo_stack = self._pair(menu_id)
        return bool(redo_stack)

    def undo_label(self, menu_id: str) -> str:
        undo_stack, _ = self._pair(menu_id)
        return undo_stack[-1].label if undo_stack else ""

    def redo_label(self, menu_id: str) -> str:
        _, redo_stack = self._pair(menu_id)
        return redo_stack[-1].label if redo_stack else ""

    def undo(self, menu_id: str) -> str | None:
        """指定メニューの直前操作を 1 つ元に戻し、実行したラベルを返す。"""
        undo_stack, redo_stack = self._pair(menu_id)
        if not undo_stack:
            return None
        action = undo_stack.pop()
        try:
            with self.restoring(menu_id):
                action.undo_fn()
        except Exception:
            undo_stack.append(action)
            raise
        redo_stack.append(action)
        self._emit_change(menu_id)
        return action.label

    def redo(self, menu_id: str) -> str | None:
        """元に戻した操作を 1 つ進め（やり直し）、実行したラベルを返す。"""
        undo_stack, redo_stack = self._pair(menu_id)
        if not redo_stack:
            return None
        action = redo_stack.pop()
        try:
            with self.restoring(menu_id):
                action.redo_fn()
        except Exception:
            redo_stack.append(action)
            raise
        undo_stack.append(action)
        self._emit_change(menu_id)
        return action.label

    def clear(self, menu_id: str | None = None) -> None:
        """指定メニュー（または全メニュー）の履歴を消去する。"""
        if menu_id is None:
            keys = list(self._stacks.keys())
            self._stacks.clear()
            for key in keys:
                self._emit_change(key)
        elif menu_id in self._stacks:
            self._stacks[menu_id] = ([], [])
            self._emit_change(menu_id)


@contextmanager
def undo_scope(
    manager: UndoRedoManager | None,
    menu_id: str,
    label: str,
    capture_fn: Callable[[], Any],
    restore_fn: Callable[[Any], None],
) -> Iterator[None]:
    """状態変更の前後を自動キャプチャし Undo / Redo へ登録する共通コンテキスト。"""
    if manager is None or manager.is_restoring(menu_id):
        yield
        return
    before = copy.deepcopy(capture_fn())
    yield
    after = copy.deepcopy(capture_fn())
    manager.push_snapshot(menu_id, label, before, after, restore_fn)
