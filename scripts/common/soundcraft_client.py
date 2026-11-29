"""soundcraft-cli を介して起動中の SoundCraft を操作するクライアント。"""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path
from typing import Any

DEFAULT_CLI_PATH = Path("/Users/makio/Git/CircleTenThanks/soundcraft/target/release/soundcraft-cli")


class SoundCraftError(RuntimeError):
    """SoundCraft CLI 呼び出し時のエラー。"""


class SoundCraftClient:
    """soundcraft-cli app --port <port> をラップするクライアントクラス。"""

    def __init__(
        self,
        port: int = 7801,
        cli_path: str | Path | None = None,
        timeout: float = 30.0,
    ) -> None:
        """クライアントを初期化する。

        Args:
            port: SoundCraft の制御用 TCP ポート番号。
            cli_path: soundcraft-cli バイナリのパス。未指定時は環境変数または既定パスを使用。
            timeout: コマンド実行のタイムアウト秒数。
        """
        self.port = port
        env_cli = os.environ.get("SOUNDCRAFT_CLI_PATH")
        self.cli_path = Path(cli_path or env_cli or DEFAULT_CLI_PATH)
        self.timeout = timeout

    def _run(self, args: list[str]) -> Any:
        """soundcraft-cli を実行し、標準出力の JSON をパースして返す。"""
        if not self.cli_path.exists():
            raise SoundCraftError(f"soundcraft-cli が見つかりません: {self.cli_path}")

        cmd = [str(self.cli_path), "app", "--port", str(self.port), *args]
        try:
            completed = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                timeout=self.timeout,
                check=False,
            )
        except subprocess.TimeoutExpired as exc:
            raise SoundCraftError(
                f"soundcraft-cli の実行がタイムアウトしました ({self.timeout}s): {' '.join(args)}"
            ) from exc
        except OSError as exc:
            raise SoundCraftError(f"soundcraft-cli の起動に失敗しました: {exc}") from exc

        if completed.returncode != 0:
            detail = completed.stderr.strip() or completed.stdout.strip()
            raise SoundCraftError(
                f"SoundCraft コマンドが失敗しました (code={completed.returncode}): {detail}"
            )

        stdout = completed.stdout.strip()
        if not stdout:
            return {}
        try:
            return json.loads(stdout)
        except json.JSONDecodeError:
            return stdout

    def session_inspect(self, detail: str = "summary") -> dict[str, Any]:
        """現在のセッション状態を取得する。"""
        payload = json.dumps({"detail": detail})
        result = self._run(["session.inspect", payload])
        if not isinstance(result, dict):
            raise SoundCraftError(f"session.inspect の応答形式が不正です: {result}")
        return result

    def track_inspect(self, track: int | str) -> dict[str, Any]:
        """指定トラックの詳細情報を取得する。"""
        payload = json.dumps({"track": track})
        result = self._run(["track.inspect", payload])
        if not isinstance(result, dict):
            raise SoundCraftError(f"track.inspect の応答形式が不正です: {result}")
        return result

    def engine_commands(self, filter_text: str | None = None) -> list[dict[str, Any]]:
        """利用可能な SoundCraft コマンド一覧を取得する。"""
        params: dict[str, Any] = {}
        if filter_text is not None:
            params["filter"] = filter_text
        result = self._run(["engine.commands", json.dumps(params)])
        if not isinstance(result, list):
            raise SoundCraftError(f"engine.commands の応答形式が不正です: {result}")
        return result

    def execute(
        self,
        command: str,
        params: dict[str, Any] | None = None,
    ) -> Any:
        """engine.execute 経由で任意コマンドを実行する。"""
        payload = json.dumps(
            {
                "command": command,
                "params": params or {},
            }
        )
        return self._run(["engine.execute", payload])
