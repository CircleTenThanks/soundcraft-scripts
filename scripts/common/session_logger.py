"""GUI 操作ログ・スクリプト実行ログの記録、自動圧縮 (.gz)、使用頻度集計モジュール。"""

from __future__ import annotations

import gzip
import json
import shutil
import threading
import time
from collections import Counter
from datetime import datetime
from pathlib import Path
from typing import Any

DEFAULT_LOGS_DIR = Path(__file__).resolve().parents[2] / "logs"


def _now_iso() -> str:
    """ミリ秒精度のローカル ISO タイムスタンプを返す。"""
    return datetime.now().isoformat(timespec="milliseconds")


def _now_line_prefix() -> str:
    """行頭表示用のミリ秒精度タイムスタンプを返す。"""
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S.%f")[:-3]


def compress_old_logs(
    logs_dir: Path,
    *,
    keep_recent_files: int = 10,
    exclude_paths: set[Path] | None = None,
) -> list[Path]:
    """古い非圧縮ログファイル (.jsonl / .log) を .gz 形式へ自動圧縮する。"""
    if not logs_dir.is_dir():
        return []

    excluded = {p.resolve() for p in (exclude_paths or set())}
    candidates = sorted(
        (
            p
            for p in logs_dir.iterdir()
            if p.is_file() and p.suffix in {".jsonl", ".log"} and p.resolve() not in excluded
        ),
        key=lambda p: p.stat().st_mtime,
        reverse=True,
    )
    compressed: list[Path] = []
    for old_path in candidates[keep_recent_files:]:
        gz_path = old_path.with_name(f"{old_path.name}.gz")
        with old_path.open("rb") as src, gzip.open(gz_path, "wb") as dst:
            shutil.copyfileobj(src, dst)
        old_path.unlink()
        compressed.append(gz_path)
    return compressed


class SessionLogger:
    """起動単位のタイムスタンプ付き操作ログ・実行ログを管理するクラス。"""

    def __init__(
        self,
        logs_dir: Path | None = None,
        *,
        keep_recent_files: int = 10,
    ) -> None:
        self.logs_dir = (logs_dir or DEFAULT_LOGS_DIR).resolve()
        self.logs_dir.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        self.ops_path = self.logs_dir / f"session_{stamp}_ops.jsonl"
        self.exec_path = self.logs_dir / f"session_{stamp}_exec.log"

        self._lock = threading.Lock()
        self._ui_counts: Counter[str] = Counter()
        self._last_ui_action: str = "(起動直後)"

        self.ops_path.touch(exist_ok=True)
        self.exec_path.touch(exist_ok=True)

        compressed = compress_old_logs(
            self.logs_dir,
            keep_recent_files=keep_recent_files,
            exclude_paths={self.ops_path, self.exec_path},
        )
        self.log_exec(
            "INFO", f"セッション開始: ops={self.ops_path.name}, exec={self.exec_path.name}"
        )
        if compressed:
            self.log_exec("INFO", f"古いログ {len(compressed)} 件を .gz 圧縮しました。")

    def log_ui_action(
        self,
        tab: str,
        control: str,
        detail: str = "",
        *,
        event: str = "ui_action",
    ) -> None:
        """UI ボタンクリック・タブ切替・操作文脈を JSONL へ追記する。"""
        key = f"{tab}:{control}"
        with self._lock:
            self._ui_counts[key] += 1
            count = self._ui_counts[key]
            self._last_ui_action = f"{key} ({detail})" if detail else key
            record = {
                "ts": _now_iso(),
                "event": event,
                "tab": tab,
                "control": control,
                "detail": detail,
                "click_count": count,
            }
            with self.ops_path.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(record, ensure_ascii=False) + "\n")

    def log_menu_search(
        self,
        query: str,
        hit_count: int,
        selected_menu_id: str = "",
    ) -> None:
        """メニュー検索バーの入力クエリ・ヒット件数・遷移先を JSONL へ記録する。"""
        with self._lock:
            record = {
                "ts": _now_iso(),
                "event": "menu_search",
                "query": query,
                "hit_count": int(hit_count),
                "selected_menu_id": selected_menu_id,
            }
            with self.ops_path.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(record, ensure_ascii=False) + "\n")

    def log_exec(
        self,
        level: str,
        message: str,
        *,
        elapsed_ms: float | None = None,
        include_context: bool = False,
    ) -> None:
        """スクリプト実行ログを行単位タイムスタンプ・所要時間付きで記録する。"""
        with self._lock:
            parts = [f"[{_now_line_prefix()}]", f"[{level}]"]
            if elapsed_ms is not None and elapsed_ms >= 0:
                parts.append(f"[elapsed={elapsed_ms:.1f}ms]")
            if include_context or level.upper() in {"ERROR", "WARN", "WARNING"}:
                parts.append(f"[last_ui={self._last_ui_action}]")
            parts.append(message)
            line = " ".join(parts) + "\n"
            with self.exec_path.open("a", encoding="utf-8") as fh:
                fh.write(line)

    def measure(self, label: str):
        """処理の所要時間を計測して実行ログへ記録するコンテキストマネージャ。"""
        return _TimedExecBlock(self, label)


class _TimedExecBlock:
    def __init__(self, logger: SessionLogger, label: str) -> None:
        self._logger = logger
        self._label = label
        self._start = 0.0

    def __enter__(self) -> _TimedExecBlock:
        self._start = time.perf_counter()
        self._logger.log_exec("INFO", f"開始: {self._label}")
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        elapsed_ms = (time.perf_counter() - self._start) * 1000.0
        if exc is not None:
            self._logger.log_exec(
                "ERROR",
                f"失敗: {self._label} -> {type(exc).__name__}: {exc}",
                elapsed_ms=elapsed_ms,
                include_context=True,
            )
        else:
            self._logger.log_exec("INFO", f"完了: {self._label}", elapsed_ms=elapsed_ms)


def summarize_ui_usage(logs_dir: Path | None = None) -> dict[str, Any]:
    """蓄積された操作ログ・実行ログ (.gz 含む) を集計し、UI 見直し用の統計を返す。"""
    target_dir = (logs_dir or DEFAULT_LOGS_DIR).resolve()
    if not target_dir.is_dir():
        return {"ui_counts": {}, "error_count": 0, "errors": []}

    ui_counts: Counter[str] = Counter()
    errors: list[str] = []

    for path in sorted(target_dir.iterdir()):
        if not path.is_file():
            continue
        name = path.name
        if name.endswith(".jsonl") or name.endswith(".jsonl.gz"):
            opener = gzip.open if name.endswith(".gz") else open
            with opener(path, "rt", encoding="utf-8") as fh:  # type: ignore[call-overload]
                for line in fh:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        rec = json.loads(line)
                        key = f"{rec.get('tab', '?')}:{rec.get('control', '?')}"
                        ui_counts[key] += 1
                    except json.JSONDecodeError:
                        continue
        elif name.endswith(".log") or name.endswith(".log.gz"):
            opener = gzip.open if name.endswith(".gz") else open
            with opener(path, "rt", encoding="utf-8") as fh:  # type: ignore[call-overload]
                for line in fh:
                    if "[ERROR]" in line:
                        errors.append(line.strip())

    return {
        "ui_counts": dict(ui_counts.most_common()),
        "error_count": len(errors),
        "errors": errors[-20:],
    }
