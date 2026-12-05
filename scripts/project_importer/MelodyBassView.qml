pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Controls
import QtQuick.Dialogs
import QtQuick.Layouts
import "../common/components"

ColumnLayout {
    id: root

    required property var melodyBassBridge

    spacing: 8

    FileDialog {
        id: chordJsonDialog

        currentFolder: root.melodyBassBridge.workDirUrl
        nameFilters: ["コード進行 JSON (*.json)", "すべてのファイル (*)"]
        title: "ベース整合参照用の確定コード JSON を選択"
        onAccepted: root.melodyBassBridge.setChordJsonUrl(chordJsonDialog.selectedFile)
    }

    GroupBox {
        Layout.fillWidth: true
        title: "対象 MIDI トラック選択・骨格抽出設定"

        ColumnLayout {
            anchors.fill: parent
            spacing: 8

            RowLayout {
                Layout.fillWidth: true
                spacing: 8

                Label {
                    Layout.alignment: Qt.AlignTop
                    padding: 4
                    text: "抽出元 MIDI:"
                }

                Flow {
                    Layout.fillWidth: true
                    Layout.minimumWidth: 0
                    Layout.preferredWidth: 0
                    spacing: 8

                    Repeater {
                        model: root.melodyBassBridge.trackItems

                        delegate: CheckBox {
                            id: trCheck

                            required property int index
                            required property var modelData

                            checked: Boolean(trCheck.modelData.checked)
                            enabled: !root.melodyBassBridge.busy
                            text: trCheck.modelData.name + " (id:" + trCheck.modelData.id + ")"
                            onToggled: root.melodyBassBridge.setTrackChecked(trCheck.index, trCheck.checked)
                        }
                    }

                    Label {
                        opacity: 0.7
                        padding: 4
                        text: "(MIDI トラック未取得)"
                        visible: (root.melodyBassBridge.trackItems || []).length === 0
                    }
                }

                Button {
                    enabled: !root.melodyBassBridge.busy
                    text: "トラック一覧を更新"
                    onClicked: root.melodyBassBridge.refreshTracks()
                }

                Button {
                    enabled: !root.melodyBassBridge.busy
                    highlighted: true
                    text: root.melodyBassBridge.busy ? "抽出中..." : "ノート読込 & 骨格抽出"
                    onClicked: root.melodyBassBridge.loadAndExtract()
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
                        text: "主旋律下限 (" + root.melodyBassBridge.melodyMinPitchLabel + "):"
                    }

                    SpinBox {
                        id: melMinSpin

                        enabled: !root.melodyBassBridge.busy
                        from: 21
                        to: 108
                        value: root.melodyBassBridge.melodyMinPitch
                        onValueModified: root.melodyBassBridge.melodyMinPitch = melMinSpin.value
                    }
                }

                RowLayout {
                    spacing: 6

                    Label {
                        text: "ベース上限 (" + root.melodyBassBridge.bassMaxPitchLabel + "):"
                    }

                    SpinBox {
                        id: bassMaxSpin

                        enabled: !root.melodyBassBridge.busy
                        from: 21
                        to: 108
                        value: root.melodyBassBridge.bassMaxPitch
                        onValueModified: root.melodyBassBridge.bassMaxPitch = bassMaxSpin.value
                    }
                }

                RowLayout {
                    spacing: 6

                    Label {
                        text: "コードJSON (任意):"
                    }

                    TextField {
                        Layout.preferredWidth: 200
                        enabled: !root.melodyBassBridge.busy
                        placeholderText: "(未指定時は SoundCraft Markers 2)"
                        selectByMouse: true
                        text: root.melodyBassBridge.chordJsonPath
                        onEditingFinished: root.melodyBassBridge.chordJsonPath = text
                    }

                    Button {
                        enabled: !root.melodyBassBridge.busy
                        text: "参照..."
                        onClicked: chordJsonDialog.open()
                    }
                }
            }
        }
    }

    GroupBox {
        Layout.fillHeight: true
        Layout.fillWidth: true
        title: "骨格プレビュー＆手動検証（青: 主旋律 / 緑: ベース / 灰: 除外 / 黄枠: 手動修正 / 赤ヘッダ: 欠落小節）"

        ColumnLayout {
            anchors.fill: parent
            spacing: 6

            Flow {
                Layout.fillWidth: true
                Layout.minimumWidth: 0
                Layout.preferredWidth: 0
                spacing: 8

                Label {
                    text: "クリック設定:"
                }

                ComboBox {
                    id: clickModeCombo

                    Layout.preferredWidth: 185
                    currentIndex: ["cycle", "melody", "bass", "exclude"].indexOf(root.melodyBassBridge.clickRoleMode)
                    enabled: !root.melodyBassBridge.busy
                    model: ["順番に切替 (循環)", "主旋律に設定", "ベースに設定", "除外に設定"]
                    onActivated: function (idx) {
                        const modes = ["cycle", "melody", "bass", "exclude"];
                        if (idx >= 0 && idx < modes.length) {
                            root.melodyBassBridge.clickRoleMode = modes[idx];
                        }
                    }
                }

                Label {
                    text: "開始小節:"
                }

                SpinBox {
                    id: rangeStartSpin

                    from: 1
                    to: Math.max(1, root.melodyBassBridge.barCount)
                    value: 1
                }

                Label {
                    text: "終了小節:"
                }

                SpinBox {
                    id: rangeEndSpin

                    from: rangeStartSpin.value
                    to: Math.max(1, root.melodyBassBridge.barCount)
                    value: Math.min(4, Math.max(1, root.melodyBassBridge.barCount))
                }

                Button {
                    enabled: !root.melodyBassBridge.busy && root.melodyBassBridge.hasPlan
                    text: "範囲→主旋律"
                    onClicked: root.melodyBassBridge.assignBarRangeRole(rangeStartSpin.value, rangeEndSpin.value, "melody")
                }

                Button {
                    enabled: !root.melodyBassBridge.busy && root.melodyBassBridge.hasPlan
                    text: "範囲→ベース"
                    onClicked: root.melodyBassBridge.assignBarRangeRole(rangeStartSpin.value, rangeEndSpin.value, "bass")
                }

                Button {
                    enabled: !root.melodyBassBridge.busy && root.melodyBassBridge.hasPlan
                    text: "範囲→除外"
                    onClicked: root.melodyBassBridge.assignBarRangeRole(rangeStartSpin.value, rangeEndSpin.value, "exclude")
                }

                Button {
                    enabled: !root.melodyBassBridge.busy && root.melodyBassBridge.hasPlan
                    text: "手動修正をリセット"
                    onClicked: root.melodyBassBridge.resetManualOverrides()
                }
            }

            RowLayout {
                Layout.fillWidth: true
                spacing: 8

                Label {
                    text: "ズーム:"
                }

                Slider {
                    Layout.preferredWidth: 160
                    from: 1.0
                    to: 40.0
                    value: root.melodyBassBridge.zoom
                    onMoved: root.melodyBassBridge.zoom = value
                }

                Label {
                    text: root.melodyBassBridge.zoom.toFixed(1) + "x"
                }
            }

            TimelineScrollView {
                id: pianoScroll

                Layout.fillHeight: true
                Layout.fillWidth: true
                autoFollow: root.melodyBassBridge.playing
                durationSec: root.melodyBassBridge.durationSec
                playheadSec: root.melodyBassBridge.playheadSec

                Column {
                    id: timelineCol

                    height: Math.max(200, pianoScroll.height - 16)
                    width: Math.min(32000, Math.max(100, pianoScroll.width, pianoScroll.width * (root.melodyBassBridge ? root.melodyBassBridge.zoom : 1.0)))
                    onWidthChanged: pianoScroll.syncContentWidth()

                    TimelineRuler {
                        id: mbRuler

                        durationSec: root.melodyBassBridge.durationSec
                        playheadSec: root.melodyBassBridge.playheadSec
                        width: timelineCol.width
                        zoomFactor: root.melodyBassBridge.zoom
                        onSeekRequested: function (sec) {
                            root.melodyBassBridge.playheadSec = sec;
                        }
                        onZoomChangedRequested: function (newZoom) {
                            root.melodyBassBridge.zoom = newZoom;
                        }
                    }

                    Canvas {
                        id: pianoCanvas

                        property int totalBeats: Math.max(16, Math.ceil(root.melodyBassBridge.totalTicks / 960.0))

                        height: Math.max(170, timelineCol.height - mbRuler.height)
                        renderTarget: Canvas.Image
                        width: timelineCol.width

                        Connections {
                            function onParamsChanged() {
                                pianoCanvas.requestPaint();
                            }

                            function onPreviewChanged() {
                                pianoCanvas.requestPaint();
                            }

                            target: root.melodyBassBridge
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

                            var minP = root.melodyBassBridge.minPitch;
                            var maxP = root.melodyBassBridge.maxPitch;
                            var pitchSpan = Math.max(12, maxP - minP + 1);
                            var headerH = 22;
                            var bodyH = Math.max(40, height - headerH);
                            var rowH = bodyH / pitchSpan;
                            var totalT = Math.max(960, root.melodyBassBridge.totalTicks);
                            var pxPerTick = width / totalT;
                            var pxPerBeat = 960.0 * pxPerTick;

                            // 音高グリッド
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

                            var bpb = Math.max(1, root.melodyBassBridge.beatsPerBar);
                            var missMel = root.melodyBassBridge.missingMelodyBars || [];
                            var missBass = root.melodyBassBridge.missingBassBars || [];

                            ctx.fillStyle = "#27272a";
                            ctx.fillRect(0, 0, width, headerH);

                            for (var b = 0; b <= totalBeats; b++) {
                                var bx = b * pxPerBeat;
                                var isBar = (b % bpb) === 0;
                                if (isBar) {
                                    var barNum = Math.floor(b / bpb) + 1;
                                    var hasMiss = missMel.indexOf(barNum) >= 0 || missBass.indexOf(barNum) >= 0;
                                    if (hasMiss) {
                                        ctx.fillStyle = "rgba(239, 68, 68, 0.35)";
                                        ctx.fillRect(bx, 0, bpb * pxPerBeat, headerH);
                                    }
                                    ctx.fillStyle = hasMiss ? "#fca5a5" : "#d4d4d8";
                                    ctx.font = "10px sans-serif";
                                    ctx.fillText("M" + barNum, bx + 3, 14);
                                }
                                ctx.strokeStyle = isBar ? "#52525b" : "#2e2e34";
                                ctx.lineWidth = isBar ? 1.2 : 0.6;
                                ctx.beginPath();
                                ctx.moveTo(bx, headerH);
                                ctx.lineTo(bx, height);
                                ctx.stroke();
                            }

                            // ノート描画
                            var notes = root.melodyBassBridge.previewNotes || [];
                            for (var i = 0; i < notes.length; i++) {
                                var n = notes[i];
                                var nx = n.absTicks * pxPerTick;
                                var nw = Math.max(3, n.lengthTicks * pxPerTick);
                                var ny = headerH + (maxP - n.pitch) * rowH;
                                var nh = Math.max(3, rowH - 1);
                                if (n.role === "melody") {
                                    ctx.fillStyle = "#3b82f6";
                                } else if (n.role === "bass") {
                                    ctx.fillStyle = "#22c55e";
                                } else {
                                    ctx.fillStyle = "rgba(113, 113, 122, 0.45)";
                                }
                                ctx.fillRect(nx, ny, nw, nh);
                                if (n.overridden) {
                                    ctx.strokeStyle = "#facc15";
                                    ctx.lineWidth = 1.5;
                                    ctx.strokeRect(nx, ny, nw, nh);
                                }
                            }
                        }

                        PlayheadOverlay {
                            durationSec: root.melodyBassBridge.durationSec
                            playheadSec: root.melodyBassBridge.playheadSec
                        }

                        MouseArea {
                            anchors.fill: parent
                            onClicked: function (mouse) {
                                var notes = root.melodyBassBridge.previewNotes || [];
                                if (notes.length === 0) {
                                    return;
                                }
                                var minP = root.melodyBassBridge.minPitch;
                                var maxP = root.melodyBassBridge.maxPitch;
                                var pitchSpan = Math.max(12, maxP - minP + 1);
                                var headerH = 22;
                                var bodyH = Math.max(40, pianoCanvas.height - headerH);
                                var rowH = bodyH / pitchSpan;
                                var totalT = Math.max(960, root.melodyBassBridge.totalTicks);
                                var pxPerTick = pianoCanvas.width / totalT;

                                for (var i = notes.length - 1; i >= 0; i--) {
                                    var n = notes[i];
                                    var nx = n.absTicks * pxPerTick;
                                    var nw = Math.max(4, n.lengthTicks * pxPerTick);
                                    var ny = headerH + (maxP - n.pitch) * rowH;
                                    var nh = Math.max(4, rowH - 1);
                                    if (mouse.x >= nx && mouse.x <= nx + nw && mouse.y >= ny && mouse.y <= ny + nh) {
                                        root.melodyBassBridge.handleNoteClick(n.noteId);
                                        return;
                                    }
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
                clickMuted: root.melodyBassBridge.clickMuted
                clickVolume: root.melodyBassBridge.clickVolume
                durationSec: root.melodyBassBridge.durationSec
                musicMuted: root.melodyBassBridge.musicMuted
                musicVolume: root.melodyBassBridge.musicVolume
                playheadSec: root.melodyBassBridge.playheadSec
                playing: root.melodyBassBridge.playing
                onClickMuteToggled: checked => root.melodyBassBridge.clickMuted = checked
                onClickVolumeMoved: value => root.melodyBassBridge.clickVolume = value
                onMusicMuteToggled: checked => root.melodyBassBridge.musicMuted = checked
                onMusicVolumeMoved: value => root.melodyBassBridge.musicVolume = value
                onSeekToStartRequested: root.melodyBassBridge.seekToStart()
                onStepBarRequested: delta => root.melodyBassBridge.stepBar(delta)
                onStopPlaybackRequested: root.melodyBassBridge.stopPlayback()
                onTogglePlaybackRequested: root.melodyBassBridge.togglePlayback()

                RowLayout {
                    spacing: 6

                    Label {
                        text: "試聴対象:"
                    }

                    ComboBox {
                        Layout.preferredWidth: 165
                        currentIndex: ["both", "melody", "bass", "all"].indexOf(root.melodyBassBridge.previewFilterMode)
                        enabled: !root.melodyBassBridge.busy
                        model: ["主旋律 + ベース", "主旋律のみ", "ベースのみ", "すべて (伴奏含む)"]
                        onActivated: function (idx) {
                            const modes = ["both", "melody", "bass", "all"];
                            if (idx >= 0 && idx < modes.length) {
                                root.melodyBassBridge.previewFilterMode = modes[idx];
                            }
                        }
                    }
                }
            }

            Label {
                Layout.fillWidth: true
                Layout.minimumWidth: 0
                Layout.preferredWidth: 0
                font.pixelSize: 12
                text: root.melodyBassBridge.summaryText
                wrapMode: Text.WordWrap
            }
        }
    }

    GroupBox {
        Layout.fillWidth: true
        title: "SoundCraft への骨格トラック出力"

        Flow {
            anchors.fill: parent
            spacing: 10

            CheckBox {
                checked: root.melodyBassBridge.exportMelody
                enabled: !root.melodyBassBridge.busy
                text: "主旋律:"
                onToggled: root.melodyBassBridge.exportMelody = checked
            }

            TextField {
                Layout.preferredWidth: 165
                enabled: !root.melodyBassBridge.busy && root.melodyBassBridge.exportMelody
                selectByMouse: true
                text: root.melodyBassBridge.melodyTrackName
                onEditingFinished: root.melodyBassBridge.melodyTrackName = text
            }

            CheckBox {
                checked: root.melodyBassBridge.exportBass
                enabled: !root.melodyBassBridge.busy
                text: "ベース:"
                onToggled: root.melodyBassBridge.exportBass = checked
            }

            TextField {
                Layout.preferredWidth: 165
                enabled: !root.melodyBassBridge.busy && root.melodyBassBridge.exportBass
                selectByMouse: true
                text: root.melodyBassBridge.bassTrackName
                onEditingFinished: root.melodyBassBridge.bassTrackName = text
            }

            CheckBox {
                checked: root.melodyBassBridge.muteSource
                enabled: !root.melodyBassBridge.busy
                text: "元トラックをミュート"
                onToggled: root.melodyBassBridge.muteSource = checked
            }

            Button {
                enabled: !root.melodyBassBridge.busy && root.melodyBassBridge.hasPlan
                highlighted: true
                text: root.melodyBassBridge.busy ? "出力中..." : "SoundCraft に出力"
                onClicked: root.melodyBassBridge.applyToSoundCraft()
            }
        }
    }
}
