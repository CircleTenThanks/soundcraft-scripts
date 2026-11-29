"""PySide6 / QML アプリケーションを起動するための共通ホストヘルパー。"""

from __future__ import annotations

import sys
from collections.abc import Mapping, Sequence
from pathlib import Path

from PySide6.QtCore import QObject, QUrl
from PySide6.QtGui import QGuiApplication
from PySide6.QtQml import QQmlApplicationEngine
from PySide6.QtQuickControls2 import QQuickStyle


def run_qml_app(
    qml_path: str | Path,
    context_objects: Mapping[str, QObject] | None = None,
    *,
    app_name: str = "SoundCraft Tool",
    style: str = "Fusion",
    import_paths: Sequence[str | Path] = (),
    argv: list[str] | None = None,
) -> int:
    """QML アプリケーションを初期化してイベントループを実行する。

    Args:
        qml_path: エントリーポイントとなる Main.qml のパス。
        context_objects: QML コンテキストへ公開する {名前: QObject} のマッピング。
        app_name: アプリケーション表示名。
        style: Qt Quick Controls 2 のスタイル名（既定は Fusion）。
        import_paths: 追加の QML インポートパス。
        argv: コマンドライン引数（省略時は sys.argv）。

    Returns:
        アプリケーションの終了コード。
    """
    QQuickStyle.setStyle(style)
    app = QGuiApplication(argv if argv is not None else sys.argv)
    app.setApplicationName(app_name)

    engine = QQmlApplicationEngine()
    common_components_dir = Path(__file__).resolve().parent / "components"
    engine.addImportPath(str(common_components_dir))
    for path in import_paths:
        engine.addImportPath(str(Path(path).resolve()))

    if context_objects:
        root_ctx = engine.rootContext()
        for name, obj in context_objects.items():
            root_ctx.setContextProperty(name, obj)
        engine.setInitialProperties(dict(context_objects))

    resolved_qml = Path(qml_path).resolve()
    engine.load(QUrl.fromLocalFile(str(resolved_qml)))
    if not engine.rootObjects():
        return 1

    return app.exec()
