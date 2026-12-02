pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import "../common/components"

ColumnLayout {
    id: root

    required property var chordBridge

    spacing: 8

    Shortcut {
        enabled: root.visible && root.chordBridge.durationSec > 0 && !(root.Window.activeFocusItem instanceof TextEdit) && !(root.Window.activeFocusItem instanceof TextInput)
        sequence: "Space"
        onActivated: root.chordBridge.togglePlayback()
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

            Flow {
                Layout.fillWidth: true
                spacing: 8

                Button {
                    enabled: !root.chordBridge.busy
                    highlighted: true
                    text: root.chordBridge.busy ? "検出中..." : "コード検出を実行"
                    onClicked: root.chordBridge.analyzeChords()
                }

                Button {
                    enabled: !root.chordBridge.busy && root.chordBridge.durationSec > 0
                    text: "JSON 保存"
                    onClicked: root.chordBridge.saveChordJson()
                }

                Button {
                    enabled: !root.chordBridge.busy && root.chordBridge.durationSec > 0
                    highlighted: true
                    text: "マーカーに反映"
                    onClicked: root.chordBridge.applyToSoundCraftMarkers()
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
        Layout.preferredHeight: 290
        title: "キートラック・コードトラック & 波形（ルーラー上下ドラッグでズーム / コードクリックで和音試聴・候補表示）"

        ColumnLayout {
            anchors.fill: parent
            spacing: 4

            Flow {
                Layout.fillWidth: true
                spacing: 8

                Button {
                    enabled: root.chordBridge.durationSec > 0
                    text: root.chordBridge.playing ? "停止 (Space)" : "再生 (Space)"
                    onClicked: root.chordBridge.togglePlayback()
                }

                RowLayout {
                    spacing: 4

                    Label {
                        font.pixelSize: 12
                        text: "オーディオ:"
                    }

                    Slider {
                        id: musicVolSlider

                        Layout.preferredWidth: 72
                        enabled: root.chordBridge.durationSec > 0
                        from: 0.0
                        to: 1.0
                        value: root.chordBridge.musicVolume
                        onMoved: root.chordBridge.musicVolume = musicVolSlider.value
                    }

                    CheckBox {
                        id: musicMuteCheck

                        checked: root.chordBridge.musicMuted
                        enabled: root.chordBridge.durationSec > 0
                        text: "M"
                        ToolTip.text: "オーディオをミュート"
                        ToolTip.visible: hovered
                        onToggled: root.chordBridge.musicMuted = musicMuteCheck.checked
                    }
                }

                RowLayout {
                    spacing: 4

                    Label {
                        font.pixelSize: 12
                        text: "クリック:"
                    }

                    Slider {
                        id: clickVolSlider

                        Layout.preferredWidth: 72
                        enabled: root.chordBridge.durationSec > 0
                        from: 0.0
                        to: 1.0
                        value: root.chordBridge.clickVolume
                        onMoved: root.chordBridge.clickVolume = clickVolSlider.value
                    }

                    CheckBox {
                        id: clickMuteCheck

                        checked: root.chordBridge.clickMuted
                        enabled: root.chordBridge.durationSec > 0
                        text: "M"
                        ToolTip.text: "クリック音をミュート"
                        ToolTip.visible: hovered
                        onToggled: root.chordBridge.clickMuted = clickMuteCheck.checked
                    }
                }

                RowLayout {
                    spacing: 4

                    CheckBox {
                        id: playWithChordsCheck

                        checked: root.chordBridge.playWithChords
                        enabled: root.chordBridge.durationSec > 0
                        text: "コード音:"
                        onToggled: root.chordBridge.playWithChords = playWithChordsCheck.checked
                    }

                    Slider {
                        id: chordVolSlider

                        Layout.preferredWidth: 72
                        enabled: root.chordBridge.durationSec > 0 && root.chordBridge.playWithChords
                        from: 0.0
                        to: 1.0
                        value: root.chordBridge.chordOverlayVolume
                        visible: root.chordBridge.playWithChords
                        onMoved: root.chordBridge.chordOverlayVolume = chordVolSlider.value
                    }
                }

                Label {
                    font.bold: true
                    padding: 4
                    text: "推定キー: " + root.chordBridge.keyName + " (BPM: " + root.chordBridge.bpm.toFixed(1) + ")"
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

                    height: trackScroll.availableHeight > 0 ? trackScroll.availableHeight : 176
                    implicitWidth: width
                    width: Math.max(trackScroll.availableWidth, trackScroll.availableWidth * zoomSlider.value)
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
                                }

                                MouseArea {
                                    anchors.fill: parent
                                    cursorShape: Qt.PointingHandCursor
                                    onClicked: {
                                        root.forceActiveFocus();
                                        root.chordBridge.selectSegment(segBlock.index);
                                    }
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
                            onPaint: {
                                const ctx = getContext("2d");
                                const w = width;
                                const h = height;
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

                                if (dur > 0) {
                                    const px = (root.chordBridge.playheadSec / dur) * w;
                                    ctx.strokeStyle = "#ff4d4f";
                                    ctx.lineWidth = 1.5;
                                    ctx.beginPath();
                                    ctx.moveTo(px, 0);
                                    ctx.lineTo(px, h);
                                    ctx.stroke();
                                }
                            }

                            Connections {
                                function onBeatTimesChanged() {
                                    waveGuideCanvas.requestPaint();
                                }
                                function onDurationSecChanged() {
                                    waveGuideCanvas.requestPaint();
                                }
                                function onPlayheadSecChanged() {
                                    waveGuideCanvas.requestPaint();
                                }
                                function onWaveformPeaksChanged() {
                                    waveGuideCanvas.requestPaint();
                                }
                                target: root.chordBridge
                            }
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

            // 右パネル: Cubase Chord Assistant 風 候補バーリスト & タブ
            ColumnLayout {
                Layout.fillHeight: true
                Layout.fillWidth: true
                spacing: 4

                TabBar {
                    id: assistantTabBar

                    Layout.fillWidth: true
                    currentIndex: root.chordBridge.assistantTabIndex
                    onCurrentIndexChanged: root.chordBridge.setAssistantTab(assistantTabBar.currentIndex)

                    TabButton {
                        text: "Detected"
                    }

                    TabButton {
                        text: "Proximity"
                    }

                    TabButton {
                        text: "Circle of Fifths"
                    }

                    TabButton {
                        text: "List (Cadence)"
                    }
                }

                ScrollView {
                    Layout.fillHeight: true
                    Layout.fillWidth: true
                    clip: true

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
                                    Layout.preferredWidth: 74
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
                                    Layout.preferredWidth: 42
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
            }
        }
    }
}
