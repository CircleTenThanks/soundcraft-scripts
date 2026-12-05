pragma ComponentBehavior: Bound
import QtQuick

Canvas {
    id: rulerCanvas

    renderTarget: Canvas.Image

    property var beatTimes: []
    property int beatsPerBar: 4
    property real durationSec: 0.0
    property real maxZoom: 80.0
    property real minZoom: 1.0
    property real playheadSec: 0.0
    property real zoomFactor: 1.0

    signal seekRequested(real sec)
    signal zoomChangedRequested(real newZoom)

    function _findScrollView() {
        let p = rulerCanvas.parent;
        while (p) {
            if (typeof p.setPendingZoomAnchor === "function") {
                return p;
            }
            p = p.parent;
        }
        return null;
    }

    height: 28

    onBeatTimesChanged: requestPaint()
    onBeatsPerBarChanged: requestPaint()
    onDurationSecChanged: requestPaint()
    onHeightChanged: requestPaint()
    onVisibleChanged: if (visible)
        requestPaint()
    onWidthChanged: requestPaint()
    onZoomFactorChanged: requestPaint()
    Component.onCompleted: requestPaint()

    onPaint: {
        const ctx = getContext("2d");
        const w = rulerCanvas.width;
        const h = rulerCanvas.height;
        if (w <= 0 || h <= 0) {
            return;
        }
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
            const hasBeats = rulerCanvas.beatTimes && rulerCanvas.beatTimes.length > 0;
            if (hasBeats) {
                const beats = rulerCanvas.beatTimes;
                const bpb = Math.max(1, rulerCanvas.beatsPerBar);
                const totalBars = Math.max(1, Math.ceil(beats.length / bpb));
                const avgBarPx = w / totalBars;
                const niceBarSteps = [1, 2, 4, 8, 16, 32];
                let barStep = 32;
                for (let s = 0; s < niceBarSteps.length; s++) {
                    if (avgBarPx * niceBarSteps[s] >= 36) {
                        barStep = niceBarSteps[s];
                        break;
                    }
                }
                const avgBeatPx = avgBarPx / bpb;
                const showBeats = avgBeatPx >= 26;

                ctx.font = "10px sans-serif";
                for (let i = 0; i < beats.length; i++) {
                    const x = (beats[i] / rulerCanvas.durationSec) * w;
                    const barIdx = Math.floor(i / bpb);
                    const beatInBar = i % bpb;
                    if (beatInBar === 0) {
                        ctx.strokeStyle = "#7a7a88";
                        ctx.beginPath();
                        ctx.moveTo(x, h - 12);
                        ctx.lineTo(x, h);
                        ctx.stroke();

                        if (barIdx % barStep === 0) {
                            ctx.fillStyle = "#e0e0e8";
                            ctx.fillText((barIdx + 1) + ".1", x + 3, 14);
                        }
                    } else if (showBeats) {
                        ctx.strokeStyle = "#4d4d58";
                        ctx.beginPath();
                        ctx.moveTo(x, h - 6);
                        ctx.lineTo(x, h);
                        ctx.stroke();

                        if (avgBeatPx >= 38) {
                            ctx.fillStyle = "#9a9aa6";
                            ctx.fillText((barIdx + 1) + "." + (beatInBar + 1), x + 2, 14);
                        }
                    }
                }
            } else {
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
            }
        }
    }

    Rectangle {
        id: rulerPlayheadCap

        color: "#ff4d4f"
        height: 8
        radius: 2
        visible: rulerCanvas.durationSec > 0
        width: 8
        x: rulerCanvas.durationSec > 0 ? Math.max(0, Math.min(rulerCanvas.width - rulerPlayheadCap.width, (rulerCanvas.playheadSec / rulerCanvas.durationSec) * rulerCanvas.width - rulerPlayheadCap.width / 2)) : 0
        y: 0
        z: 5
    }

    MouseArea {
        id: rulerMouse

        property real anchorRatio: 0.0
        property real anchorViewportX: 0.0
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
                const sv = rulerCanvas._findScrollView();
                if (sv) {
                    sv.setPendingZoomAnchor(rulerMouse.anchorRatio, rulerMouse.anchorViewportX);
                }
                const nextZoom = Math.max(rulerCanvas.minZoom, Math.min(rulerCanvas.maxZoom, rulerMouse.dragStartZoom * Math.exp(dy * 0.015)));
                rulerCanvas.zoomChangedRequested(nextZoom);
            }
        }

        onPressed: function (mouse) {
            rulerCanvas.forceActiveFocus();
            rulerMouse.dragStartY = mapToItem(null, mouse.x, mouse.y).y;
            rulerMouse.dragStartZoom = rulerCanvas.zoomFactor;
            rulerMouse.anchorRatio = rulerCanvas.width > 0 ? Math.max(0.0, Math.min(1.0, mouse.x / rulerCanvas.width)) : 0.0;
            const sv = rulerCanvas._findScrollView();
            rulerMouse.anchorViewportX = sv ? mapToItem(sv, mouse.x, 0).x : mouse.x;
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
