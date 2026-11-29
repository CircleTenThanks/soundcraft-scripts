import QtQuick
import QtQuick.Controls
import QtQuick.Layouts

Item {
    id: root

    property var beatTimes: []
    property real durationSec: 0.0
    property real playheadSec: 0.0
    property var waveformPeaks: []
    property real zoomFactor: 1.0

    signal beatAdded(real sec)
    signal beatMoveFinished
    signal beatMoved(int index, real newSec)
    signal beatRemoved(int index)
    signal seekRequested(real sec)

    implicitHeight: 170

    onBeatTimesChanged: canvas.requestPaint()
    onDurationSecChanged: canvas.requestPaint()
    onPlayheadSecChanged: canvas.requestPaint()
    onWaveformPeaksChanged: canvas.requestPaint()
    onZoomFactorChanged: canvas.requestPaint()

    ScrollView {
        id: scrollView

        anchors.fill: parent
        clip: true

        Canvas {
            id: canvas

            property int draggingIndex: -1
            property int hoveredIndex: -1

            height: Math.max(150, scrollView.height - 16)
            width: Math.max(scrollView.width, scrollView.width * root.zoomFactor)

            function findNearestBeatIndex(px) {
                if (root.durationSec <= 0 || !root.beatTimes) {
                    return -1;
                }
                let bestIdx = -1;
                let bestDist = 9.0;
                for (let i = 0; i < root.beatTimes.length; i++) {
                    const bx = (root.beatTimes[i] / root.durationSec) * canvas.width;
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
                const w = canvas.width;
                const h = canvas.height;
                ctx.clearRect(0, 0, w, h);

                // 背景
                ctx.fillStyle = "#1e1e22";
                ctx.fillRect(0, 0, w, h);

                const midY = h / 2.0;
                ctx.strokeStyle = "#33333a";
                ctx.lineWidth = 1;
                ctx.beginPath();
                ctx.moveTo(0, midY);
                ctx.lineTo(w, midY);
                ctx.stroke();

                // 波形ピーク描画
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

                // 拍マーカー描画
                if (root.durationSec > 0 && root.beatTimes) {
                    for (let i = 0; i < root.beatTimes.length; i++) {
                        const x = (root.beatTimes[i] / root.durationSec) * w;
                        const isDownbeat = (i % 4 === 0);
                        const isActive = (i === canvas.draggingIndex || i === canvas.hoveredIndex);
                        ctx.strokeStyle = isActive ? "#ffffff" : (isDownbeat ? "#ffb300" : "#88d4ab");
                        ctx.lineWidth = isActive ? 3.0 : (isDownbeat ? 2.0 : 1.0);
                        ctx.beginPath();
                        ctx.moveTo(x, 0);
                        ctx.lineTo(x, h);
                        ctx.stroke();
                    }
                }

                // 再生ヘッド描画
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
                acceptedButtons: Qt.LeftButton | Qt.RightButton
                anchors.fill: parent
                cursorShape: (canvas.draggingIndex >= 0 || canvas.hoveredIndex >= 0) ? Qt.SplitHCursor : Qt.ArrowCursor
                hoverEnabled: true

                onExited: {
                    if (canvas.hoveredIndex >= 0) {
                        canvas.hoveredIndex = -1;
                        canvas.requestPaint();
                    }
                }

                onPositionChanged: function (mouse) {
                    if (canvas.draggingIndex >= 0 && root.durationSec > 0) {
                        const sec = Math.max(0.0, Math.min(root.durationSec, (mouse.x / canvas.width) * root.durationSec));
                        root.beatMoved(canvas.draggingIndex, sec);
                        return;
                    }
                    const near = canvas.findNearestBeatIndex(mouse.x);
                    if (near !== canvas.hoveredIndex) {
                        canvas.hoveredIndex = near;
                        canvas.requestPaint();
                    }
                }

                onPressed: function (mouse) {
                    if (root.durationSec <= 0) {
                        return;
                    }
                    const sec = Math.max(0.0, Math.min(root.durationSec, (mouse.x / canvas.width) * root.durationSec));
                    const hit = canvas.findNearestBeatIndex(mouse.x);

                    if (mouse.button === Qt.RightButton) {
                        if (hit >= 0) {
                            root.beatRemoved(hit);
                        }
                        return;
                    }

                    if (mouse.modifiers & Qt.ShiftModifier) {
                        root.beatAdded(sec);
                        return;
                    }

                    if (hit >= 0) {
                        canvas.draggingIndex = hit;
                        canvas.requestPaint();
                    } else {
                        root.seekRequested(sec);
                    }
                }

                onReleased: {
                    if (canvas.draggingIndex >= 0) {
                        canvas.draggingIndex = -1;
                        canvas.requestPaint();
                        root.beatMoveFinished();
                    }
                }
            }
        }
    }
}
