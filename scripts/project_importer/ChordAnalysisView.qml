pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Controls
import QtQuick.Dialogs
import QtQuick.Layouts
import "../common/components"

ColumnLayout {
    id: root

    required property var chordBridge

    spacing: 8

    FileDialog {
        id: chordJsonDialog

        currentFolder: root.chordBridge.workDirUrl
        nameFilters: ["コード進行 JSON (*.json)", "すべてのファイル (*)"]
        title: "保存済みコード進行 JSON を開く"
        onAccepted: root.chordBridge.loadChordJson(chordJsonDialog.selectedFile)
    }

    GroupBox {
        Layout.fillWidth: true
        title: "コード検出設定 & ズーム"

        ColumnLayout {
            anchors.fill: parent
            spacing: 6

            RowLayout {
                Layout.fillWidth: true
                spacing: 8

                Label {
                    text: "対象トラック:"
                }

                ComboBox {
                    id: trackCombo

                    Layout.fillWidth: true
                    currentIndex: root.chordBridge.selectedAudioTrackIndex
                    enabled: !root.chordBridge.busy
                    model: root.chordBridge.audioTrackLabels
                    onActivated: function (idx) {
                        root.chordBridge.selectedAudioTrackIndex = idx;
                    }
                }

                Button {
                    enabled: !root.chordBridge.busy
                    text: "トラック一覧を更新"
                    onClicked: root.chordBridge.refreshTracks()
                }
            }

            RowLayout {
                Layout.fillWidth: true
                spacing: 8

                Label {
                    Layout.alignment: Qt.AlignTop
                    Layout.preferredWidth: 118
                    padding: 4
                    text: "併用 MIDI セット:"
                }

                ColumnLayout {
                    Layout.fillWidth: true
                    Layout.minimumWidth: 0
                    Layout.preferredWidth: 0
                    spacing: 4

                    Flow {
                        Layout.fillWidth: true
                        Layout.minimumWidth: 0
                        Layout.preferredWidth: 0
                        spacing: 10

                        Repeater {
                            model: root.chordBridge.midiTrackItems

                            delegate: CheckBox {
                                id: midiCheck

                                required property int index
                                required property var modelData

                                checked: midiCheck.modelData.checked
                                enabled: !root.chordBridge.busy
                                text: midiCheck.modelData.name + " (" + midiCheck.modelData.kind + ", id:" + midiCheck.modelData.id + (midiCheck.modelData.muted ? ", ミュート中" : "") + ")"
                                onToggled: root.chordBridge.setMidiTrackChecked(midiCheck.index, midiCheck.checked)
                            }
                        }

                        Label {
                            color: "#6B7280"
                            font.pixelSize: 12
                            padding: 4
                            text: "（「トラック一覧を更新」を押すと SoundCraft 上の MIDI トラックが表示されます）"
                            visible: root.chordBridge.midiTrackItems.length === 0
                        }
                    }

                    Rectangle {
                        Layout.fillWidth: true
                        Layout.minimumWidth: 0
                        Layout.preferredWidth: 0
                        border.color: "#B8D0E8"
                        border.width: 1
                        color: "#F0F6FC"
                        implicitHeight: midiHintLabel.implicitHeight + 10
                        radius: 4

                        Label {
                            id: midiHintLabel

                            anchors.left: parent.left
                            anchors.margins: 5
                            anchors.right: parent.right
                            anchors.top: parent.top
                            color: "#2B3A4A"
                            font.pixelSize: 11
                            text: "※ 右手 (Right Hand)＋左手 (Left Hand) のようなスケッチ MIDI をセットで複数チェックすると、音声解析に加えて MIDI の正確な構成音・最低音（ベース音）も併用してコード・オンコード・転調の検出精度を高められます。\n前提: 選択する MIDI は「テンポ倍率変換」や「トラック同期」等で対象オーディオと位置・テンポが揃っている必要があります（ズレたトラックを混ぜると精度が下がります）。音声のみで検出する場合はすべて未チェックにしてください。"
                            wrapMode: Text.WordWrap
                        }
                    }
                }
            }

            Flow {
                Layout.fillWidth: true
                Layout.minimumWidth: 0
                Layout.preferredWidth: 0
                spacing: 8

                Button {
                    enabled: !root.chordBridge.busy
                    highlighted: true
                    text: root.chordBridge.busy ? "検出中..." : "コード検出を実行"
                    onClicked: {
                        if (root.chordBridge.hasExistingResult) {
                            reanalyzeConfirmDialog.open();
                        } else {
                            root.chordBridge.analyzeChords();
                        }
                    }
                }

                Button {
                    ToolTip.delay: 250
                    ToolTip.text: "直前のコード再検出や上書き読込の直前に自動保存された編集状態へ復旧します"
                    ToolTip.visible: hovered
                    enabled: !root.chordBridge.busy && root.chordBridge.hasReanalyzeBackup
                    text: "検出前バックアップ復元"
                    onClicked: root.chordBridge.restoreLatestBackup()
                }

                Button {
                    enabled: !root.chordBridge.busy && root.chordBridge.durationSec > 0
                    text: "JSON 保存"
                    onClicked: root.chordBridge.saveChordJson()
                }

                Button {
                    enabled: !root.chordBridge.busy
                    text: "JSON を開く"
                    onClicked: chordJsonDialog.open()
                }

                Button {
                    enabled: !root.chordBridge.busy && root.chordBridge.durationSec > 0
                    highlighted: true
                    text: "マーカーに反映"
                    onClicked: root.chordBridge.applyToSoundCraftMarkers()
                }

                Button {
                    enabled: !root.chordBridge.busy
                    text: "マーカーから復元"
                    onClicked: root.chordBridge.restoreFromSoundCraftMarkers()
                }

                RowLayout {
                    spacing: 6

                    Label {
                        font.pixelSize: 12
                        text: "ズーム:"
                    }

                    Slider {
                        id: zoomSlider

                        Layout.preferredWidth: 110
                        from: 1.0
                        to: 80.0
                        value: 1.0
                    }

                    Label {
                        Layout.preferredWidth: 42
                        font.pixelSize: 12
                        text: zoomSlider.value.toFixed(1) + "x"
                    }
                }
            }
        }
    }

    GroupBox {
        Layout.fillWidth: true
        Layout.preferredHeight: 316
        title: "キートラック・コードトラック & 波形（ルーラー上下ドラッグでズーム / コードクリックで和音試聴・候補表示）"

        ColumnLayout {
            anchors.fill: parent
            spacing: 4

            Flow {
                Layout.fillWidth: true
                Layout.minimumWidth: 0
                Layout.preferredWidth: 0
                spacing: 8

                Label {
                    font.bold: true
                    padding: 4
                    text: "推定キー: " + root.chordBridge.keyName + " (BPM: " + root.chordBridge.bpm.toFixed(1) + ")" + (root.chordBridge.usedMidiAnalysis ? " [音声+MIDI併用]" : "")
                }

                Button {
                    enabled: root.chordBridge.suspectCount > 0
                    text: "次の要確認へ (⚠ " + root.chordBridge.suspectCount + "件)"
                    onClicked: root.chordBridge.jumpToNextSuspect()
                }

                Button {
                    enabled: root.chordBridge.selectedSegmentIndex >= 0
                    text: "選択区間を2分割"
                    onClicked: root.chordBridge.splitSelectedSegment()
                }

                Button {
                    checkable: true
                    checked: root.chordBridge.splitMode
                    enabled: root.chordBridge.durationSec > 0
                    highlighted: root.chordBridge.splitMode
                    text: root.chordBridge.splitMode ? "✂ 分割モード ON" : "✂ カーソル分割"
                    ToolTip.delay: 300
                    ToolTip.text: "ONにするとコードトラック上のマウス位置を拍グリッドで一発分割できます"
                    ToolTip.visible: hovered
                    onToggled: root.chordBridge.splitMode = checked
                }

                ComboBox {
                    id: snapDivCombo

                    Layout.preferredWidth: 118
                    currentIndex: [1, 2, 3, 4].indexOf(root.chordBridge.splitSnapDiv)
                    enabled: root.chordBridge.durationSec > 0
                    model: ["1拍単位", "1/2拍 (付点)", "1/3拍 (3連)", "1/4拍 (16分)"]
                    onActivated: idx => {
                        root.chordBridge.splitSnapDiv = [1, 2, 3, 4][idx] || 2;
                    }
                }

                Button {
                    enabled: root.chordBridge.selectedSegmentIndex >= 0 && root.chordBridge.selectedSegmentIndex < root.chordBridge.segments.length - 1
                    text: "次の区間と結合"
                    onClicked: root.chordBridge.mergeSelectedWithNext()
                }
            }

            TimelineScrollView {
                id: trackScroll

                Layout.fillHeight: true
                Layout.fillWidth: true
                autoFollow: root.chordBridge.playing
                durationSec: root.chordBridge.durationSec
                playheadSec: root.chordBridge.playheadSec

                Item {
                    id: timelineContent

                    height: trackScroll.height > 16 ? trackScroll.height - 16 : 176
                    implicitWidth: width
                    width: Math.min(32000, Math.max(100, trackScroll.width, trackScroll.width * zoomSlider.value))
                    onWidthChanged: trackScroll.syncContentWidth()

                    TimelineRuler {
                        id: ruler

                        anchors.left: parent.left
                        anchors.right: parent.right
                        anchors.top: parent.top
                        beatTimes: root.chordBridge.beatTimes
                        beatsPerBar: root.chordBridge.beatsPerBar
                        durationSec: root.chordBridge.durationSec
                        playheadSec: root.chordBridge.playheadSec
                        zoomFactor: zoomSlider.value
                        onSeekRequested: function (sec) {
                            root.chordBridge.seekTo(sec);
                        }
                        onZoomChangedRequested: function (newZoom) {
                            zoomSlider.value = newZoom;
                        }
                    }

                    // キートラック（転調・キー切り替わり表示）
                    Rectangle {
                        id: keyTrackArea

                        anchors.left: parent.left
                        anchors.right: parent.right
                        anchors.top: ruler.bottom
                        color: "#171922"
                        height: 24

                        Repeater {
                            model: root.chordBridge.keySegments

                            delegate: Rectangle {
                                id: keyBlock

                                required property int index
                                required property var modelData

                                readonly property real dur: Math.max(0.01, root.chordBridge.durationSec)

                                border.color: "#3f51b5"
                                border.width: 1
                                color: (keyBlock.index % 2 === 0) ? "rgba(48, 79, 154, 0.55)" : "rgba(0, 121, 107, 0.55)"
                                height: keyTrackArea.height - 4
                                radius: 3
                                width: Math.max(16, ((modelData.endSec - modelData.startSec) / dur) * keyTrackArea.width - 2)
                                x: (modelData.startSec / dur) * keyTrackArea.width
                                y: 2

                                Label {
                                    anchors.fill: parent
                                    anchors.leftMargin: 6
                                    anchors.rightMargin: 4
                                    color: "#e8eaf6"
                                    elide: Text.ElideRight
                                    font.bold: true
                                    font.pixelSize: 11
                                    text: "♪ " + keyBlock.modelData.keyName + " (" + keyBlock.modelData.barLabel + ")"
                                    verticalAlignment: Text.AlignVCenter
                                }

                                MouseArea {
                                    anchors.fill: parent
                                    cursorShape: Qt.PointingHandCursor
                                    onClicked: {
                                        root.forceActiveFocus();
                                        root.chordBridge.seekTo(keyBlock.modelData.startSec);
                                    }
                                }
                            }
                        }
                    }

                    // コードブロックトラック
                    Rectangle {
                        id: chordTrackArea

                        anchors.left: parent.left
                        anchors.right: parent.right
                        anchors.top: keyTrackArea.bottom
                        color: "#1a1b22"
                        height: 52

                        Repeater {
                            model: root.chordBridge.segments

                            delegate: Rectangle {
                                id: segBlock

                                required property int index
                                required property var modelData

                                readonly property real dur: Math.max(0.01, root.chordBridge.durationSec)
                                readonly property bool isLocked: Boolean(modelData.isLocked)
                                readonly property bool isPredicted: Boolean(modelData.isPredicted)
                                readonly property bool isSelected: segBlock.index === root.chordBridge.selectedSegmentIndex
                                readonly property int suspectLevel: Number(modelData.suspectLevel || 0)

                                border.color: isSelected ? "#ffffff" : (suspectLevel >= 2 ? "#ef5350" : (suspectLevel === 1 ? "#ffa726" : (isPredicted ? "#ba68c8" : (isLocked ? "#4caf50" : "#44485a"))))
                                border.width: isSelected ? 2 : (suspectLevel >= 2 ? 1.5 : 1)
                                color: isSelected ? "rgba(66, 145, 215, 0.82)" : (suspectLevel >= 2 ? "rgba(198, 40, 40, 0.56)" : (suspectLevel === 1 ? "rgba(210, 125, 25, 0.48)" : (isPredicted ? "rgba(130, 50, 165, 0.46)" : (isLocked ? "rgba(46, 125, 80, 0.48)" : "rgba(62, 68, 88, 0.72)"))))
                                height: chordTrackArea.height - 6
                                radius: 4
                                width: Math.max(10, ((modelData.endSec - modelData.startSec) / dur) * chordTrackArea.width - 2)
                                x: (modelData.startSec / dur) * chordTrackArea.width
                                y: 3

                                ColumnLayout {
                                    anchors.fill: parent
                                    anchors.margins: 3
                                    spacing: 1

                                    Label {
                                        color: "#c0c8dc"
                                        font.pixelSize: 9
                                        text: segBlock.modelData.barLabel + (segBlock.suspectLevel >= 2 ? " ⚠" : (segBlock.suspectLevel === 1 ? " !" : (segBlock.isPredicted ? " ★" : (segBlock.isLocked ? " ✓" : ""))))
                                    }

                                    Label {
                                        Layout.fillWidth: true
                                        color: "#ffffff"
                                        elide: Text.ElideRight
                                        font.bold: true
                                        font.pixelSize: 13
                                        text: segBlock.modelData.chord
                                    }

                                    Label {
                                        color: "#e9d5ff"
                                        elide: Text.ElideRight
                                        font.pixelSize: 10
                                        text: "元:" + String(segBlock.modelData.prePredictChord || "")
                                        visible: segBlock.modelData.isPredicted && segBlock.width >= 78 && String(segBlock.modelData.prePredictChord || "") !== "" && String(segBlock.modelData.prePredictChord || "") !== String(segBlock.modelData.chord)
                                    }
                                }

                                MouseArea {
                                    acceptedButtons: Qt.LeftButton | Qt.RightButton
                                    anchors.fill: parent
                                    cursorShape: root.chordBridge.splitMode ? Qt.CrossCursor : Qt.PointingHandCursor
                                    enabled: !root.chordBridge.splitMode
                                    hoverEnabled: true
                                    ToolTip.delay: 250
                                    ToolTip.text: segBlock.modelData.isPredicted && String(segBlock.modelData.prePredictChord || "") !== String(segBlock.modelData.chord) ? ("★ 先読み変更済: " + segBlock.modelData.chord + "（先読み前: " + segBlock.modelData.prePredictChord + "）") : ""
                                    ToolTip.visible: containsMouse && ToolTip.text.length > 0
                                    onClicked: mouse => {
                                        root.forceActiveFocus();
                                        root.chordBridge.selectSegment(segBlock.index);
                                        if (mouse.button === Qt.RightButton) {
                                            chordContextMenu.targetSegIndex = segBlock.index;
                                            chordContextMenu.targetChord = segBlock.modelData.chord;
                                            chordContextMenu.targetPrePredictChord = String(segBlock.modelData.prePredictChord || "");
                                            chordContextMenu.targetIsPredicted = Boolean(segBlock.modelData.isPredicted);
                                            chordContextMenu.popup();
                                        }
                                    }
                                }
                            }
                        }

                        Menu {
                            id: chordContextMenu

                            property string targetChord: ""
                            property bool targetIsPredicted: false
                            property string targetPrePredictChord: ""
                            property int targetSegIndex: -1

                            MenuItem {
                                text: chordContextMenu.targetChord ? ("コードをコピー (" + chordContextMenu.targetChord + ")") : "コードをコピー"
                                onTriggered: root.chordBridge.copySegmentChord(chordContextMenu.targetSegIndex)
                            }

                            MenuItem {
                                enabled: root.chordBridge.hasCopiedChord
                                text: root.chordBridge.hasCopiedChord ? ("コードを貼り付け (" + root.chordBridge.copiedChord + ")") : "コードを貼り付け"
                                onTriggered: root.chordBridge.pasteChordToSegment(chordContextMenu.targetSegIndex)
                            }

                            MenuItem {
                                enabled: chordContextMenu.targetIsPredicted && chordContextMenu.targetPrePredictChord.length > 0 && chordContextMenu.targetPrePredictChord !== chordContextMenu.targetChord
                                text: chordContextMenu.targetPrePredictChord ? ("★ 先読み前の「" + chordContextMenu.targetPrePredictChord + "」に戻す") : "先読み前のコードに戻す"
                                visible: enabled
                                onTriggered: root.chordBridge.revertSegmentToPrePredictChord(chordContextMenu.targetSegIndex)
                            }
                        }

                        // 分割モード時のホバー拍グリッドガイド線 & クリック一発分割オーバーレイ
                        Item {
                            id: splitHoverOverlay

                            property int hoverSegIndex: -1
                            property string hoverBeatLabel: ""
                            property real hoverSnapSec: -1
                            property real hoverSnapX: -1

                            anchors.fill: parent
                            visible: root.chordBridge.splitMode && root.chordBridge.durationSec > 0
                            z: 10

                            function updateSnapFromX(mx) {
                                const dur = Math.max(0.01, root.chordBridge.durationSec);
                                const rawSec = Math.max(0.0, Math.min(dur, (mx / Math.max(1, width)) * dur));
                                const beats = root.chordBridge.beatTimes || [];
                                const div = Math.max(1, root.chordBridge.splitSnapDiv);
                                const bpb = Math.max(1, root.chordBridge.beatsPerBar);

                                let beatPos = 0.0;
                                if (beats.length >= 2) {
                                    if (rawSec <= beats[0]) {
                                        beatPos = 0.0;
                                    } else {
                                        let found = false;
                                        for (let i = 0; i < beats.length - 1; i++) {
                                            if (beats[i] <= rawSec && rawSec <= beats[i + 1]) {
                                                const span = Math.max(1e-6, beats[i + 1] - beats[i]);
                                                beatPos = i + (rawSec - beats[i]) / span;
                                                found = true;
                                                break;
                                            }
                                        }
                                        if (!found) {
                                            const step = Math.max(0.05, beats[beats.length - 1] - beats[beats.length - 2]);
                                            beatPos = (beats.length - 1) + (rawSec - beats[beats.length - 1]) / step;
                                        }
                                    }
                                    beatPos = Math.round(beatPos * div) / div;
                                    const lo = Math.max(0, Math.min(beats.length - 1, Math.floor(beatPos)));
                                    const hi = Math.min(beats.length - 1, lo + 1);
                                    const frac = beatPos - lo;
                                    const snapSec = beats[lo] + (beats[hi] - beats[lo]) * frac;
                                    hoverSnapSec = snapSec;
                                    hoverSnapX = (snapSec / dur) * width;
                                } else {
                                    hoverSnapSec = rawSec;
                                    hoverSnapX = mx;
                                }

                                const barNum = Math.floor(beatPos / bpb) + 1;
                                const rem = beatPos - Math.floor(beatPos / bpb) * bpb;
                                const wb = Math.floor(rem + 1e-4);
                                const fr = rem - wb;
                                hoverBeatLabel = barNum + "." + (wb + 1) + (fr > 0.05 ? ("." + Math.round(fr * 100)) : "");

                                const segs = root.chordBridge.segments || [];
                                let segIdx = -1;
                                for (let k = 0; k < segs.length; k++) {
                                    if (hoverSnapSec > segs[k].startSec + 0.05 && hoverSnapSec < segs[k].endSec - 0.05) {
                                        segIdx = k;
                                        break;
                                    }
                                }
                                hoverSegIndex = segIdx;
                                splitGuideCanvas.requestPaint();
                            }

                            Canvas {
                                id: splitGuideCanvas

                                anchors.fill: parent
                                renderTarget: Canvas.Image
                                onHeightChanged: requestPaint()
                                onWidthChanged: requestPaint()
                                onPaint: {
                                    if (width <= 0 || height <= 0) {
                                        return;
                                    }
                                    const ctx = getContext("2d");
                                    ctx.clearRect(0, 0, width, height);
                                    if (!splitHoverOverlay.visible || splitHoverOverlay.hoverSnapX < 0) {
                                        return;
                                    }
                                    const dur = Math.max(0.01, root.chordBridge.durationSec);
                                    const beats = root.chordBridge.beatTimes || [];
                                    const div = Math.max(1, root.chordBridge.splitSnapDiv);
                                    const bpb = Math.max(1, root.chordBridge.beatsPerBar);

                                    // 細かいスナップグリッドの薄いガイド線を描画
                                    if (beats.length >= 2) {
                                        ctx.strokeStyle = "rgba(0, 229, 255, 0.16)";
                                        ctx.lineWidth = 1;
                                        for (let i = 0; i < beats.length - 1; i++) {
                                            for (let d = 0; d < div; d++) {
                                                const t = beats[i] + (beats[i + 1] - beats[i]) * (d / div);
                                                const gx = (t / dur) * width;
                                                ctx.beginPath();
                                                ctx.moveTo(gx, 0);
                                                ctx.lineTo(gx, height);
                                                ctx.stroke();
                                            }
                                        }
                                    }

                                    // カーソル直下のスナップ分割線
                                    const sx = splitHoverOverlay.hoverSnapX;
                                    ctx.strokeStyle = splitHoverOverlay.hoverSegIndex >= 0 ? "#00e5ff" : "#ff6e40";
                                    ctx.lineWidth = 2;
                                    ctx.beginPath();
                                    ctx.moveTo(sx, 0);
                                    ctx.lineTo(sx, height);
                                    ctx.stroke();

                                    if (splitHoverOverlay.hoverBeatLabel.length > 0) {
                                        ctx.fillStyle = "#00e5ff";
                                        ctx.font = "bold 10px sans-serif";
                                        ctx.fillText("✂ " + splitHoverOverlay.hoverBeatLabel, Math.min(width - 56, sx + 4), 12);
                                    }
                                }
                            }

                            MouseArea {
                                acceptedButtons: Qt.LeftButton | Qt.RightButton
                                anchors.fill: parent
                                cursorShape: Qt.SplitHCursor
                                hoverEnabled: true
                                onClicked: mouse => {
                                    root.forceActiveFocus();
                                    if (mouse.button === Qt.RightButton) {
                                        const dur = Math.max(0.01, root.chordBridge.durationSec);
                                        const rawSec = Math.max(0.0, Math.min(dur, (mouse.x / Math.max(1, width)) * dur));
                                        const tolSec = Math.max(0.15, (14.0 / Math.max(1, width)) * dur);
                                        root.chordBridge.mergeBoundaryAtSec(rawSec, tolSec);
                                        return;
                                    }
                                    splitHoverOverlay.updateSnapFromX(mouse.x);
                                    if (splitHoverOverlay.hoverSegIndex >= 0 && splitHoverOverlay.hoverSnapSec >= 0) {
                                        root.chordBridge.splitSegmentAtSec(splitHoverOverlay.hoverSegIndex, splitHoverOverlay.hoverSnapSec);
                                    }
                                }
                                onExited: {
                                    splitHoverOverlay.hoverSnapX = -1;
                                    splitGuideCanvas.requestPaint();
                                }
                                onPositionChanged: mouse => {
                                    splitHoverOverlay.updateSnapFromX(mouse.x);
                                }
                            }
                        }
                    }

                    // コードトラック下の波形レーン
                    Rectangle {
                        id: waveformArea

                        anchors.bottom: parent.bottom
                        anchors.left: parent.left
                        anchors.right: parent.right
                        anchors.top: chordTrackArea.bottom
                        color: "#14151b"

                        Canvas {
                            id: waveGuideCanvas

                            anchors.fill: parent
                            renderTarget: Canvas.Image
                            Component.onCompleted: requestPaint()
                            onHeightChanged: requestPaint()
                            onVisibleChanged: if (visible)
                                requestPaint()
                            onWidthChanged: requestPaint()
                            onPaint: {
                                const w = width;
                                const h = height;
                                if (w <= 0 || h <= 0) {
                                    return;
                                }
                                const ctx = getContext("2d");
                                ctx.clearRect(0, 0, w, h);

                                const dur = root.chordBridge.durationSec;
                                const beats = root.chordBridge.beatTimes;
                                const bpb = Math.max(1, root.chordBridge.beatsPerBar);
                                if (dur > 0 && beats && beats.length > 0) {
                                    for (let i = 0; i < beats.length; i++) {
                                        const bx = (beats[i] / dur) * w;
                                        const isDownbeat = (i % bpb) === 0;
                                        ctx.strokeStyle = isDownbeat ? "rgba(255, 255, 255, 0.22)" : "rgba(255, 255, 255, 0.06)";
                                        ctx.lineWidth = isDownbeat ? 1.2 : 1;
                                        ctx.beginPath();
                                        ctx.moveTo(bx, 0);
                                        ctx.lineTo(bx, h);
                                        ctx.stroke();
                                    }
                                }

                                const peaks = root.chordBridge.waveformPeaks;
                                if (peaks && peaks.length > 0) {
                                    ctx.fillStyle = "rgba(100, 175, 255, 0.65)";
                                    const midY = h * 0.5;
                                    const n = peaks.length;
                                    for (let i = 0; i < n; i++) {
                                        const x = (i / n) * w;
                                        const amp = peaks[i] * (h * 0.45);
                                        ctx.fillRect(x, midY - amp, Math.max(1, w / n), amp * 2);
                                    }
                                }
                            }

                            Connections {
                                function onBeatTimesChanged() {
                                    waveGuideCanvas.requestPaint();
                                }
                                function onDurationSecChanged() {
                                    waveGuideCanvas.requestPaint();
                                }
                                function onWaveformPeaksChanged() {
                                    waveGuideCanvas.requestPaint();
                                }
                                target: root.chordBridge
                            }
                        }

                        PlayheadOverlay {
                            durationSec: root.chordBridge.durationSec
                            playheadSec: root.chordBridge.playheadSec
                        }

                        MouseArea {
                            anchors.fill: parent
                            onClicked: function (mouse) {
                                root.forceActiveFocus();
                                if (root.chordBridge.durationSec > 0) {
                                    const sec = Math.max(0.0, Math.min(root.chordBridge.durationSec, (mouse.x / waveformArea.width) * root.chordBridge.durationSec));
                                    root.chordBridge.seekTo(sec);
                                }
                            }
                        }
                    }
                }
            }

            PlaybackTransportBar {
                Layout.fillWidth: true
                Layout.minimumWidth: 0
                Layout.preferredWidth: 0
                chordOverlayVolume: root.chordBridge.chordOverlayVolume
                clickMuted: root.chordBridge.clickMuted
                clickVolume: root.chordBridge.clickVolume
                durationSec: root.chordBridge.durationSec
                musicMuted: root.chordBridge.musicMuted
                musicVolume: root.chordBridge.musicVolume
                playWithChords: root.chordBridge.playWithChords
                playheadSec: root.chordBridge.playheadSec
                playing: root.chordBridge.playing
                showChordOverlay: true
                onChordOverlayVolumeMoved: value => root.chordBridge.chordOverlayVolume = value
                onClickMuteToggled: checked => root.chordBridge.clickMuted = checked
                onClickVolumeMoved: value => root.chordBridge.clickVolume = value
                onMusicMuteToggled: checked => root.chordBridge.musicMuted = checked
                onMusicVolumeMoved: value => root.chordBridge.musicVolume = value
                onPlayWithChordsToggled: checked => root.chordBridge.playWithChords = checked
                onSeekToStartRequested: root.chordBridge.seekToStart()
                onStepBarRequested: delta => root.chordBridge.stepBar(delta)
                onStopPlaybackRequested: root.chordBridge.stopPlayback()
                onTogglePlaybackRequested: root.chordBridge.togglePlayback()
            }
        }
    }

    GroupBox {
        Layout.fillHeight: true
        Layout.fillWidth: true
        title: "Chord Assistant（候補クリックで和音試聴 / ダブルクリックまたは「適用」で確定）"

        RowLayout {
            anchors.fill: parent
            spacing: 12

            // 左パネル: 選択区間の編集
            ColumnLayout {
                Layout.fillHeight: true
                Layout.preferredWidth: 260
                spacing: 8

                Label {
                    font.bold: true
                    text: root.chordBridge.selectedSegmentTimeLabel
                }

                RowLayout {
                    Layout.fillWidth: true
                    spacing: 6

                    Label {
                        text: "確定コード:"
                    }

                    TextField {
                        id: manualChordField

                        Layout.fillWidth: true
                        enabled: root.chordBridge.selectedSegmentIndex >= 0
                        placeholderText: "例: Em7"
                        selectByMouse: true
                        text: root.chordBridge.selectedSegmentChord
                        onAccepted: {
                            root.chordBridge.applyChordToSelectedSegment(manualChordField.text);
                            manualChordField.focus = false;
                            root.forceActiveFocus();
                        }
                    }
                }

                RowLayout {
                    Layout.fillWidth: true
                    spacing: 6

                    Button {
                        Layout.fillWidth: true
                        enabled: root.chordBridge.selectedSegmentIndex >= 0
                        text: "現在の和音を試聴"
                        onClicked: {
                            root.forceActiveFocus();
                            root.chordBridge.previewChord(manualChordField.text);
                        }
                    }

                    Button {
                        Layout.fillWidth: true
                        enabled: root.chordBridge.selectedSegmentIndex >= 0
                        highlighted: true
                        text: "手入力を確定"
                        onClicked: {
                            root.chordBridge.applyChordToSelectedSegment(manualChordField.text);
                            manualChordField.focus = false;
                            root.forceActiveFocus();
                        }
                    }
                }

                Button {
                    Layout.fillWidth: true
                    enabled: root.chordBridge.selectedSegmentIndex >= 0
                    text: "この区間まで確定済 (✓) にする"
                    onClicked: root.chordBridge.confirmUpToSelected()
                }

                CheckBox {
                    id: autoPredictCheck

                    checked: root.chordBridge.autoPredictAhead
                    text: "編集傾向を右側へ自動先読み (★)"
                    onToggled: root.chordBridge.autoPredictAhead = autoPredictCheck.checked
                }

                Rectangle {
                    Layout.fillWidth: true
                    Layout.minimumWidth: 0
                    Layout.preferredWidth: 0
                    border.color: "#8b5cf6"
                    border.width: 1
                    color: "#f3e8ff"
                    implicitHeight: prePredictCol.implicitHeight + 10
                    radius: 4
                    visible: root.chordBridge.selectedSegmentPredictedByEdit && root.chordBridge.selectedSegmentPrePredictChord.length > 0 && root.chordBridge.selectedSegmentPrePredictChord !== root.chordBridge.selectedSegmentChord

                    ColumnLayout {
                        id: prePredictCol

                        anchors.left: parent.left
                        anchors.margins: 5
                        anchors.right: parent.right
                        anchors.top: parent.top
                        spacing: 4

                        Label {
                            Layout.fillWidth: true
                            Layout.minimumWidth: 0
                            Layout.preferredWidth: 0
                            color: "#5b21b6"
                            font.bold: true
                            font.pixelSize: 11
                            text: "★ 先読み更新中（先読み前のコード: " + root.chordBridge.selectedSegmentPrePredictChord + "）"
                            wrapMode: Text.WordWrap
                        }

                        Flow {
                            Layout.fillWidth: true
                            Layout.minimumWidth: 0
                            Layout.preferredWidth: 0
                            spacing: 6

                            Button {
                                text: "元を試聴"
                                onClicked: root.chordBridge.previewChord(root.chordBridge.selectedSegmentPrePredictChord)
                            }

                            Button {
                                highlighted: true
                                text: "「" + root.chordBridge.selectedSegmentPrePredictChord + "」に戻して確定"
                                onClicked: root.chordBridge.revertSelectedToPrePredictChord()
                            }
                        }
                    }
                }

                Label {
                    Layout.fillWidth: true
                    color: "#e65100"
                    font.bold: true
                    font.pixelSize: 11
                    text: "⚠ 見直し推奨: " + root.chordBridge.selectedSegmentSuspectReason
                    visible: root.chordBridge.selectedSegmentSuspectReason.length > 0
                    wrapMode: Text.WordWrap
                }

                Label {
                    Layout.fillWidth: true
                    color: "#666666"
                    font.pixelSize: 11
                    text: "編集済み境界: " + (root.chordBridge.editedUntilIndex >= 0 ? ("区間 " + (root.chordBridge.editedUntilIndex + 1) + " まで保護中") : "未設定") + "\n色凡例: 緑✓=確定 / 紫★=先読み / 赤⚠・橙!=要見直し"
                    wrapMode: Text.WordWrap
                }

                Item {
                    Layout.fillHeight: true
                }
            }

            // 右パネル: Cubase 準拠 3 タブ構成 (Detected / Editor / Chord Assistant)
            ColumnLayout {
                Layout.fillHeight: true
                Layout.fillWidth: true
                spacing: 4

                RowLayout {
                    Layout.fillWidth: true
                    spacing: 6

                    TabBar {
                        id: assistantTabBar

                        Layout.fillWidth: true
                        currentIndex: root.chordBridge.assistantTabIndex
                        onCurrentIndexChanged: root.chordBridge.setAssistantTab(assistantTabBar.currentIndex)

                        TabButton {
                            text: "Detected (検出)"
                        }

                        TabButton {
                            text: "Editor (構成選択)"
                        }

                        TabButton {
                            text: "Chord Assistant (進行予測)"
                        }
                    }

                    Button {
                        ToolTip.delay: 300
                        ToolTip.text: "直前のコード変更・長さ変更・再検出を元に戻す"
                        ToolTip.visible: hovered
                        enabled: !root.chordBridge.busy && root.chordBridge.canUndoEdit
                        icon.color: palette.buttonText
                        icon.height: 15
                        icon.source: "../common/icons/undo.svg"
                        icon.width: 15
                        text: "戻す"
                        onClicked: root.chordBridge.undoLastChordEdit()
                    }

                    Button {
                        ToolTip.delay: 300
                        ToolTip.text: "元に戻したコード編集・再検出を進める（やり直す）"
                        ToolTip.visible: hovered
                        enabled: !root.chordBridge.busy && root.chordBridge.canRedoEdit
                        icon.color: palette.buttonText
                        icon.height: 15
                        icon.source: "../common/icons/redo.svg"
                        icon.width: 15
                        text: "進める"
                        onClicked: root.chordBridge.redoLastChordEdit()
                    }
                }

                // 既出確定区間からの類似コード＆長さ同時提案（Detected / 進行予測タブ時に表示・転調換算対応）
                Rectangle {
                    Layout.fillWidth: true
                    Layout.minimumWidth: 0
                    Layout.preferredWidth: 0
                    border.color: "#3e4a66"
                    border.width: 1
                    color: "#1f2533"
                    implicitHeight: Math.min(160, similarCol.implicitHeight + 12)
                    radius: 4
                    visible: (root.chordBridge.assistantTabIndex === 0 || root.chordBridge.assistantTabIndex === 2) && root.chordBridge.similarConfirmedProposals.length > 0

                    ColumnLayout {
                        id: similarCol

                        anchors.fill: parent
                        anchors.margins: 6
                        spacing: 4

                        Label {
                            Layout.fillWidth: true
                            color: "#9ec5ff"
                            font.bold: true
                            font.pixelSize: 11
                            text: "既出確定コードからの提案（コード＋長さ同時反映・転調換算対応）"
                        }

                        ListView {
                            Layout.fillWidth: true
                            Layout.preferredHeight: Math.min(115, root.chordBridge.similarConfirmedProposals.length * 32)
                            clip: true
                            model: root.chordBridge.similarConfirmedProposals
                            spacing: 2

                            delegate: Rectangle {
                                id: simRow

                                required property int index
                                required property var modelData

                                color: "#283044"
                                height: 28
                                radius: 3
                                width: ListView.view.width

                                RowLayout {
                                    anchors.fill: parent
                                    anchors.leftMargin: 6
                                    anchors.rightMargin: 6
                                    spacing: 6

                                    Rectangle {
                                        Layout.fillHeight: true
                                        Layout.margins: 2
                                        Layout.preferredWidth: 74
                                        color: simRow.modelData.barColor
                                        radius: 2

                                        Label {
                                            anchors.centerIn: parent
                                            color: "#1b1c22"
                                            font.bold: true
                                            font.pixelSize: 12
                                            text: simRow.modelData.chord
                                        }
                                    }

                                    Label {
                                        Layout.fillWidth: true
                                        color: "#cbd5f0"
                                        elide: Text.ElideRight
                                        font.pixelSize: 10
                                        text: simRow.modelData.reason || ""
                                    }

                                    Label {
                                        Layout.preferredWidth: 36
                                        color: "#e2e8f0"
                                        font.pixelSize: 11
                                        horizontalAlignment: Text.AlignRight
                                        text: Math.round(simRow.modelData.score * 100) + "%"
                                    }

                                    Button {
                                        Layout.preferredHeight: 22
                                        highlighted: true
                                        text: "コード+長さ適用"
                                        onClicked: root.chordBridge.applySimilarConfirmedProposal(simRow.modelData.chord, simRow.modelData.durationBeats, simRow.modelData.refIndex)
                                    }
                                }

                                MouseArea {
                                    anchors.bottom: parent.bottom
                                    anchors.left: parent.left
                                    anchors.right: parent.right
                                    anchors.rightMargin: 116
                                    anchors.top: parent.top
                                    cursorShape: Qt.PointingHandCursor
                                    onClicked: root.chordBridge.previewChord(simRow.modelData.chord)
                                    onDoubleClicked: root.chordBridge.applySimilarConfirmedProposal(simRow.modelData.chord, simRow.modelData.durationBeats, simRow.modelData.refIndex)
                                }
                            }
                        }
                    }
                }

                // タブ 0 (Detected) / タブ 2 (Chord Assistant) 用候補リスト
                ScrollView {
                    Layout.fillHeight: true
                    Layout.fillWidth: true
                    clip: true
                    visible: root.chordBridge.assistantTabIndex !== 1

                    ListView {
                        model: root.chordBridge.currentCandidates
                        spacing: 3

                        delegate: Rectangle {
                            id: candRow

                            required property int index
                            required property var modelData

                            color: "#25262e"
                            height: 30
                            radius: 3
                            width: ListView.view.width

                            RowLayout {
                                anchors.fill: parent
                                anchors.leftMargin: 6
                                anchors.rightMargin: 6
                                spacing: 8

                                Rectangle {
                                    Layout.fillHeight: true
                                    Layout.margins: 3
                                    Layout.preferredWidth: 82
                                    color: candRow.modelData.barColor
                                    radius: 2

                                    Label {
                                        anchors.centerIn: parent
                                        color: "#1b1c22"
                                        font.bold: true
                                        font.pixelSize: 12
                                        text: candRow.modelData.chord
                                    }
                                }

                                Label {
                                    Layout.preferredWidth: 165
                                    color: candRow.modelData.reason.indexOf("★") === 0 ? "#c4b5fd" : "#9aa8c7"
                                    elide: Text.ElideRight
                                    font.pixelSize: 10
                                    text: candRow.modelData.reason || ""
                                    visible: (root.chordBridge.assistantTabIndex === 2 || candRow.modelData.reason.indexOf("★") === 0) && text.length > 0
                                }

                                Item {
                                    Layout.fillHeight: true
                                    Layout.fillWidth: true

                                    Rectangle {
                                        anchors.left: parent.left
                                        anchors.verticalCenter: parent.verticalCenter
                                        color: candRow.modelData.barColor
                                        height: 10
                                        radius: 2
                                        width: Math.max(8, parent.width * Math.min(1.0, candRow.modelData.score))
                                    }
                                }

                                Label {
                                    Layout.preferredWidth: 38
                                    color: "#cccccc"
                                    font.pixelSize: 11
                                    horizontalAlignment: Text.AlignRight
                                    text: Math.round(candRow.modelData.score * 100) + "%"
                                }

                                Button {
                                    Layout.preferredHeight: 24
                                    text: "適用"
                                    onClicked: root.chordBridge.applyChordToSelectedSegment(candRow.modelData.chord)
                                }
                            }

                            MouseArea {
                                anchors.bottom: parent.bottom
                                anchors.left: parent.left
                                anchors.right: parent.right
                                anchors.rightMargin: 66
                                anchors.top: parent.top
                                cursorShape: Qt.PointingHandCursor
                                onClicked: root.chordBridge.previewChord(candRow.modelData.chord)
                                onDoubleClicked: root.chordBridge.applyChordToSelectedSegment(candRow.modelData.chord)
                            }
                        }
                    }
                }

                // タブ 1: Cubase 風 Chord Editor (Root / Type / Tensions / Bass + 鍵盤ビュー)
                ColumnLayout {
                    Layout.fillHeight: true
                    Layout.fillWidth: true
                    spacing: 6
                    visible: root.chordBridge.assistantTabIndex === 1

                    RowLayout {
                        Layout.fillWidth: true
                        spacing: 6

                        Label {
                            font.bold: true
                            font.pixelSize: 14
                            text: "組立コード: " + root.chordBridge.editorChordName
                        }

                        Item {
                            Layout.fillWidth: true
                        }

                        Button {
                            ToolTip.delay: 300
                            ToolTip.text: "1つ前に戻る"
                            ToolTip.visible: hovered
                            enabled: root.chordBridge.editorCanUndo
                            implicitWidth: 30
                            text: "←"
                            onClicked: root.chordBridge.editorUndo()
                        }

                        Button {
                            ToolTip.delay: 300
                            ToolTip.text: "やり直す"
                            ToolTip.visible: hovered
                            enabled: root.chordBridge.editorCanRedo
                            implicitWidth: 30
                            text: "→"
                            onClicked: root.chordBridge.editorRedo()
                        }

                        Button {
                            enabled: root.chordBridge.selectedSegmentIndex >= 0
                            highlighted: true
                            text: "選択区間へ適用"
                            onClicked: root.chordBridge.applyEditorChord()
                        }
                    }

                    RowLayout {
                        Layout.fillHeight: true
                        Layout.fillWidth: true
                        spacing: 6

                        // 1列目: Root Note
                        ColumnLayout {
                            Layout.fillHeight: true
                            Layout.fillWidth: true
                            spacing: 2

                            Label {
                                font.bold: true
                                font.pixelSize: 11
                                text: "Root Note"
                            }

                            ScrollView {
                                Layout.fillHeight: true
                                Layout.fillWidth: true
                                clip: true

                                ListView {
                                    model: root.chordBridge.editorRoots
                                    spacing: 1

                                    delegate: Button {
                                        required property int index
                                        required property string modelData

                                        height: 22
                                        highlighted: index === root.chordBridge.editorRootIndex
                                        text: modelData
                                        width: ListView.view.width
                                        onClicked: root.chordBridge.setEditorRoot(index)
                                    }
                                }
                            }
                        }

                        // 2列目: Chord Type
                        ColumnLayout {
                            Layout.fillHeight: true
                            Layout.fillWidth: true
                            spacing: 2

                            Label {
                                font.bold: true
                                font.pixelSize: 11
                                text: "Chord Type"
                            }

                            ScrollView {
                                Layout.fillHeight: true
                                Layout.fillWidth: true
                                clip: true

                                ListView {
                                    model: root.chordBridge.editorTypes
                                    spacing: 1

                                    delegate: Button {
                                        required property int index
                                        required property string modelData

                                        height: 24
                                        highlighted: index === root.chordBridge.editorTypeIndex
                                        text: modelData
                                        width: ListView.view.width
                                        onClicked: root.chordBridge.setEditorType(index)
                                    }
                                }
                            }
                        }

                        // 3列目: Tensions (複数選択トグル)
                        ColumnLayout {
                            Layout.fillHeight: true
                            Layout.fillWidth: true
                            spacing: 2

                            Label {
                                font.bold: true
                                font.pixelSize: 11
                                text: "Tensions"
                            }

                            ScrollView {
                                Layout.fillHeight: true
                                Layout.fillWidth: true
                                clip: true

                                ListView {
                                    model: root.chordBridge.editorTensions
                                    spacing: 1

                                    delegate: Button {
                                        required property int index
                                        required property string modelData

                                        height: 22
                                        highlighted: root.chordBridge.editorTensionsSelection.indexOf(modelData) >= 0
                                        text: modelData
                                        width: ListView.view.width
                                        onClicked: root.chordBridge.toggleEditorTension(modelData)
                                    }
                                }
                            }
                        }

                        // 4列目: Bass Note
                        ColumnLayout {
                            Layout.fillHeight: true
                            Layout.fillWidth: true
                            spacing: 2

                            Label {
                                font.bold: true
                                font.pixelSize: 11
                                text: "Bass Note"
                            }

                            ScrollView {
                                Layout.fillHeight: true
                                Layout.fillWidth: true
                                clip: true

                                ListView {
                                    model: root.chordBridge.editorRoots
                                    spacing: 1

                                    delegate: Button {
                                        required property int index
                                        required property string modelData

                                        height: 22
                                        highlighted: index === root.chordBridge.editorBassIndex
                                        text: modelData
                                        width: ListView.view.width
                                        onClicked: root.chordBridge.setEditorBass(index)
                                    }
                                }
                            }
                        }
                    }

                    // 下部鍵盤プレビュー (C3=48 〜 B4=71 の 2 オクターブ)
                    Rectangle {
                        Layout.fillWidth: true
                        Layout.preferredHeight: 46
                        border.color: "#333845"
                        color: "#15171d"
                        radius: 3

                        Canvas {
                            id: editorKeyboardCanvas

                            anchors.fill: parent
                            anchors.margins: 3
                            renderTarget: Canvas.Image
                            Component.onCompleted: requestPaint()
                            onHeightChanged: requestPaint()
                            onVisibleChanged: if (visible)
                                requestPaint()
                            onWidthChanged: requestPaint()
                            onPaint: {
                                const w = width;
                                const h = height;
                                if (w <= 0 || h <= 0) {
                                    return;
                                }
                                const ctx = getContext("2d");
                                ctx.clearRect(0, 0, w, h);

                                const active = root.chordBridge.editorPreviewNotes || [];
                                const whiteOrder = [0, 2, 4, 5, 7, 9, 11];
                                const blackOffsets = [1, 3, -1, 6, 8, 10, -1];
                                const totalWhites = 14;
                                const ww = w / totalWhites;

                                // 白鍵描画
                                let wi = 0;
                                for (let oct = 0; oct < 2; oct++) {
                                    for (let k = 0; k < whiteOrder.length; k++) {
                                        const midi = 48 + oct * 12 + whiteOrder[k];
                                        const isOn = active.indexOf(midi) >= 0;
                                        ctx.fillStyle = isOn ? "#4fc3f7" : "#dcdde1";
                                        ctx.fillRect(wi * ww + 0.5, 0, ww - 1, h - 1);
                                        ctx.strokeStyle = "#2b2e38";
                                        ctx.strokeRect(wi * ww + 0.5, 0, ww - 1, h - 1);
                                        wi++;
                                    }
                                }

                                // 黒鍵描画
                                wi = 0;
                                for (let oct = 0; oct < 2; oct++) {
                                    for (let k = 0; k < blackOffsets.length; k++) {
                                        if (blackOffsets[k] >= 0) {
                                            const midi = 48 + oct * 12 + blackOffsets[k];
                                            const isOn = active.indexOf(midi) >= 0;
                                            const bx = (wi + 1) * ww - ww * 0.32;
                                            const bw = ww * 0.64;
                                            ctx.fillStyle = isOn ? "#29b6f6" : "#1f2229";
                                            ctx.fillRect(bx, 0, bw, h * 0.62);
                                            ctx.strokeStyle = "#0e1015";
                                            ctx.strokeRect(bx, 0, bw, h * 0.62);
                                        }
                                        wi++;
                                    }
                                }
                            }

                            Connections {
                                function onEditorChanged() {
                                    editorKeyboardCanvas.requestPaint();
                                }
                                target: root.chordBridge
                            }
                        }

                        MouseArea {
                            anchors.fill: parent
                            cursorShape: Qt.PointingHandCursor
                            onClicked: root.chordBridge.previewChord(root.chordBridge.editorChordName)
                        }
                    }
                }
            }
        }
    }

    Dialog {
        id: reanalyzeConfirmDialog

        anchors.centerIn: Overlay.overlay
        modal: true
        standardButtons: Dialog.Yes | Dialog.Cancel
        title: "コード再検出の確認"
        width: Math.min(460, Math.max(320, root.width - 40))

        Label {
            text: "すでにコード区間（全 " + root.chordBridge.segmentCount + " 区間 / 確定済み " + root.chordBridge.confirmedSegmentCount + " 区間）が保持されています。\n「コード検出」を再実行して現在の編集内容を上書きしますか？\n\n※ 実行しても直前の状態は自動バックアップされ、上部の「元に戻す (⌘Z)」または「検出前バックアップ復元」からすぐ復旧できます。"
            width: 380
            wrapMode: Text.WordWrap
        }

        onAccepted: root.chordBridge.analyzeChords()
    }
}
