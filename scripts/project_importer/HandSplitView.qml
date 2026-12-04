pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import "../common/components"

ColumnLayout {
    id: root

    required property var splitBridge

    spacing: 10

    GroupBox {
        Layout.fillWidth: true
        title: "対象 MIDI トラック選択・分離設定（5本指・音域幅考慮）"

        ColumnLayout {
            anchors.fill: parent
            spacing: 8

            RowLayout {
                Layout.fillWidth: true
                spacing: 8

                Label {
                    text: "対象トラック:"
                }

                ComboBox {
                    id: trackCombo

                    Layout.fillWidth: true
                    currentIndex: root.splitBridge.selectedTrackIndex
                    enabled: !root.splitBridge.busy
                    model: root.splitBridge.trackLabels
                    onActivated: function (index) {
                        root.splitBridge.selectedTrackIndex = index;
                    }
                }

                Button {
                    enabled: !root.splitBridge.busy
                    text: "トラック一覧を更新"
                    onClicked: root.splitBridge.refreshTracks()
                }

                Button {
                    enabled: !root.splitBridge.busy
                    highlighted: true
                    text: root.splitBridge.busy ? "読込中..." : "ノート読込 & 分離プレビュー"
                    onClicked: root.splitBridge.loadAndAnalyze()
                }
            }

            RowLayout {
                Layout.fillWidth: true
                spacing: 12

                Label {
                    text: "基準境界 (" + root.splitBridge.splitPitchLabel + "):"
                }

                SpinBox {
                    id: splitSpin

                    enabled: !root.splitBridge.busy
                    from: 21
                    to: 108
                    value: root.splitBridge.splitPitch
                    onValueModified: root.splitBridge.splitPitch = splitSpin.value
                }

                Label {
                    text: "片手最大音域 (半音):"
                }

                SpinBox {
                    id: spanSpin

                    enabled: !root.splitBridge.busy
                    from: 7
                    to: 24
                    value: root.splitBridge.maxSpan
                    onValueModified: root.splitBridge.maxSpan = spanSpin.value
                }

                Label {
                    text: "指上限:"
                }

                SpinBox {
                    id: fingerSpin

                    enabled: !root.splitBridge.busy
                    from: 1
                    to: 5
                    value: root.splitBridge.maxFingers
                    onValueModified: root.splitBridge.maxFingers = fingerSpin.value
                }

                Item {
                    Layout.fillWidth: true
                }
            }

            RowLayout {
                Layout.fillWidth: true
                spacing: 8

                Label {
                    text: "右手トラック名:"
                }

                TextField {
                    id: rhNameField

                    Layout.fillWidth: true
                    enabled: !root.splitBridge.busy
                    selectByMouse: true
                    text: root.splitBridge.rhTrackName
                    onTextEdited: root.splitBridge.rhTrackName = rhNameField.text
                }

                Label {
                    text: "左手トラック名:"
                }

                TextField {
                    id: lhNameField

                    Layout.fillWidth: true
                    enabled: !root.splitBridge.busy
                    selectByMouse: true
                    text: root.splitBridge.lhTrackName
                    onTextEdited: root.splitBridge.lhTrackName = lhNameField.text
                }

                CheckBox {
                    checked: root.splitBridge.muteSource
                    enabled: !root.splitBridge.busy
                    text: "元トラックをミュート"
                    onToggled: root.splitBridge.muteSource = checked
                }
            }
        }
    }

    GroupBox {
        Layout.fillHeight: true
        Layout.fillWidth: true
        title: "分離プレビュー＆微調整（ノートをクリックで右手 ↔ 左手を切替）"

        ColumnLayout {
            anchors.fill: parent
            spacing: 6

            Flow {
                Layout.fillWidth: true
                spacing: 8

                RowLayout {
                    spacing: 6

                    Rectangle {
                        color: "#3b82f6"
                        height: 12
                        radius: 2
                        width: 12
                    }

                    Label {
                        text: "右手 (RH)"
                    }

                    Rectangle {
                        color: "#f97316"
                        height: 12
                        radius: 2
                        width: 12
                    }

                    Label {
                        text: "左手 (LH)"
                    }

                    Rectangle {
                        border.color: "#facc15"
                        border.width: 2
                        color: "transparent"
                        height: 12
                        radius: 2
                        width: 12
                    }

                    Label {
                        text: "手動変更"
                    }
                }

                RowLayout {
                    spacing: 6

                    Label {
                        text: "ズーム:"
                    }

                    Slider {
                        id: zoomSlider

                        Layout.preferredWidth: 100
                        from: 1.0
                        to: 80.0
                        value: root.splitBridge.zoom
                        onMoved: root.splitBridge.zoom = zoomSlider.value
                    }

                    Label {
                        Layout.preferredWidth: 42
                        font.pixelSize: 11
                        text: root.splitBridge.zoom.toFixed(1) + "x"
                    }
                }

                RowLayout {
                    spacing: 6

                    Label {
                        text: "小節:"
                    }

                    SpinBox {
                        id: barFromSpin

                        Layout.preferredWidth: 68
                        enabled: root.splitBridge.hasPlan
                        from: 1
                        to: 999
                        value: 1
                    }

                    Label {
                        text: "〜"
                    }

                    SpinBox {
                        id: barToSpin

                        Layout.preferredWidth: 68
                        enabled: root.splitBridge.hasPlan
                        from: 1
                        to: 999
                        value: 4
                    }

                    Button {
                        enabled: root.splitBridge.hasPlan
                        text: "RHへ"
                        onClicked: root.splitBridge.assignBarRange(barFromSpin.value, barToSpin.value, "RH")
                    }

                    Button {
                        enabled: root.splitBridge.hasPlan
                        text: "LHへ"
                        onClicked: root.splitBridge.assignBarRange(barFromSpin.value, barToSpin.value, "LH")
                    }

                    Button {
                        enabled: root.splitBridge.hasPlan
                        text: "リセット"
                        onClicked: root.splitBridge.resetOverrides()
                    }
                }
            }

            RowLayout {
                Layout.fillHeight: true
                Layout.fillWidth: true
                spacing: 0

                // 左側固定ヘッダー列（Flac テンポ解析タブと共通構成）
                ColumnLayout {
                    Layout.fillHeight: true
                    Layout.preferredWidth: 80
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
                        Layout.fillHeight: true
                        Layout.fillWidth: true
                        border.color: "#3d3d46"
                        color: "#1e1e22"

                        Label {
                            anchors.centerIn: parent
                            color: "#b0b0ba"
                            font.pixelSize: 11
                            horizontalAlignment: Text.AlignHCenter
                            text: "ピアノ\nロール"
                        }
                    }
                }

                TimelineScrollView {
                    id: pianoScroll

                    Layout.fillHeight: true
                    Layout.fillWidth: true
                    autoFollow: root.splitBridge.playing
                    durationSec: root.splitBridge.durationSec
                    playheadSec: root.splitBridge.playheadSec

                    Column {
                        id: splitTimelineCol

                        height: Math.max(200, pianoScroll.height - 16)
                        width: Math.max(pianoScroll.availableWidth, pianoScroll.availableWidth * root.splitBridge.zoom)
                        onWidthChanged: pianoScroll.syncContentWidth()

                        // 共通ルーラー（クリックでシーク、上下ドラッグでズーム）
                        TimelineRuler {
                            id: splitRuler

                            durationSec: root.splitBridge.durationSec
                            playheadSec: root.splitBridge.playheadSec
                            width: splitTimelineCol.width
                            zoomFactor: root.splitBridge.zoom
                            onSeekRequested: function (sec) {
                                root.splitBridge.playheadSec = sec;
                            }
                            onZoomChangedRequested: function (newZoom) {
                                root.splitBridge.zoom = newZoom;
                            }
                        }

                        Canvas {
                            id: pianoCanvas

                            property int totalBeats: Math.max(16, Math.ceil(root.splitBridge.totalTicks / 960.0))

                            height: Math.max(170, splitTimelineCol.height - splitRuler.height)
                            width: splitTimelineCol.width

                            Connections {
                                function onParamsChanged() {
                                    pianoCanvas.requestPaint();
                                }

                                function onPlaybackChanged() {
                                    pianoCanvas.requestPaint();
                                }

                                function onPreviewChanged() {
                                    pianoCanvas.requestPaint();
                                }

                                target: root.splitBridge
                            }

                            onHeightChanged: requestPaint()
                            onWidthChanged: requestPaint()

                            onPaint: {
                                var ctx = getContext("2d");
                                ctx.clearRect(0, 0, width, height);
                                ctx.fillStyle = "#18181b";
                                ctx.fillRect(0, 0, width, height);

                                var minP = root.splitBridge.minPitch;
                                var maxP = root.splitBridge.maxPitch;
                                var pitchSpan = Math.max(12, maxP - minP + 1);
                                var headerH = 20;
                                var bodyH = Math.max(40, height - headerH);
                                var rowH = bodyH / pitchSpan;
                                var totalT = Math.max(960, root.splitBridge.totalTicks);
                                var pxPerTick = width / totalT;
                                var pxPerBeat = 960.0 * pxPerTick;

                                // 音高グリッド（C音・白黒鍵ガイド）
                                for (var p = minP; p <= maxP; p++) {
                                    var y = headerH + (maxP - p) * rowH;
                                    var semi = p % 12;
                                    var isBlack = semi === 1 || semi === 3 || semi === 6 || semi === 8 || semi === 10;
                                    ctx.fillStyle = isBlack ? "#1f2024" : "#24252a";
                                    ctx.fillRect(0, y, width, Math.max(1, rowH - 0.5));
                                    if (semi === 0) {
                                        ctx.strokeStyle = "#3f3f46";
                                        ctx.lineWidth = 1;
                                        ctx.beginPath();
                                        ctx.moveTo(0, y + rowH);
                                        ctx.lineTo(width, y + rowH);
                                        ctx.stroke();
                                        ctx.fillStyle = "#71717a";
                                        ctx.font = "10px sans-serif";
                                        ctx.fillText("C" + (Math.floor(p / 12) - 1), 4, y + rowH - 2);
                                    }
                                }

                                // 小節線・拍線
                                var bpb = Math.max(1, root.splitBridge.beatsPerBar);
                                ctx.fillStyle = "#27272a";
                                ctx.fillRect(0, 0, width, headerH);
                                for (var b = 0; b <= totalBeats; b++) {
                                    var bx = b * pxPerBeat;
                                    var isBar = (b % bpb) === 0;
                                    ctx.strokeStyle = isBar ? "#52525b" : "#2e2e34";
                                    ctx.lineWidth = isBar ? 1.2 : 0.6;
                                    ctx.beginPath();
                                    ctx.moveTo(bx, headerH);
                                    ctx.lineTo(bx, height);
                                    ctx.stroke();
                                    if (isBar) {
                                        ctx.fillStyle = "#d4d4d8";
                                        ctx.font = "11px sans-serif";
                                        ctx.fillText(String(Math.floor(b / bpb) + 1), bx + 3, 14);
                                    }
                                }

                                // 基準スプリットライン
                                var sp = root.splitBridge.splitPitch;
                                if (sp >= minP && sp <= maxP) {
                                    var sy = headerH + (maxP - sp + 0.5) * rowH;
                                    ctx.save();
                                    ctx.strokeStyle = "#eab308";
                                    ctx.lineWidth = 1.5;
                                    ctx.setLineDash([6, 4]);
                                    ctx.beginPath();
                                    ctx.moveTo(0, sy);
                                    ctx.lineTo(width, sy);
                                    ctx.stroke();
                                    ctx.restore();
                                }

                                // 警告位置（赤マーカー）
                                var warns = root.splitBridge.previewWarnings;
                                for (var wi = 0; wi < warns.length; wi++) {
                                    var wx = warns[wi].absTicks * pxPerTick;
                                    ctx.fillStyle = "rgba(239, 68, 68, 0.25)";
                                    ctx.fillRect(wx - 4, headerH, 8, bodyH);
                                    ctx.fillStyle = "#ef4444";
                                    ctx.fillRect(wx - 3, 2, 6, 4);
                                }

                                // ノート矩形描画
                                var notes = root.splitBridge.previewNotes;
                                for (var ni = 0; ni < notes.length; ni++) {
                                    var n = notes[ni];
                                    var nx = n.absTicks * pxPerTick;
                                    var nw = Math.max(4, n.lengthTicks * pxPerTick);
                                    var ny = headerH + (maxP - n.pitch) * rowH + 0.5;
                                    var nh = Math.max(3, rowH - 1);
                                    ctx.fillStyle = n.hand === "RH" ? "#3b82f6" : "#f97316";
                                    ctx.fillRect(nx, ny, nw, nh);
                                    if (n.overridden) {
                                        ctx.strokeStyle = "#facc15";
                                        ctx.lineWidth = 1.5;
                                        ctx.strokeRect(nx, ny, nw, nh);
                                    }
                                }

                                // プレイヘッド縦線
                                if (root.splitBridge.durationSec > 0) {
                                    var phx = (root.splitBridge.playheadSec / root.splitBridge.durationSec) * width;
                                    ctx.strokeStyle = "#ff4d4f";
                                    ctx.lineWidth = 1.5;
                                    ctx.beginPath();
                                    ctx.moveTo(phx, 0);
                                    ctx.lineTo(phx, height);
                                    ctx.stroke();
                                }
                            }

                            MouseArea {
                                anchors.fill: parent
                                cursorShape: Qt.PointingHandCursor
                                enabled: root.splitBridge.hasPlan && !root.splitBridge.busy

                                onClicked: function (mouse) {
                                    var headerH = 20;
                                    if (mouse.y < headerH) {
                                        return;
                                    }
                                    var minP = root.splitBridge.minPitch;
                                    var maxP = root.splitBridge.maxPitch;
                                    var pitchSpan = Math.max(12, maxP - minP + 1);
                                    var bodyH = Math.max(40, pianoCanvas.height - headerH);
                                    var rowH = bodyH / pitchSpan;
                                    var totalT = Math.max(960, root.splitBridge.totalTicks);
                                    var pxPerTick = pianoCanvas.width / totalT;
                                    var clickedTicks = mouse.x / pxPerTick;
                                    var clickedPitch = Math.round(maxP - ((mouse.y - headerH) / rowH) + 0.5);
                                    root.splitBridge.toggleNoteAt(clickedTicks, clickedPitch);
                                }
                            }
                        }
                    }
                }
            }

            PlaybackTransportBar {
                Layout.fillWidth: true
                clickMuted: root.splitBridge.clickMuted
                clickVolume: root.splitBridge.clickVolume
                durationSec: root.splitBridge.durationSec
                musicMuted: root.splitBridge.musicMuted
                musicVolume: root.splitBridge.musicVolume
                playheadSec: root.splitBridge.playheadSec
                playing: root.splitBridge.playing
                onClickMuteToggled: checked => root.splitBridge.clickMuted = checked
                onClickVolumeMoved: value => root.splitBridge.clickVolume = value
                onMusicMuteToggled: checked => root.splitBridge.musicMuted = checked
                onMusicVolumeMoved: value => root.splitBridge.musicVolume = value
                onSeekToStartRequested: root.splitBridge.seekToStart()
                onStepBarRequested: delta => root.splitBridge.stepBar(delta)
                onStopPlaybackRequested: root.splitBridge.stopPlayback()
                onTogglePlaybackRequested: root.splitBridge.togglePlayback()

                RowLayout {
                    spacing: 6

                    Label {
                        text: "試聴対象:"
                    }

                    ComboBox {
                        Layout.preferredWidth: 155
                        currentIndex: ["both", "RH", "LH"].indexOf(root.splitBridge.previewFilterMode)
                        enabled: !root.splitBridge.busy
                        model: ["両手 (RH + LH)", "右手のみ (RH)", "左手のみ (LH)"]
                        onActivated: function (idx) {
                            const modes = ["both", "RH", "LH"];
                            if (idx >= 0 && idx < modes.length) {
                                root.splitBridge.previewFilterMode = modes[idx];
                            }
                        }
                    }
                }
            }
        }
    }

    GroupBox {
        Layout.fillWidth: true
        Layout.preferredHeight: 115
        title: "分離サマリー・制約超過警告"

        Item {
            anchors.fill: parent
            implicitHeight: 0
            implicitWidth: 0

            ScrollView {
                anchors.fill: parent
                clip: true

                TextArea {
                    font.family: Qt.platform.os === "osx" ? "Menlo" : "monospace"
                    font.pixelSize: 12
                    readOnly: true
                    selectByMouse: true
                    text: root.splitBridge.summaryText
                    wrapMode: TextEdit.Wrap
                }
            }
        }
    }

    RowLayout {
        Layout.fillWidth: true
        spacing: 12

        Item {
            Layout.fillWidth: true
        }

        Button {
            enabled: !root.splitBridge.busy && root.splitBridge.hasPlan
            highlighted: true
            text: root.splitBridge.busy ? "反映中..." : "SoundCraft へ 2 トラックとして反映"
            onClicked: root.splitBridge.applySplitToSoundCraft()
        }
    }
}
