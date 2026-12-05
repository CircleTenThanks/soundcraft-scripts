"""GUI 操作ログ・スクリプト実行ログの記録、自動圧縮 (.gz)、使用頻度集計モジュール。"""

from __future__ import annotations

import gzip
import io
import json
import tarfile
import threading
import time
from collections import Counter
from datetime import datetime, timedelta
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
    """古いログファイル群を 1 つの .tar.gz アーカイブへまとめて圧縮する。"""
    if not logs_dir.is_dir():
        return []

    excluded = {p.resolve() for p in (exclude_paths or set())}
    raw_candidates = sorted(
        (
            p
            for p in logs_dir.iterdir()
            if p.is_file() and p.suffix in {".jsonl", ".log"} and p.resolve() not in excluded
        ),
        key=lambda p: p.stat().st_mtime,
        reverse=True,
    )
    old_raw = raw_candidates[keep_recent_files:]
    legacy_gz = sorted(
        p
        for p in logs_dir.iterdir()
        if p.is_file()
        and (p.name.endswith(".jsonl.gz") or p.name.endswith(".log.gz"))
        and p.resolve() not in excluded
    )
    targets = [*old_raw, *legacy_gz]
    if not targets:
        return []

    stamp = datetime.now().strftime("%Y%m%d_%H%M%S_%f")[:-3]
    archive_path = logs_dir / f"logs_archive_{stamp}.tar.gz"
    with tarfile.open(archive_path, "w:gz") as tf:
        for src_path in targets:
            if src_path.name.endswith(".gz"):
                member_name = src_path.name[:-3]
                with gzip.open(src_path, "rb") as gz_in:
                    payload = gz_in.read()
                info = tarfile.TarInfo(name=member_name)
                info.size = len(payload)
                info.mtime = int(src_path.stat().st_mtime)
                tf.addfile(info, io.BytesIO(payload))
            else:
                tf.add(src_path, arcname=src_path.name)

    for src_path in targets:
        src_path.unlink()
    return [archive_path]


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
            self.log_exec(
                "INFO",
                f"古いログをアーカイブ {compressed[0].name} へまとめました。",
            )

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


def _parse_ts(text: str) -> datetime | None:
    """ISO 形式または exec.log 先頭のタイムスタンプ文字列を datetime へ変換する。"""
    s = text.strip()
    if not s:
        return None
    try:
        return datetime.fromisoformat(s)
    except ValueError:
        return None


def _extract_exec_line_fields(line: str) -> dict[str, Any] | None:
    """exec.log 1 行からタイムスタンプ・レベル・last_ui・メッセージを抽出する。"""
    stripped = line.strip()
    if not stripped.startswith("["):
        return None
    end_ts = stripped.find("]")
    if end_ts <= 1:
        return None
    ts = _parse_ts(stripped[1:end_ts])
    if ts is None:
        return None
    rest = stripped[end_ts + 1 :].strip()
    level = "INFO"
    if rest.startswith("["):
        end_lv = rest.find("]")
        if end_lv > 1:
            level = rest[1:end_lv].strip().upper()
            rest = rest[end_lv + 1 :].strip()
    elapsed_ms: float | None = None
    if rest.startswith("[elapsed="):
        end_el = rest.find("]")
        if end_el > 9:
            val_str = rest[9:end_el].rstrip("ms").strip()
            try:
                elapsed_ms = float(val_str)
            except ValueError:
                elapsed_ms = None
            rest = rest[end_el + 1 :].strip()
    last_ui = ""
    if rest.startswith("[last_ui="):
        end_ui = rest.find("]")
        if end_ui > 9:
            last_ui = rest[9:end_ui].strip()
            rest = rest[end_ui + 1 :].strip()
    return {
        "ts": ts,
        "ts_str": stripped[1:end_ts],
        "level": level,
        "elapsed_ms": elapsed_ms,
        "last_ui": last_ui,
        "message": rest,
        "raw": stripped,
    }


def _consume_log_lines(
    name: str,
    lines: Any,
    *,
    cutoff: datetime | None,
    tab_filter: str,
    ui_counts: Counter[str],
    tab_counts: Counter[str],
    menu_visit_counts: Counter[str],
    search_records: list[dict[str, Any]],
    errors: list[dict[str, Any]],
    warn_count_ref: list[int],
    session_ids: set[str],
) -> None:
    session_tag = name.split("_ops.")[0].split("_exec.")[0]
    if name.endswith(".jsonl") or name.endswith(".jsonl.gz"):
        pending_zero_search: dict[str, Any] | None = None
        for line in lines:
            text = line.strip()
            if not text:
                continue
            try:
                rec = json.loads(text)
            except json.JSONDecodeError:
                continue
            ts = _parse_ts(str(rec.get("ts", "")))
            if cutoff is not None and ts is not None and ts < cutoff:
                continue
            session_ids.add(session_tag)
            ev = str(rec.get("event", "ui_action"))
            if ev == "menu_search":
                q = str(rec.get("query", "")).strip()
                hit_count = int(rec.get("hit_count", 0))
                sel_id = str(rec.get("selected_menu_id", "")).strip()
                if q:
                    entry = {
                        "ts": ts,
                        "ts_str": str(rec.get("ts", "")),
                        "query": q,
                        "hit_count": hit_count,
                        "selected_menu_id": sel_id,
                    }
                    search_records.append(entry)
                    pending_zero_search = entry if (hit_count == 0 and not sel_id) else None
                continue

            tab = str(rec.get("tab", "?"))
            control = str(rec.get("control", "?"))
            detail = str(rec.get("detail", ""))
            if control in {"menu_change", "tab_change"} and detail:
                menu_visit_counts[detail] += 1
                if (
                    pending_zero_search is not None
                    and ts is not None
                    and pending_zero_search["ts"] is not None
                    and 0.0 <= (ts - pending_zero_search["ts"]).total_seconds() <= 30.0
                ):
                    pending_zero_search["inferred_next_menu"] = detail
                    pending_zero_search = None
            if tab_filter and tab != tab_filter:
                continue
            key = f"{tab}:{control}"
            ui_counts[key] += 1
            tab_counts[tab] += 1
    elif name.endswith(".log") or name.endswith(".log.gz"):
        for line in lines:
            parsed = _extract_exec_line_fields(line)
            if parsed is None:
                continue
            ts = parsed["ts"]
            if cutoff is not None and ts < cutoff:
                continue
            session_ids.add(session_tag)
            lv = parsed["level"]
            if lv in {"WARN", "WARNING"}:
                warn_count_ref[0] += 1
            elif lv == "ERROR":
                if tab_filter and not parsed["last_ui"].startswith(f"{tab_filter}:"):
                    continue
                errors.append(parsed)


def _suggest_tags_for_zero_hit(
    zero_queries: list[dict[str, Any]],
    menu_items: list[dict[str, Any]] | None,
) -> list[dict[str, str]]:
    """未ヒット検索ワードに対して既存メニュー・検索直後遷移からタグ追加候補を提案する。"""
    by_id: dict[str, dict[str, Any]] = {}
    existing_tags_by_id: dict[str, set[str]] = {}
    for item in menu_items or []:
        mid = str(item.get("id", "")).strip()
        if not mid:
            continue
        by_id[mid] = item
        tags = {str(t).lower() for t in item.get("tags", [])}
        tags.add(str(item.get("title", "")).lower())
        existing_tags_by_id[mid] = tags

    suggestions: list[dict[str, str]] = []
    for item in zero_queries:
        q = item["query"]
        q_low = q.lower()
        inferred = str(item.get("inferred_next_menu", "")).strip()
        target_id = inferred.split(":")[0].strip() if inferred else ""
        if target_id and target_id in by_id:
            m_title = str(by_id[target_id].get("title", target_id))
            if q_low in existing_tags_by_id.get(target_id, set()):
                proposal = f"「{m_title}」({target_id}) に登録済み"
            else:
                proposal = f"「{m_title}」({target_id}) の tags へ '{q}' を追加候補"
        else:
            # 部分一致する既存メニュー説明があれば参考表示
            matched_titles = [
                f"{m.get('title', mid)}({mid})"
                for mid, m in by_id.items()
                if q_low in str(m.get("description", "")).lower()
                or q_low in str(m.get("title", "")).lower()
            ]
            if matched_titles:
                proposal = f"関連候補: {', '.join(matched_titles[:2])} へタグ追加検討"
            else:
                proposal = "該当メニューの特定または検索シノニム追加を検討"
        suggestions.append(
            {
                "query": q,
                "count": str(item["count"]),
                "inferred_next": inferred or "-",
                "proposal": proposal,
            }
        )
    return suggestions


def summarize_ui_usage(
    logs_dir: Path | None = None,
    *,
    days: int | None = None,
    tab_filter: str = "",
    menu_items: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """蓄積された操作ログ・検索ログ・実行ログ (.gz / .tar.gz 含む) を集計し統計を返す。"""
    target_dir = (logs_dir or DEFAULT_LOGS_DIR).resolve()
    empty_res: dict[str, Any] = {
        "session_count": 0,
        "total_ui_actions": 0,
        "ui_counts": {},
        "tab_counts": {},
        "menu_visit_counts": {},
        "search_total_count": 0,
        "search_zero_hit_count": 0,
        "search_zero_hit_queries": [],
        "search_transitions": [],
        "search_tag_suggestions": [],
        "warn_count": 0,
        "error_count": 0,
        "error_context_counts": {},
        "error_details": [],
        "errors": [],
    }
    if not target_dir.is_dir():
        return empty_res

    cutoff = datetime.now() - timedelta(days=days) if days is not None and days > 0 else None
    ui_counts: Counter[str] = Counter()
    tab_counts: Counter[str] = Counter()
    menu_visit_counts: Counter[str] = Counter()
    search_records: list[dict[str, Any]] = []
    errors: list[dict[str, Any]] = []
    warn_count_ref = [0]
    session_ids: set[str] = set()

    for path in sorted(target_dir.iterdir()):
        if not path.is_file():
            continue
        name = path.name
        if name.endswith(".tar.gz"):
            try:
                with tarfile.open(path, "r:gz") as tf:
                    for member in tf.getmembers():
                        if not member.isfile():
                            continue
                        extracted = tf.extractfile(member)
                        if extracted is None:
                            continue
                        with io.TextIOWrapper(extracted, encoding="utf-8", errors="replace") as fh:
                            _consume_log_lines(
                                member.name,
                                fh,
                                cutoff=cutoff,
                                tab_filter=tab_filter,
                                ui_counts=ui_counts,
                                tab_counts=tab_counts,
                                menu_visit_counts=menu_visit_counts,
                                search_records=search_records,
                                errors=errors,
                                warn_count_ref=warn_count_ref,
                                session_ids=session_ids,
                            )
            except (tarfile.TarError, OSError):
                continue
        elif name.endswith((".jsonl", ".jsonl.gz", ".log", ".log.gz")):
            try:
                opener = gzip.open if name.endswith(".gz") else open
                with opener(path, "rt", encoding="utf-8", errors="replace") as fh:  # type: ignore[call-overload]
                    _consume_log_lines(
                        name,
                        fh,
                        cutoff=cutoff,
                        tab_filter=tab_filter,
                        ui_counts=ui_counts,
                        tab_counts=tab_counts,
                        menu_visit_counts=menu_visit_counts,
                        search_records=search_records,
                        errors=errors,
                        warn_count_ref=warn_count_ref,
                        session_ids=session_ids,
                    )
            except OSError:
                continue

    # menu_search 集計
    zero_counter: Counter[str] = Counter()
    zero_meta: dict[str, dict[str, Any]] = {}
    trans_counter: Counter[tuple[str, str]] = Counter()
    zero_total = 0
    for rec in search_records:
        q = rec["query"]
        if rec["hit_count"] == 0:
            zero_total += 1
            zero_counter[q] += 1
            prev = zero_meta.get(q, {})
            inferred = rec.get("inferred_next_menu") or prev.get("inferred_next_menu", "")
            zero_meta[q] = {
                "last_ts": rec["ts_str"] or prev.get("last_ts", ""),
                "inferred_next_menu": inferred,
            }
        target = rec["selected_menu_id"] or rec.get("inferred_next_menu", "")
        if target:
            trans_counter[(q, target)] += 1

    zero_hit_queries = [
        {
            "query": q,
            "count": cnt,
            "last_ts": zero_meta.get(q, {}).get("last_ts", ""),
            "inferred_next_menu": zero_meta.get(q, {}).get("inferred_next_menu", ""),
        }
        for q, cnt in zero_counter.most_common()
    ]
    search_transitions = [
        {"query": q, "menu": m, "count": cnt} for (q, m), cnt in trans_counter.most_common(30)
    ]
    tag_suggestions = _suggest_tags_for_zero_hit(zero_hit_queries, menu_items)

    # エラー集計 (新しい順で最大 100 件保持)
    error_ctx_counts: Counter[str] = Counter()
    for err in errors:
        ctx = err["last_ui"] or "(操作文脈なし)"
        error_ctx_counts[ctx] += 1
    errors_sorted = sorted(errors, key=lambda e: e["ts"], reverse=True)
    error_details = [
        {
            "ts": e["ts_str"],
            "last_ui": e["last_ui"] or "(不明)",
            "message": e["message"],
            "raw": e["raw"],
        }
        for e in errors_sorted[:100]
    ]

    return {
        "session_count": len(session_ids),
        "total_ui_actions": sum(ui_counts.values()),
        "ui_counts": dict(ui_counts.most_common()),
        "tab_counts": dict(tab_counts.most_common()),
        "menu_visit_counts": dict(menu_visit_counts.most_common()),
        "search_total_count": len(search_records),
        "search_zero_hit_count": zero_total,
        "search_zero_hit_queries": zero_hit_queries,
        "search_transitions": search_transitions,
        "search_tag_suggestions": tag_suggestions,
        "warn_count": warn_count_ref[0],
        "error_count": len(errors),
        "error_context_counts": dict(error_ctx_counts.most_common()),
        "error_details": error_details,
        "errors": [e["raw"] for e in errors[-20:]],
    }


def format_usage_markdown_report(
    summary: dict[str, Any],
    *,
    period_label: str = "全期間",
) -> str:
    """`docs/tasks.md` 運用見直し欄向けの Markdown レポート文字列を生成する。"""
    today_str = datetime.now().strftime("%Y-%m-%d")
    sess_cnt = summary.get("session_count", 0)
    lines: list[str] = [
        f"  - *{today_str} 見直し結果（対象: {period_label} / {sess_cnt} セッション）*:",
        (
            f"    - **操作統計**: UI 操作総数 {summary.get('total_ui_actions', 0)} 件、"
            f"メニュー検索 {summary.get('search_total_count', 0)} 件"
            f"（うち未ヒット {summary.get('search_zero_hit_count', 0)} 件）、"
            f"エラー {summary.get('error_count', 0)} 件（警告 {summary.get('warn_count', 0)} 件）。"
        ),
    ]
    top_ui = list((summary.get("ui_counts") or {}).items())[:8]
    if top_ui:
        top_str = ", ".join(f"`{k}` ({v}回)" for k, v in top_ui)
        lines.append(f"    - **頻出操作 Top8**: {top_str}")

    suggestions = summary.get("search_tag_suggestions") or []
    if suggestions:
        sug_str = "; ".join(
            f"'{s['query']}' ({s['count']}回) → {s['proposal']}" for s in suggestions[:6]
        )
        lines.append(f"    - **未ヒット検索ワード・タグ追加候補**: {sug_str}")

    err_ctx = list((summary.get("error_context_counts") or {}).items())[:5]
    if err_ctx:
        ctx_str = ", ".join(f"`{k}` ({v}件)" for k, v in err_ctx)
        lines.append(f"    - **エラー多発コンテキスト**: {ctx_str}")

    return "\n".join(lines)
