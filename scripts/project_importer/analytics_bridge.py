"""操作ログ・検索ワード統計ビューア (`log_analytics`) 用 QObject ブリッジ。"""

from __future__ import annotations

import threading
from pathlib import Path
from typing import Any

from PySide6.QtCore import Property, QObject, Signal, Slot
from PySide6.QtGui import QGuiApplication

from scripts.common.session_logger import (
    DEFAULT_LOGS_DIR,
    format_usage_markdown_report,
    summarize_ui_usage,
)
from scripts.common.state_store import get_ui_section, update_ui_section

_PERIOD_DAYS: list[int | None] = [None, 1, 7, 30]
_PERIOD_LABELS: list[str] = [
    "全期間",
    "直近 1 日 (24時間)",
    "直近 7 日間",
    "直近 30 日間",
]


class LogAnalyticsBridge(QObject):
    """logs/ 配下の操作ログ・検索ワード・エラー集計とレポート生成を担うブリッジ。"""

    statsChanged = Signal()
    filtersChanged = Signal()
    busyChanged = Signal()
    statusChanged = Signal()

    _statsComputed = Signal(object, str)

    def __init__(
        self,
        log_callback: Any,
        ui_log_callback: Any = None,
        *,
        menu_items: list[dict[str, Any]] | None = None,
        logs_dir: Path | None = None,
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self._log_cb = log_callback
        self._log_ui_cb = ui_log_callback
        self._menu_items = list(menu_items or [])
        self._logs_dir = (logs_dir or DEFAULT_LOGS_DIR).resolve()

        saved = get_ui_section("log_analytics")
        self._restoring = True
        self._period_index = max(0, min(len(_PERIOD_DAYS) - 1, int(saved.get("period_index", 0))))
        self._selected_tab_name = str(saved.get("selected_tab_name", "")).strip()
        self._active_sub_tab = max(0, min(3, int(saved.get("active_sub_tab", 0))))
        self._tab_labels: list[str] = ["すべて (全画面)"]
        self._selected_tab_index = 0

        self._busy = False
        self._summary_text = "「再集計」を押すか画面を開くとログ統計を読み込みます。"
        self._status_text = ""
        self._ui_ranking_items: list[dict[str, Any]] = []
        self._tab_ranking_items: list[dict[str, Any]] = []
        self._zero_hit_items: list[dict[str, Any]] = []
        self._transition_items: list[dict[str, Any]] = []
        self._error_context_items: list[dict[str, Any]] = []
        self._error_items: list[dict[str, Any]] = []
        self._markdown_report = ""

        self._statsComputed.connect(self._on_stats_computed)
        self._restoring = False

    def _save_state(self) -> None:
        if self._restoring:
            return
        update_ui_section(
            "log_analytics",
            {
                "period_index": self._period_index,
                "selected_tab_name": self._selected_tab_name,
                "active_sub_tab": self._active_sub_tab,
            },
        )

    def _log_ui(self, control: str, detail: str = "") -> None:
        if self._log_ui_cb is not None:
            self._log_ui_cb("LogAnalytics", control, detail)

    @Property("QVariantList", constant=True)
    def periodLabels(self) -> list[str]:
        return list(_PERIOD_LABELS)

    @Property(int, notify=filtersChanged)
    def periodIndex(self) -> int:
        return self._period_index

    @periodIndex.setter
    def periodIndex(self, value: int) -> None:
        idx = max(0, min(len(_PERIOD_DAYS) - 1, int(value)))
        if idx != self._period_index:
            self._period_index = idx
            self._save_state()
            self.filtersChanged.emit()
            self._log_ui("periodIndex", _PERIOD_LABELS[idx])
            self.refreshStats()

    @Property("QVariantList", notify=filtersChanged)
    def tabFilterLabels(self) -> list[str]:
        return list(self._tab_labels)

    @Property(int, notify=filtersChanged)
    def selectedTabIndex(self) -> int:
        return self._selected_tab_index

    @selectedTabIndex.setter
    def selectedTabIndex(self, value: int) -> None:
        idx = max(0, min(len(self._tab_labels) - 1, int(value)))
        if idx != self._selected_tab_index:
            self._selected_tab_index = idx
            self._selected_tab_name = "" if idx == 0 else self._tab_labels[idx]
            self._save_state()
            self.filtersChanged.emit()
            self._log_ui("selectedTabIndex", self._tab_labels[idx])
            self.refreshStats()

    @Property(int, notify=filtersChanged)
    def activeSubTab(self) -> int:
        return self._active_sub_tab

    @activeSubTab.setter
    def activeSubTab(self, value: int) -> None:
        idx = max(0, min(3, int(value)))
        if idx != self._active_sub_tab:
            self._active_sub_tab = idx
            self._save_state()
            self.filtersChanged.emit()

    @Property(bool, notify=busyChanged)
    def busy(self) -> bool:
        return self._busy

    @Property(str, notify=statsChanged)
    def summaryText(self) -> str:
        return self._summary_text

    @Property(str, notify=statusChanged)
    def statusText(self) -> str:
        return self._status_text

    @Property("QVariantList", notify=statsChanged)
    def uiRankingItems(self) -> list[dict[str, Any]]:
        return list(self._ui_ranking_items)

    @Property("QVariantList", notify=statsChanged)
    def tabRankingItems(self) -> list[dict[str, Any]]:
        return list(self._tab_ranking_items)

    @Property("QVariantList", notify=statsChanged)
    def zeroHitItems(self) -> list[dict[str, Any]]:
        return list(self._zero_hit_items)

    @Property("QVariantList", notify=statsChanged)
    def transitionItems(self) -> list[dict[str, Any]]:
        return list(self._transition_items)

    @Property("QVariantList", notify=statsChanged)
    def errorContextItems(self) -> list[dict[str, Any]]:
        return list(self._error_context_items)

    @Property("QVariantList", notify=statsChanged)
    def errorItems(self) -> list[dict[str, Any]]:
        return list(self._error_items)

    @Property(str, notify=statsChanged)
    def markdownReport(self) -> str:
        return self._markdown_report

    @Slot()
    def refreshStats(self) -> None:
        """logs/ から操作ログ・検索ログ・エラーログを非同期集計する。"""
        if self._busy:
            return
        self._busy = True
        self.busyChanged.emit()
        self._log_ui("refreshStats", f"period={_PERIOD_LABELS[self._period_index]}")

        days = _PERIOD_DAYS[self._period_index]
        tab_name = self._selected_tab_name

        def _worker() -> None:
            try:
                if not self._logs_dir.exists():
                    raise FileNotFoundError(
                        f"ログフォルダ ({self._logs_dir}) が見つかりません。"
                        "アプリで操作を行うと自動生成されるため、操作後に「再集計」を実行してください。"
                    )
                # 全画面のタブ一覧も把握するため、絞込あり時は全体タブ一覧も取得
                all_tabs_summary = (
                    summarize_ui_usage(self._logs_dir, days=days, tab_filter="")
                    if tab_name
                    else None
                )
                summary = summarize_ui_usage(
                    self._logs_dir,
                    days=days,
                    tab_filter=tab_name,
                    menu_items=self._menu_items,
                )
                if all_tabs_summary is not None:
                    summary["_all_tabs"] = list((all_tabs_summary.get("tab_counts") or {}).keys())
                else:
                    summary["_all_tabs"] = list((summary.get("tab_counts") or {}).keys())
                self._statsComputed.emit(summary, "")
            except PermissionError as exc:
                self._statsComputed.emit(
                    None,
                    f"ログフォルダ ({self._logs_dir}) の読み取り権限がありません。"
                    "フォルダのアクセス権を確認してから「再集計」を実行してください。"
                    f"（詳細: {exc}）",
                )
            except Exception as exc:  # noqa: BLE001
                self._statsComputed.emit(
                    None,
                    "ログ統計の集計中に予期しない問題が発生しました。"
                    f"ログファイル形式を確認し「再集計」を再実行してください。（詳細: {exc}）",
                )

        threading.Thread(target=_worker, daemon=True).start()

    @Slot(object, str)
    def _on_stats_computed(self, summary: Any, err_msg: str) -> None:
        self._busy = False
        self.busyChanged.emit()
        if err_msg or not isinstance(summary, dict):
            self._summary_text = err_msg or "ログ統計の集計に失敗しました。"
            self._status_text = self._summary_text
            self._log_cb(f"[ERROR] {self._summary_text}")
            self.statsChanged.emit()
            self.statusChanged.emit()
            return

        # タブ絞込候補の更新
        raw_tabs = [str(t) for t in (summary.get("_all_tabs") or []) if str(t).strip()]
        new_labels = ["すべて (全画面)", *raw_tabs]
        if new_labels != self._tab_labels:
            self._tab_labels = new_labels
        if self._selected_tab_name and self._selected_tab_name in raw_tabs:
            self._selected_tab_index = raw_tabs.index(self._selected_tab_name) + 1
        else:
            self._selected_tab_index = 0
            if self._selected_tab_name:
                self._selected_tab_name = ""
        self.filtersChanged.emit()

        ui_items_raw = list((summary.get("ui_counts") or {}).items())
        max_ui = ui_items_raw[0][1] if ui_items_raw else 1
        self._ui_ranking_items = [
            {
                "rank": idx + 1,
                "label": k,
                "count": v,
                "ratio": float(v) / float(max(1, max_ui)),
            }
            for idx, (k, v) in enumerate(ui_items_raw[:60])
        ]

        tab_items_raw = list((summary.get("tab_counts") or {}).items())
        max_tab = tab_items_raw[0][1] if tab_items_raw else 1
        self._tab_ranking_items = [
            {
                "rank": idx + 1,
                "label": k,
                "count": v,
                "ratio": float(v) / float(max(1, max_tab)),
            }
            for idx, (k, v) in enumerate(tab_items_raw[:30])
        ]

        self._zero_hit_items = list(summary.get("search_tag_suggestions") or [])
        self._transition_items = list(summary.get("search_transitions") or [])

        ctx_raw = list((summary.get("error_context_counts") or {}).items())
        self._error_context_items = [{"context": k, "count": v} for k, v in ctx_raw[:25]]
        self._error_items = list(summary.get("error_details") or [])

        period_label = _PERIOD_LABELS[self._period_index]
        if self._selected_tab_name:
            period_label = f"{period_label} / 画面:{self._selected_tab_name}"
        self._markdown_report = format_usage_markdown_report(summary, period_label=period_label)

        self._summary_text = (
            f"対象: {period_label} ｜ セッション数: {summary.get('session_count', 0)} ｜ "
            f"UI操作: {summary.get('total_ui_actions', 0)} 件 ｜ "
            f"メニュー検索: {summary.get('search_total_count', 0)} 件"
            f"（未ヒット {summary.get('search_zero_hit_count', 0)} 件） ｜ "
            f"エラー: {summary.get('error_count', 0)} 件（警告 {summary.get('warn_count', 0)} 件）"
        )
        self._status_text = (
            f"集計完了: UI {len(self._ui_ranking_items)} 項目 / "
            f"エラー {len(self._error_items)} 件を表示中"
        )
        self.statsChanged.emit()
        self.statusChanged.emit()

    @Slot()
    def copyMarkdownReport(self) -> None:
        """`docs/tasks.md` 運用見直し欄向けの Markdown レポートをクリップボードへコピーする。"""
        if not self._markdown_report.strip():
            self._status_text = (
                "コピー対象のレポートがまだありません。「再集計」を実行してください。"
            )
            self.statusChanged.emit()
            return
        cb = QGuiApplication.clipboard()
        if cb is None:
            self._status_text = (
                "クリップボードにアクセスできませんでした。"
                "下のプレビュー欄から手動でコピーしてください。"
            )
            self._log_cb(f"[ERROR] {self._status_text}")
            self.statusChanged.emit()
            return
        cb.setText(self._markdown_report)
        self._log_ui("copyMarkdownReport", f"len={len(self._markdown_report)}")
        self._status_text = (
            "Markdown レポートをクリップボードへコピーしました"
            "（docs/tasks.md へそのまま貼り付けできます）。"
        )
        self._log_cb(self._status_text)
        self.statusChanged.emit()
