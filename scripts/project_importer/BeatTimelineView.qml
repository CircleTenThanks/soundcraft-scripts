pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Controls
import QtQuick.Layouts

Item {
    id: root

    property var beatTimes: []
    property int beatsPerBar: 4
    property bool canDeleteMarker: false
    property real durationSec: 0.0
    property real playheadSec: 0.0
    property int selectedMarkerIndex: 0
    property var tempoMarkers: []
    property string timeSignatureText: "4/4"
    property var waveformPeaks: []
    property real zoomFactor: 1.0

    signal addMarkerRequested
    signal beatMoveFinished
    signal downbeatMoved(int beatIndex, real newSec)
    signal markerMoveFinished
    signal markerMoved(int index, real newSec)
    signal markerSelected(int index)
    signal removeMarkerRequested
    signal seekRequested(real sec)
    signal timeSignatureChangeRequested(int num, int den)
    signal zoomChangedRequested(real newZoom)

    implicitHeight: 245

    function repaintAll() {
        rulerCanvas.requestPaint();
        sigCanvas.requestPaint();
        tempoCanvas.requestPaint();
        waveCanvas.requestPaint();
    }

    onBeatTimesChanged: repaintAll()
    onBeatsPerBarChanged: repaintAll()
    onDurationSecChanged: repaintAll()
    onPlayheadSecChanged: repaintAll()
    onSelectedMarkerIndexChanged: tempoCanvas.requestPaint()
    onTempoMarkersChanged: tempoCanvas.requestPaint()
    onTimeSignatureTextChanged: sigCanvas.requestPaint()
    onWaveformPeaksChanged: waveCanvas.requestPaint()
    onZoomFactorChanged: repaintAll()

    RowLayout {
        anchors.fill: parent
        spacing: 0

        // 左側固定ヘッダー列（+ / - ボタンや拍子表示を常に左端に固定表示）
        ColumnLayout {
            Layout.fillHeight: true
            Layout.preferredWidth: 96
            spacing: 0

            Rectangle {
                Layout.fillWidth: true
                Layout.preferredHeight: 28
                border.color: "#3d3d46"
                color: "#25252b"

                Label {
                    anchors.centerIn: parent
                    color: "#b0b0ba"
                    font.pixelSize: 11
                    text: "ルーラー"
                }
            }

            Rectangle {
                Layout.fillWidth: true
                Layout.preferredHeight: 28
                border.color: "#3d3d46"
                color: "#222228"

                RowLayout {
                    anchors.fill: parent
                    anchors.margins: 2
                    spacing: 2

                    Label {
                        color: "#b0b0ba"
                        font.pixelSize: 11
                        text: "拍子"
                    }

                    ComboBox {
                        id: tsCombo

                        Layout.fillHeight: true
                        Layout.fillWidth: true
                        currentIndex: root.beatsPerBar === 3 ? 1 : (root.beatsPerBar === 6 ? 2 : 0)
                        font.pixelSize: 11
                        model: ["4/4", "3/4", "6/8"]
                        onActivated: function (idx) {
                            if (idx === 0) {
                                root.timeSignatureChangeRequested(4, 4);
                            } else if (idx === 1) {
                                root.timeSignatureChangeRequested(3, 4);
                            } else if (idx === 2) {
                                root.timeSignatureChangeRequested(6, 8);
                            }
                        }
                    }
                }
            }

            Rectangle {
                Layout.fillWidth: true
                Layout.preferredHeight: 34
                border.color: "#3d3d46"
                color: "#222228"

                RowLayout {
                    anchors.fill: parent
                    anchors.margins: 3
                    spacing: 3

                    Label {
                        color: "#b0b0ba"
                        font.pixelSize: 11
                        text: "テンポ"
                    }

                    Button {
                        Layout.fillHeight: true
                        Layout.preferredWidth: 24
                        enabled: root.durationSec > 0
                        padding: 0
                        text: "+"
                        ToolTip.text: "シーク位置に最も近い1拍目へテンポマーカーを追加"
                        ToolTip.visible: hovered
                        onClicked: root.addMarkerRequested()
                    }

                    Button {
                        Layout.fillHeight: true
                        Layout.preferredWidth: 24
                        enabled: root.canDeleteMarker
                        padding: 0
                        text: "-"
                        ToolTip.text: "選択中のテンポマーカーを削除（先頭は削除不可）"
                        ToolTip.visible: hovered
                        onClicked: root.removeMarkerRequested()
                    }
                }
            }

            Rectangle {
                Layout.fillHeight: true
                Layout.fillWidth: true
                border.color: "#3d3d46"
                color: "#1e1e22"

                Label {
                    anchors.centerIn: parent
                    color: "#b0b0ba"
                    font.pixelSize: 11
                    horizontalAlignment: Text.AlignHCenter
                    text: "波形\n(1拍目調整)"
                }
            }
        }

        // 右側スクロール可能 4 段タイムライン
        ScrollView {
            id: scrollView

            Layout.fillHeight: true
            Layout.fillWidth: true
            clip: true

            Column {
                id: timelineCol

                height: Math.max(230, scrollView.height - 16)
                width: Math.max(scrollView.width, scrollView.width * root.zoomFactor)

                // 1段目: ルーラー（クリックでシーク、上下ドラッグでズーム）
                Canvas {
                    id: rulerCanvas

                    height: 28
                    width: timelineCol.width

                    onPaint: {
                        const ctx = getContext("2d");
                        const w = rulerCanvas.width;
                        const h = rulerCanvas.height;
                        ctx.clearRect(0, 0, w, h);

                        ctx.fillStyle = "#2b2b32";
                        ctx.fillRect(0, 0, w, h);

                        ctx.strokeStyle = "#44444e";
                        ctx.lineWidth = 1;
                        ctx.beginPath();
                        ctx.moveTo(0, h - 0.5);
                        ctx.lineTo(w, h - 0.5);
                        ctx.stroke();

                        if (root.durationSec > 0) {
                            const approxTicks = Math.max(4, Math.floor(w / 100));
                            const rawStep = root.durationSec / approxTicks;
                            const niceSteps = [1, 2, 5, 10, 15, 30, 60];
                            let stepSec = 60;
                            for (let s = 0; s < niceSteps.length; s++) {
                                if (niceSteps[s] >= rawStep) {
                                    stepSec = niceSteps[s];
                                    break;
                                }
                            }

                            ctx.fillStyle = "#c8c8d0";
                            ctx.font = "10px sans-serif";
                            ctx.strokeStyle = "#5a5a66";
                            for (let t = 0; t <= root.durationSec; t += stepSec) {
                                const x = (t / root.durationSec) * w;
                                ctx.beginPath();
                                ctx.moveTo(x, h - 8);
                                ctx.lineTo(x, h);
                                ctx.stroke();

                                const m = Math.floor(t / 60);
                                const sec = Math.floor(t % 60).toString().padStart(2, "0");
                                ctx.fillText(m + ":" + sec, x + 3, 14);
                            }

                            const px = (root.playheadSec / root.durationSec) * w;
                            ctx.fillStyle = "#ff4d4f";
                            ctx.beginPath();
                            ctx.moveTo(px - 5, 0);
                            ctx.lineTo(px + 5, 0);
                            ctx.lineTo(px, 10);
                            ctx.closePath();
                            ctx.fill();
                        }
                    }

                    MouseArea {
                        id: rulerMouse

                        property real dragStartY: 0
                        property real dragStartZoom: 1.0
                        property bool moved: false

                        acceptedButtons: Qt.LeftButton
                        anchors.fill: parent
                        cursorShape: Qt.SizeVerCursor
                        preventStealing: true

                        onPositionChanged: function (mouse) {
                            if (!pressed) {
                                return;
                            }
                            const globalY = mapToItem(root, mouse.x, mouse.y).y;
                            const dy = globalY - rulerMouse.dragStartY;
                            if (Math.abs(dy) > 3) {
                                rulerMouse.moved = true;
                            }
                            if (rulerMouse.moved) {
                                const nextZoom = Math.max(1.0, Math.min(80.0, rulerMouse.dragStartZoom * Math.exp(dy * 0.015)));
                                root.zoomChangedRequested(nextZoom);
                            }
                        }

                        onPressed: function (mouse) {
                            rulerMouse.dragStartY = mapToItem(root, mouse.x, mouse.y).y;
                            rulerMouse.dragStartZoom = root.zoomFactor;
                            rulerMouse.moved = false;
                        }

                        onReleased: function (mouse) {
                            if (!rulerMouse.moved && root.durationSec > 0) {
                                const sec = Math.max(0.0, Math.min(root.durationSec, (mouse.x / rulerCanvas.width) * root.durationSec));
                                root.seekRequested(sec);
                            }
                        }
                    }
                }

                // 2段目: 拍子トラック
                Canvas {
                    id: sigCanvas

                    height: 28
                    width: timelineCol.width

                    onPaint: {
                        const ctx = getContext("2d");
                        const w = sigCanvas.width;
                        const h = sigCanvas.height;
                        ctx.clearRect(0, 0, w, h);

                        ctx.fillStyle = "#24242b";
                        ctx.fillRect(0, 0, w, h);

                        ctx.strokeStyle = "#3c3c46";
                        ctx.lineWidth = 1;
                        ctx.beginPath();
                        ctx.moveTo(0, h - 0.5);
                        ctx.lineTo(w, h - 0.5);
                        ctx.stroke();

                        if (root.durationSec > 0 && root.beatTimes && root.beatTimes.length > 0) {
                            const bpb = Math.max(1, root.beatsPerBar);
                            ctx.strokeStyle = "#4c4c58";
                            for (let i = 0; i < root.beatTimes.length; i += bpb) {
                                const x = (root.beatTimes[i] / root.durationSec) * w;
                                ctx.beginPath();
                                ctx.moveTo(x, 0);
                                ctx.lineTo(x, h);
                                ctx.stroke();
                            }

                            const firstX = (root.beatTimes[0] / root.durationSec) * w;
                            ctx.fillStyle = "#8ecae6";
                            ctx.font = "bold 11px sans-serif";
                            ctx.fillText(root.timeSignatureText, Math.max(4, firstX + 4), 18);
                        } else {
                            ctx.fillStyle = "#8ecae6";
                            ctx.font = "bold 11px sans-serif";
                            ctx.fillText(root.timeSignatureText, 6, 18);
                        }
                    }
                }

                // 3段目: テンポトラック（四角マーカー配置・選択・左右ドラッグ）
                Canvas {
                    id: tempoCanvas

                    property int draggingMarker: -1
                    property int hoveredMarker: -1

                    height: 34
                    width: timelineCol.width

                    function findMarkerAt(px) {
                        if (root.durationSec <= 0 || !root.tempoMarkers) {
                            return -1;
                        }
                        let bestIdx = -1;
                        let bestDist = 16.0;
                        for (let i = 0; i < root.tempoMarkers.length; i++) {
                            const mx = (root.tempoMarkers[i].timeSec / root.durationSec) * tempoCanvas.width;
                            const dist = Math.abs(mx - px);
                            if (dist < bestDist) {
                                bestDist = dist;
                                bestIdx = i;
                            }
                        }
                        return bestIdx;
                    }

                    onPaint: {
                        const ctx = getContext("2d");
                        const w = tempoCanvas.width;
                        const h = tempoCanvas.height;
                        ctx.clearRect(0, 0, w, h);

                        ctx.fillStyle = "#202027";
                        ctx.fillRect(0, 0, w, h);

                        ctx.strokeStyle = "#3c3c46";
                        ctx.lineWidth = 1;
                        ctx.beginPath();
                        ctx.moveTo(0, h - 0.5);
                        ctx.lineTo(w, h - 0.5);
                        ctx.stroke();

                        if (root.durationSec <= 0 || !root.tempoMarkers) {
                            return;
                        }

                        // テンポ変化線（階段／斜め）
                        ctx.strokeStyle = "#f4a261";
                        ctx.lineWidth = 1.5;
                        ctx.beginPath();
                        for (let i = 0; i < root.tempoMarkers.length; i++) {
                            const m = root.tempoMarkers[i];
                            const mx = (m.timeSec / root.durationSec) * w;
                            const my = h - 8;
                            if (i === 0) {
                                ctx.moveTo(mx, my);
                            } else {
                                ctx.lineTo(mx, my);
                            }
                        }
                        ctx.lineTo(w, h - 8);
                        ctx.stroke();

                        // 四角マーカー描画
                        for (let i = 0; i < root.tempoMarkers.length; i++) {
                            const m = root.tempoMarkers[i];
                            const mx = (m.timeSec / root.durationSec) * w;
                            const isSelected = (i === root.selectedMarkerIndex);
                            const isHover = (i === tempoCanvas.hoveredMarker);

                            const boxSize = isSelected ? 12 : 10;
                            const bx = Math.max(0, mx - boxSize / 2);
                            const by = (h - boxSize) / 2 - 2;

                            ctx.fillStyle = isSelected ? "#ffb703" : (isHover ? "#ffd166" : "#4ea8de");
                            ctx.fillRect(bx, by, boxSize, boxSize);
                            ctx.strokeStyle = isSelected ? "#ffffff" : "#1d3557";
                            ctx.lineWidth = isSelected ? 2 : 1;
                            ctx.strokeRect(bx, by, boxSize, boxSize);

                            const bpmStr = Number.isInteger(m.bpm) ? String(m.bpm) : m.bpm.toFixed(1);
                            ctx.fillStyle = isSelected ? "#ffffff" : "#d0d0dc";
                            ctx.font = isSelected ? "bold 11px sans-serif" : "11px sans-serif";
                            ctx.fillText(bpmStr + (m.gradual ? " ↗" : ""), bx + boxSize + 4, by + boxSize);
                        }

                        const px = (root.playheadSec / root.durationSec) * w;
                        ctx.strokeStyle = "#ff4d4f";
                        ctx.lineWidth = 1.5;
                        ctx.beginPath();
                        ctx.moveTo(px, 0);
                        ctx.lineTo(px, h);
                        ctx.stroke();
                    }

                    MouseArea {
                        acceptedButtons: Qt.LeftButton
                        anchors.fill: parent
                        cursorShape: (tempoCanvas.draggingMarker >= 0 || tempoCanvas.hoveredMarker >= 0) ? Qt.SplitHCursor : Qt.ArrowCursor
                        hoverEnabled: true
                        preventStealing: true

                        onExited: {
                            if (tempoCanvas.hoveredMarker >= 0) {
                                tempoCanvas.hoveredMarker = -1;
                                tempoCanvas.requestPaint();
                            }
                        }

                        onPositionChanged: function (mouse) {
                            if (tempoCanvas.draggingMarker >= 0 && root.durationSec > 0) {
                                const sec = Math.max(0.0, Math.min(root.durationSec, (mouse.x / tempoCanvas.width) * root.durationSec));
                                root.markerMoved(tempoCanvas.draggingMarker, sec);
                                return;
                            }
                            const near = tempoCanvas.findMarkerAt(mouse.x);
                            if (near !== tempoCanvas.hoveredMarker) {
                                tempoCanvas.hoveredMarker = near;
                                tempoCanvas.requestPaint();
                            }
                        }

                        onPressed: function (mouse) {
                            if (root.durationSec <= 0) {
                                return;
                            }
                            const hit = tempoCanvas.findMarkerAt(mouse.x);
                            if (hit >= 0) {
                                root.markerSelected(hit);
                                tempoCanvas.draggingMarker = hit;
                                tempoCanvas.requestPaint();
                            }
                        }

                        onReleased: {
                            if (tempoCanvas.draggingMarker >= 0) {
                                tempoCanvas.draggingMarker = -1;
                                tempoCanvas.requestPaint();
                                root.markerMoveFinished();
                            }
                        }
                    }
                }

                // 4段目: 波形＆目安拍線エリア（1拍目のみ左右ドラッグ可能）
                Canvas {
                    id: waveCanvas

                    property int draggingDownbeat: -1
                    property int hoveredDownbeat: -1

                    height: Math.max(130, timelineCol.height - rulerCanvas.height - sigCanvas.height - tempoCanvas.height)
                    width: timelineCol.width

                    function findNearestDownbeatIndex(px) {
                        if (root.durationSec <= 0 || !root.beatTimes) {
                            return -1;
                        }
                        const bpb = Math.max(1, root.beatsPerBar);
                        let bestIdx = -1;
                        let bestDist = 16.0;
                        for (let i = 0; i < root.beatTimes.length; i += bpb) {
                            const bx = (root.beatTimes[i] / root.durationSec) * waveCanvas.width;
                            const dist = Math.abs(bx - px);
                            if (dist < bestDist) {
                                bestDist = dist;
                                bestIdx = i;
                            }
                        }
                        return bestIdx;
                    }

                    onPaint: {
                        const ctx = getContext("2d");
                        const w = waveCanvas.width;
                        const h = waveCanvas.height;
                        ctx.clearRect(0, 0, w, h);

                        ctx.fillStyle = "#1e1e22";
                        ctx.fillRect(0, 0, w, h);

                        const midY = h / 2.0;
                        ctx.strokeStyle = "#33333a";
                        ctx.lineWidth = 1;
                        ctx.beginPath();
                        ctx.moveTo(0, midY);
                        ctx.lineTo(w, midY);
                        ctx.stroke();

                        const peaks = root.waveformPeaks;
                        if (peaks && peaks.length > 0) {
                            ctx.fillStyle = "#4c8bf5";
                            const step = w / peaks.length;
                            const barW = Math.max(1.0, step * 0.9);
                            for (let i = 0; i < peaks.length; i++) {
                                const amp = peaks[i] * (h * 0.42);
                                ctx.fillRect(i * step, midY - amp, barW, amp * 2);
                            }
                        }

                        if (root.durationSec > 0 && root.beatTimes) {
                            const bpb = Math.max(1, root.beatsPerBar);
                            for (let i = 0; i < root.beatTimes.length; i++) {
                                const x = (root.beatTimes[i] / root.durationSec) * w;
                                const isDownbeat = (i % bpb === 0);
                                const isActive = (i === waveCanvas.draggingDownbeat || i === waveCanvas.hoveredDownbeat);
                                if (isDownbeat) {
                                    ctx.strokeStyle = isActive ? "#ffffff" : "#ffb300";
                                    ctx.lineWidth = isActive ? 3.0 : 2.0;
                                } else {
                                    ctx.strokeStyle = "rgba(136, 212, 171, 0.35)";
                                    ctx.lineWidth = 1.0;
                                }
                                ctx.beginPath();
                                ctx.moveTo(x, 0);
                                ctx.lineTo(x, h);
                                ctx.stroke();
                            }
                        }

                        if (root.durationSec > 0) {
                            const px = (root.playheadSec / root.durationSec) * w;
                            ctx.strokeStyle = "#ff4d4f";
                            ctx.lineWidth = 2;
                            ctx.beginPath();
                            ctx.moveTo(px, 0);
                            ctx.lineTo(px, h);
                            ctx.stroke();
                        }
                    }

                    MouseArea {
                        acceptedButtons: Qt.LeftButton
                        anchors.fill: parent
                        cursorShape: (waveCanvas.draggingDownbeat >= 0 || waveCanvas.hoveredDownbeat >= 0) ? Qt.SplitHCursor : Qt.ArrowCursor
                        hoverEnabled: true
                        preventStealing: true

                        onExited: {
                            if (waveCanvas.hoveredDownbeat >= 0) {
                                waveCanvas.hoveredDownbeat = -1;
                                waveCanvas.requestPaint();
                            }
                        }

                        onPositionChanged: function (mouse) {
                            if (waveCanvas.draggingDownbeat >= 0 && root.durationSec > 0) {
                                const sec = Math.max(0.0, Math.min(root.durationSec, (mouse.x / waveCanvas.width) * root.durationSec));
                                root.downbeatMoved(waveCanvas.draggingDownbeat, sec);
                                return;
                            }
                            const near = waveCanvas.findNearestDownbeatIndex(mouse.x);
                            if (near !== waveCanvas.hoveredDownbeat) {
                                waveCanvas.hoveredDownbeat = near;
                                waveCanvas.requestPaint();
                            }
                        }

                        onPressed: function (mouse) {
                            if (root.durationSec <= 0) {
                                return;
                            }
                            const hit = waveCanvas.findNearestDownbeatIndex(mouse.x);
                            if (hit >= 0) {
                                waveCanvas.draggingDownbeat = hit;
                                waveCanvas.requestPaint();
                            }
                        }

                        onReleased: {
                            if (waveCanvas.draggingDownbeat >= 0) {
                                waveCanvas.draggingDownbeat = -1;
                                waveCanvas.requestPaint();
                                root.beatMoveFinished();
                            }
                        }
                    }
                }
            }
        }
    }
}
