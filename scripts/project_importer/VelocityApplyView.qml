pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Controls
import QtQuick.Dialogs
import QtQuick.Layouts
import "../common/components"

ColumnLayout {
    id: root

    required property var velocityBridge

    spacing: 8

    FileDialog {
        id: chordJsonDialog

        currentFolder: root.velocityBridge.workDirUrl
        nameFilters: ["コード進行 JSON (*.json)", "すべてのファイル (*)"]
        title: "コード進行 JSON を選択"
        onAccepted: root.velocityBridge.setChordJsonUrl(chordJsonDialog.selectedFile)
    }

    GroupBox {
        Layout.fillWidth: true
        title: "対象トラック＆抑揚パラメータ設定（datasets/velocity_dynamics/ 適用）"

        ColumnLayout {
            anchors.fill: parent
            spacing: 8

            Flow {
                Layout.fillWidth: true
                Layout.minimumWidth: 0
                Layout.preferredWidth: 0
                spacing: 8

                RowLayout {
                    spacing: 6

                    Label {
                        text: "基準音声:"
                    }

                    ComboBox {
                        Layout.preferredWidth: 210
                        currentIndex: root.velocityBridge.selectedAudioIndex
                        enabled: !root.velocityBridge.busy
                        model: root.velocityBridge.audioTrackLabels
                        onActivated: idx => root.velocityBridge.selectedAudioIndex = idx
                    }
                }

                RowLayout {
                    spacing: 6

                    Label {
                        text: "コードJSON (任意):"
                    }

                    TextField {
                        Layout.preferredWidth: 200
                        enabled: !root.velocityBridge.busy
                        placeholderText: "(未指定時は SoundCraft Markers 2)"
                        selectByMouse: true
                        text: root.velocityBridge.chordJsonPath
                        onEditingFinished: root.velocityBridge.chordJsonPath = text
                    }

                    Button {
                        enabled: !root.velocityBridge.busy
                        text: "参照..."
                        onClicked: chordJsonDialog.open()
                    }
                }

                Button {
                    enabled: !root.velocityBridge.busy
                    text: "セッション再読込"
                    onClicked: root.velocityBridge.refreshTracks()
                }
            }

            RowLayout {
                Layout.fillWidth: true
                spacing: 8

                Label {
                    Layout.alignment: Qt.AlignTop
                    padding: 4
                    text: "対象 MIDI:"
                }

                Flow {
                    Layout.fillWidth: true
                    Layout.minimumWidth: 0
                    Layout.preferredWidth: 0
                    spacing: 8

                    Repeater {
                        model: root.velocityBridge.midiTrackItems

                        delegate: CheckBox {
                            id: midiChk

                            required property int index
                            required property var modelData

                            checked: Boolean(midiChk.modelData.checked)
                            enabled: !root.velocityBridge.busy
                            text: midiChk.modelData.name + " (id:" + midiChk.modelData.id + ")"
                            onToggled: root.velocityBridge.setMidiTrackChecked(midiChk.index, midiChk.checked)
                        }
                    }

                    Label {
                        opacity: 0.7
                        padding: 4
                        text: "(MIDI トラック未取得)"
                        visible: (root.velocityBridge.midiTrackItems || []).length === 0
                    }
                }
            }

            Flow {
                Layout.fillWidth: true
                Layout.minimumWidth: 0
                Layout.preferredWidth: 0
                spacing: 10

                RowLayout {
                    spacing: 6

                    Label {
                        text: "適用強度 (%):"
                    }

                    SpinBox {
                        id: strengthSpin

                        enabled: !root.velocityBridge.busy
                        from: 0
                        stepSize: 10
                        to: 200
                        value: Math.round(root.velocityBridge.strengthPct)
                        onValueModified: root.velocityBridge.strengthPct = strengthSpin.value
                    }
                }

                RowLayout {
                    spacing: 6

                    Label {
                        text: "下限 Vel:"
                    }

                    SpinBox {
                        id: minVelSpin

                        enabled: !root.velocityBridge.busy
                        from: 1
                        to: 127
                        value: root.velocityBridge.minVelocity
                        onValueModified: root.velocityBridge.minVelocity = minVelSpin.value
                    }
                }

                RowLayout {
                    spacing: 6

                    Label {
                        text: "上限 Vel:"
                    }

                    SpinBox {
                        id: maxVelSpin

                        enabled: !root.velocityBridge.busy
                        from: 1
                        to: 127
                        value: root.velocityBridge.maxVelocity
                        onValueModified: root.velocityBridge.maxVelocity = maxVelSpin.value
                    }
                }

                Button {
                    enabled: !root.velocityBridge.busy
                    highlighted: true
                    text: root.velocityBridge.busy ? "解析中..." : "抑揚を解析 & プレビュー"
                    onClicked: root.velocityBridge.analyzeAndPreview()
                }
            }
        }
    }

    GroupBox {
        Layout.fillHeight: true
        Layout.fillWidth: true
        title: "ピアノロール＆ベロシティレーン（横軸: 時間 / 上段: ノート音高 / 下段: ベロシティ 0-127 [灰=元 / 橙=強 / 青=弱]）"

        ColumnLayout {
            anchors.fill: parent
            spacing: 6

            Flow {
                Layout.fillWidth: true
                Layout.minimumWidth: 0
                Layout.preferredWidth: 0
                spacing: 8

                RowLayout {
                    spacing: 8

                    Label {
                        text: "ズーム:"
                    }

                    Slider {
                        Layout.preferredWidth: 160
                        from: 1.0
                        to: 40.0
                        value: root.velocityBridge.zoom
                        onMoved: root.velocityBridge.zoom = value
                    }

                    Label {
                        text: root.velocityBridge.zoom.toFixed(1) + "x"
                    }
                }

                Label {
                    font.pixelSize: 11
                    height: 28
                    opacity: 0.78
                    text: "凡例:  灰=元ベロシティ  /  橙=強くなった音  /  青=弱くなった音  /  緑=変化なし"
                    verticalAlignment: Text.AlignVCenter
                }
            }

            TimelineScrollView {
                id: velScroll

                Layout.fillHeight: true
                Layout.fillWidth: true
                autoFollow: root.velocityBridge.playing
                durationSec: root.velocityBridge.durationSec
                playheadSec: root.velocityBridge.playheadSec

                Item {
                    id: timelineContainer

                    height: Math.max(250, velScroll.height - 16)
                    width: Math.min(32000, Math.max(100, velScroll.width, velScroll.width * (root.velocityBridge ? root.velocityBridge.zoom : 1.0)))
                    onWidthChanged: velScroll.syncContentWidth()

                    Column {
                        id: timelineCol

                        anchors.fill: parent

                        TimelineRuler {
                            id: velRuler

                            durationSec: root.velocityBridge.durationSec
                            playheadSec: root.velocityBridge.playheadSec
                            width: timelineCol.width
                            zoomFactor: root.velocityBridge.zoom
                            onSeekRequested: function (sec) {
                                root.velocityBridge.playheadSec = sec;
                            }
                            onZoomChangedRequested: function (newZoom) {
                                root.velocityBridge.zoom = newZoom;
                            }
                        }

                        // 上段: ピアノロール (音高 x 時間)
                        Canvas {
                            id: noteCanvas

                            property int totalBeats: Math.max(16, Math.ceil(root.velocityBridge.totalTicks / 960.0))

                            height: Math.max(120, Math.round((timelineCol.height - velRuler.height) * 0.56))
                            renderTarget: Canvas.Image
                            width: timelineCol.width

                            Connections {
                                function onParamsChanged() {
                                    noteCanvas.requestPaint();
                                }

                                function onPreviewChanged() {
                                    noteCanvas.requestPaint();
                                }

                                target: root.velocityBridge
                            }

                            onHeightChanged: requestPaint()
                            onWidthChanged: requestPaint()

                            onPaint: {
                                if (width <= 0 || height <= 0) {
                                    return;
                                }
                                var ctx = getContext("2d");
                                ctx.clearRect(0, 0, width, height);
                                ctx.fillStyle = "#18181b";
                                ctx.fillRect(0, 0, width, height);

                                var minP = root.velocityBridge.minPitch;
                                var maxP = root.velocityBridge.maxPitch;
                                var pitchSpan = Math.max(12, maxP - minP + 1);
                                var rowH = height / pitchSpan;
                                var totalT = Math.max(960, root.velocityBridge.totalTicks);
                                var pxPerTick = width / totalT;
                                var pxPerBeat = 960.0 * pxPerTick;

                                for (var p = minP; p <= maxP; p++) {
                                    var y = (maxP - p) * rowH;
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

                                var bpb = Math.max(1, root.velocityBridge.beatsPerBar);
                                for (var b = 0; b <= totalBeats; b++) {
                                    var bx = b * pxPerBeat;
                                    var isBar = (b % bpb) === 0;
                                    ctx.strokeStyle = isBar ? "#52525b" : "#2e2e34";
                                    ctx.lineWidth = isBar ? 1.2 : 0.6;
                                    ctx.beginPath();
                                    ctx.moveTo(bx, 0);
                                    ctx.lineTo(bx, height);
                                    ctx.stroke();
                                }

                                var notes = root.velocityBridge.previewNotes || [];
                                for (var i = 0; i < notes.length; i++) {
                                    var n = notes[i];
                                    var nx = n.absTicks * pxPerTick;
                                    var nw = Math.max(3, n.lengthTicks * pxPerTick);
                                    var ny = (maxP - n.pitch) * rowH;
                                    var nh = Math.max(3, rowH - 1);
                                    if (n.deltaVel > 2) {
                                        ctx.fillStyle = "#f97316";
                                    } else if (n.deltaVel < -2) {
                                        ctx.fillStyle = "#38bdf8";
                                    } else {
                                        ctx.fillStyle = "#22c55e";
                                    }
                                    ctx.fillRect(nx, ny, nw, nh);
                                }
                            }

                            MouseArea {
                                anchors.fill: parent
                                onClicked: function (mouse) {
                                    if (root.velocityBridge.durationSec > 0 && noteCanvas.width > 0) {
                                        root.velocityBridge.playheadSec = (mouse.x / noteCanvas.width) * root.velocityBridge.durationSec;
                                    }
                                }
                            }
                        }

                        // 区切り線
                        Rectangle {
                            color: "#3f3f46"
                            height: 2
                            width: timelineCol.width
                        }

                        // 下段: ベロシティレーン (縦軸 0-127 x 時間)
                        Canvas {
                            id: velCanvas

                            property int totalBeats: Math.max(16, Math.ceil(root.velocityBridge.totalTicks / 960.0))

                            height: Math.max(90, timelineCol.height - velRuler.height - noteCanvas.height - 2)
                            renderTarget: Canvas.Image
                            width: timelineCol.width

                            Connections {
                                function onParamsChanged() {
                                    velCanvas.requestPaint();
                                }

                                function onPreviewChanged() {
                                    velCanvas.requestPaint();
                                }

                                target: root.velocityBridge
                            }

                            onHeightChanged: requestPaint()
                            onWidthChanged: requestPaint()

                            onPaint: {
                                if (width <= 0 || height <= 0) {
                                    return;
                                }
                                var ctx = getContext("2d");
                                ctx.clearRect(0, 0, width, height);
                                ctx.fillStyle = "#12151c";
                                ctx.fillRect(0, 0, width, height);

                                var topPad = 6;
                                var botPad = 4;
                                var usableH = Math.max(20, height - topPad - botPad);

                                // 縦軸ベロシティガイド線 (32 / 64 / 96 / 127)
                                var guides = [32, 64, 96, 127];
                                for (var g = 0; g < guides.length; g++) {
                                    var gv = guides[g];
                                    var gy = topPad + (1.0 - gv / 127.0) * usableH;
                                    ctx.strokeStyle = "#262b36";
                                    ctx.lineWidth = 1;
                                    ctx.beginPath();
                                    ctx.moveTo(0, gy);
                                    ctx.lineTo(width, gy);
                                    ctx.stroke();
                                    ctx.fillStyle = "#64748b";
                                    ctx.font = "9px sans-serif";
                                    ctx.fillText(String(gv), 4, gy + 3);
                                }

                                var totalT = Math.max(960, root.velocityBridge.totalTicks);
                                var pxPerTick = width / totalT;
                                var pxPerBeat = 960.0 * pxPerTick;
                                var bpb = Math.max(1, root.velocityBridge.beatsPerBar);

                                for (var b = 0; b <= totalBeats; b++) {
                                    var bx = b * pxPerBeat;
                                    var isBar = (b % bpb) === 0;
                                    ctx.strokeStyle = isBar ? "#3f4654" : "#1f242e";
                                    ctx.lineWidth = isBar ? 1.1 : 0.5;
                                    ctx.beginPath();
                                    ctx.moveTo(bx, 0);
                                    ctx.lineTo(bx, height);
                                    ctx.stroke();
                                }

                                // 各ノートのベロシティ棒 (左細=元MIDI 灰 / 右太=抑揚後 カラー)
                                var notes = root.velocityBridge.previewNotes || [];
                                var baseY = topPad + usableH;
                                for (var i = 0; i < notes.length; i++) {
                                    var n = notes[i];
                                    var vx = n.absTicks * pxPerTick;
                                    var bhBefore = (n.beforeVel / 127.0) * usableH;
                                    var bhAfter = (n.afterVel / 127.0) * usableH;

                                    // 元ベロシティ棒 (グレー)
                                    ctx.fillStyle = "rgba(148, 163, 184, 0.55)";
                                    ctx.fillRect(vx, baseY - bhBefore, 2.5, bhBefore);

                                    // 適用後ベロシティ棒 (強=橙 / 弱=青 / 維持=緑)
                                    if (n.deltaVel > 2) {
                                        ctx.fillStyle = "#f97316";
                                    } else if (n.deltaVel < -2) {
                                        ctx.fillStyle = "#38bdf8";
                                    } else {
                                        ctx.fillStyle = "#22c55e";
                                    }
                                    ctx.fillRect(vx + 2.5, baseY - bhAfter, 3.5, bhAfter);
                                    ctx.beginPath();
                                    ctx.arc(vx + 4.2, baseY - bhAfter, 2.2, 0, Math.PI * 2);
                                    ctx.fill();
                                }
                            }

                            MouseArea {
                                anchors.fill: parent
                                onClicked: function (mouse) {
                                    if (root.velocityBridge.durationSec > 0 && velCanvas.width > 0) {
                                        root.velocityBridge.playheadSec = (mouse.x / velCanvas.width) * root.velocityBridge.durationSec;
                                    }
                                }
                            }
                        }
                    }

                    PlayheadOverlay {
                        durationSec: root.velocityBridge.durationSec
                        playheadSec: root.velocityBridge.playheadSec
                    }
                }
            }

            PlaybackTransportBar {
                Layout.fillWidth: true
                Layout.minimumWidth: 0
                Layout.preferredWidth: 0
                clickMuted: root.velocityBridge.clickMuted
                clickVolume: root.velocityBridge.clickVolume
                durationSec: root.velocityBridge.durationSec
                musicMuted: root.velocityBridge.musicMuted
                musicVolume: root.velocityBridge.musicVolume
                playheadSec: root.velocityBridge.playheadSec
                playing: root.velocityBridge.playing
                onClickMuteToggled: checked => root.velocityBridge.clickMuted = checked
                onClickVolumeMoved: value => root.velocityBridge.clickVolume = value
                onMusicMuteToggled: checked => root.velocityBridge.musicMuted = checked
                onMusicVolumeMoved: value => root.velocityBridge.musicVolume = value
                onSeekToStartRequested: root.velocityBridge.seekToStart()
                onStepBarRequested: delta => root.velocityBridge.stepBar(delta)
                onStopPlaybackRequested: root.velocityBridge.stopPlayback()
                onTogglePlaybackRequested: root.velocityBridge.togglePlayback()

                RowLayout {
                    spacing: 6

                    Label {
                        text: "聴き比べ:"
                    }

                    ComboBox {
                        Layout.preferredWidth: 145
                        currentIndex: ["after", "before"].indexOf(root.velocityBridge.previewMode)
                        enabled: !root.velocityBridge.busy
                        model: ["抑揚適用後", "適用前 (元MIDI)"]
                        onActivated: function (idx) {
                            root.velocityBridge.previewMode = idx === 1 ? "before" : "after";
                        }
                    }
                }
            }

            Label {
                Layout.fillWidth: true
                Layout.minimumWidth: 0
                Layout.preferredWidth: 0
                font.pixelSize: 12
                text: root.velocityBridge.summaryText
                wrapMode: Text.WordWrap
            }
        }
    }

    GroupBox {
        Layout.fillWidth: true
        title: "SoundCraft への抑揚適用済みトラック出力"

        Flow {
            anchors.fill: parent
            spacing: 10

            RowLayout {
                spacing: 6

                Label {
                    text: "出力接尾辞:"
                }

                TextField {
                    Layout.preferredWidth: 150
                    enabled: !root.velocityBridge.busy
                    selectByMouse: true
                    text: root.velocityBridge.outputSuffix
                    onEditingFinished: root.velocityBridge.outputSuffix = text
                }
            }

            CheckBox {
                checked: root.velocityBridge.muteSource
                enabled: !root.velocityBridge.busy
                text: "元トラックをミュート"
                onToggled: root.velocityBridge.muteSource = checked
            }

            Button {
                enabled: !root.velocityBridge.busy && root.velocityBridge.hasPlan
                highlighted: true
                text: root.velocityBridge.busy ? "出力中..." : "SoundCraft に新規トラック出力"
                onClicked: root.velocityBridge.applyToSoundCraft()
            }
        }
    }
}
