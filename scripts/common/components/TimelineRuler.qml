pragma ComponentBehavior: Bound
import QtQuick

Canvas {
    id: rulerCanvas

    property real durationSec: 0.0
    property real maxZoom: 80.0
    property real minZoom: 1.0
    property real playheadSec: 0.0
    property real zoomFactor: 1.0

    signal seekRequested(real sec)
    signal zoomChangedRequested(real newZoom)

    height: 28

    onDurationSecChanged: requestPaint()
    onPlayheadSecChanged: requestPaint()
    onWidthChanged: requestPaint()
    onZoomFactorChanged: requestPaint()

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

        if (rulerCanvas.durationSec > 0) {
            const approxTicks = Math.max(4, Math.floor(w / 100));
            const rawStep = rulerCanvas.durationSec / approxTicks;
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
            for (let t = 0; t <= rulerCanvas.durationSec; t += stepSec) {
                const x = (t / rulerCanvas.durationSec) * w;
                ctx.beginPath();
                ctx.moveTo(x, h - 8);
                ctx.lineTo(x, h);
                ctx.stroke();

                const m = Math.floor(t / 60);
                const sec = Math.floor(t % 60).toString().padStart(2, "0");
                ctx.fillText(m + ":" + sec, x + 3, 14);
            }

            const px = (rulerCanvas.playheadSec / rulerCanvas.durationSec) * w;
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
            const globalY = mapToItem(null, mouse.x, mouse.y).y;
            const dy = globalY - rulerMouse.dragStartY;
            if (Math.abs(dy) > 3) {
                rulerMouse.moved = true;
            }
            if (rulerMouse.moved) {
                const nextZoom = Math.max(rulerCanvas.minZoom, Math.min(rulerCanvas.maxZoom, rulerMouse.dragStartZoom * Math.exp(dy * 0.015)));
                rulerCanvas.zoomChangedRequested(nextZoom);
            }
        }

        onPressed: function (mouse) {
            rulerMouse.dragStartY = mapToItem(null, mouse.x, mouse.y).y;
            rulerMouse.dragStartZoom = rulerCanvas.zoomFactor;
            rulerMouse.moved = false;
        }

        onReleased: function (mouse) {
            if (!rulerMouse.moved && rulerCanvas.durationSec > 0) {
                const sec = Math.max(0.0, Math.min(rulerCanvas.durationSec, (mouse.x / rulerCanvas.width) * rulerCanvas.durationSec));
                rulerCanvas.seekRequested(sec);
            }
        }
    }
}
