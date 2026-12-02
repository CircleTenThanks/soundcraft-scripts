pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Controls
import QtQuick.Layouts

ColumnLayout {
    id: root

    required property var bridge
    required property var tempoBridge

    spacing: 8

    Shortcut {
        enabled: root.visible && root.tempoBridge.durationSec > 0 && !(root.Window.activeFocusItem instanceof TextEdit) && !(root.Window.activeFocusItem instanceof TextInput)
        sequence: "Space"
        onActivated: root.tempoBridge.togglePlayback()
    }

    function formatTime(sec) {
        const m = Math.floor(sec / 60);
        const s = (sec % 60).toFixed(1).padStart(4, "0");
        return m + ":" + s;
    }

    GroupBox {
        Layout.fillWidth: true
        title: "対象オーディオトラック読み込み & ズーム"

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
                    id: audioTrackCombo

                    Layout.fillWidth: true
                    currentIndex: root.tempoBridge.selectedAudioTrackIndex
                    enabled: !root.tempoBridge.busy
                    model: root.tempoBridge.audioTrackLabels
                    onActivated: function (index) {
                        root.tempoBridge.selectedAudioTrackIndex = index;
                    }
                }

                Button {
                    enabled: !root.tempoBridge.busy
                    text: "トラック一覧を更新"
                    onClicked: root.tempoBridge.refreshTracks()
                }
            }

            Flow {
                Layout.fillWidth: true
                spacing: 8

                Button {
                    enabled: !root.tempoBridge.busy
                    highlighted: true
                    text: root.tempoBridge.busy ? "解析中..." : "テンポ解析"
                    onClicked: root.tempoBridge.analyzeFlac()
                }

                RowLayout {
                    spacing: 6

                    Label {
                        font.pixelSize: 12
                        text: "ズーム:"
                    }

                    Slider {
                        id: zoomSlider

                        Layout.preferredWidth: 120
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
        Layout.fillHeight: true
        Layout.fillWidth: true
        title: "テンポ・拍子・1拍目調整タイムライン"

        ColumnLayout {
            anchors.fill: parent
            spacing: 4

            Label {
                Layout.fillWidth: true
                color: "#666666"
                font.pixelSize: 11
                text: "ルーラー: クリックでシーク / 上下ドラッグでズーム | テンポ(+/-): 四角追加(1拍目スナップ)・削除・左右ドラッグ | 波形: 1拍目のみ移動可"
            }

            BeatTimelineView {
                id: timeline

                Layout.fillHeight: true
                Layout.fillWidth: true
                beatTimes: root.tempoBridge.beatTimes
                beatsPerBar: root.tempoBridge.timeSignatureNumerator
                canDeleteMarker: root.tempoBridge.canDeleteSelectedMarker
                durationSec: root.tempoBridge.durationSec
                playheadSec: root.tempoBridge.playheadSec
                playing: root.tempoBridge.playing
                selectedMarkerIndex: root.tempoBridge.selectedMarkerIndex
                tempoMarkers: root.tempoBridge.tempoMarkers
                timeSignatureText: root.tempoBridge.timeSignatureText
                waveformPeaks: root.tempoBridge.waveformPeaks
                zoomFactor: zoomSlider.value
                onAddMarkerRequested: root.tempoBridge.addMarkerAtPlayhead()
                onBeatMoveFinished: root.tempoBridge.commitBeatEdits()
                onDownbeatMoved: function (beatIndex, newSec) {
                    root.tempoBridge.moveDownbeat(beatIndex, newSec);
                }
                onMarkerMoveFinished: root.tempoBridge.commitBeatEdits()
                onMarkerMoved: function (index, newSec) {
                    root.tempoBridge.moveMarker(index, newSec);
                }
                onMarkerSelected: function (index) {
                    root.tempoBridge.selectMarker(index);
                }
                onRemoveMarkerRequested: root.tempoBridge.removeSelectedMarker()
                onSeekRequested: function (sec) {
                    root.tempoBridge.seekTo(sec);
                }
                onTimeSignatureChangeRequested: function (num, den) {
                    root.tempoBridge.setTimeSignature(num, den);
                }
                onZoomChangedRequested: function (newZoom) {
                    zoomSlider.value = newZoom;
                }
            }
        }
    }

    GroupBox {
        Layout.fillWidth: true
        title: "選択中テンポマーカーの編集（小節 " + root.tempoBridge.selectedMarkerBar + " / " + root.tempoBridge.selectedMarkerTimeText + "）"

        RowLayout {
            anchors.fill: parent
            spacing: 10

            Label {
                text: "テンポ (BPM):"
            }

            TextField {
                id: markerBpmField

                Layout.preferredWidth: 90
                placeholderText: "120.00"
                selectByMouse: true
                text: root.tempoBridge.selectedMarkerBpmText
                onEditingFinished: {
                    root.tempoBridge.setSelectedMarkerBpm(markerBpmField.text);
                    markerBpmField.focus = false;
                    root.forceActiveFocus();
                }
            }

            Button {
                enabled: !root.tempoBridge.busy && root.tempoBridge.durationSec > 0
                text: "区間テンポを自動検出"
                onClicked: root.tempoBridge.detectSelectedMarkerTempo()
            }

            CheckBox {
                id: gradualCheck

                checked: root.tempoBridge.selectedMarkerGradual
                enabled: root.tempoBridge.selectedMarkerHasNext
                text: root.tempoBridge.selectedMarkerHasNext ? ("次の四角へ徐々に変化 (目標: " + root.tempoBridge.selectedMarkerTargetBpmText + " BPM)") : "次の四角へ徐々に変化 (次の四角なし)"
                onToggled: root.tempoBridge.setSelectedMarkerGradual(gradualCheck.checked)
            }

            Item {
                Layout.fillWidth: true
            }
        }
    }

    GroupBox {
        Layout.fillWidth: true
        title: "クリック音付き試聴 & SoundCraft 反映"

        Flow {
            anchors.fill: parent
            spacing: 10

            Button {
                enabled: root.tempoBridge.durationSec > 0
                text: root.tempoBridge.playing ? "停止 (Space)" : "再生 (Space)"
                onClicked: root.tempoBridge.togglePlayback()
            }

            Label {
                font.family: Qt.platform.os === "osx" ? "Menlo" : "monospace"
                padding: 4
                text: root.formatTime(root.tempoBridge.playheadSec) + " / " + root.formatTime(root.tempoBridge.durationSec)
            }

            RowLayout {
                spacing: 6

                Label {
                    text: "オーディオ:"
                }

                Slider {
                    id: musicVolSlider

                    Layout.preferredWidth: 85
                    from: 0.0
                    to: 1.0
                    value: root.tempoBridge.musicVolume
                    onMoved: root.tempoBridge.musicVolume = musicVolSlider.value
                }

                CheckBox {
                    id: musicMuteCheck

                    checked: root.tempoBridge.musicMuted
                    text: "ミュート"
                    onToggled: root.tempoBridge.musicMuted = musicMuteCheck.checked
                }
            }

            RowLayout {
                spacing: 6

                Label {
                    text: "クリック:"
                }

                Slider {
                    id: clickVolSlider

                    Layout.preferredWidth: 85
                    from: 0.0
                    to: 1.0
                    value: root.tempoBridge.clickVolume
                    onMoved: root.tempoBridge.clickVolume = clickVolSlider.value
                }

                CheckBox {
                    id: clickMuteCheck

                    checked: root.tempoBridge.clickMuted
                    text: "ミュート"
                    onToggled: root.tempoBridge.clickMuted = clickMuteCheck.checked
                }
            }

            Button {
                enabled: !root.tempoBridge.busy && root.tempoBridge.durationSec > 0
                highlighted: true
                text: "テンポトラックへ反映"
                onClicked: root.tempoBridge.applyTempoTrackToSoundCraft()
            }
        }
    }
}
