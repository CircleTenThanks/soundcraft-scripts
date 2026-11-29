pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Controls
import QtQuick.Layouts

ColumnLayout {
    id: root

    required property var bridge
    required property var tempoBridge

    spacing: 10

    function formatTime(sec) {
        const m = Math.floor(sec / 60);
        const s = (sec % 60).toFixed(1).padStart(4, "0");
        return m + ":" + s;
    }

    GroupBox {
        Layout.fillWidth: true
        title: "FLAC テンポ解析パラメータ（チャタリング抑制 & 漸減追従）"

        ColumnLayout {
            anchors.fill: parent
            spacing: 8

            RowLayout {
                Layout.fillWidth: true
                spacing: 8

                Button {
                    enabled: !root.tempoBridge.busy && root.bridge && root.bridge.flacPath.length > 0
                    highlighted: true
                    text: root.tempoBridge.busy ? "解析中..." : "FLAC からテンポ解析"
                    onClicked: root.tempoBridge.analyzeFlac()
                }

                Label {
                    Layout.fillWidth: true
                    color: "#666666"
                    elide: Text.ElideMiddle
                    font.pixelSize: 12
                    text: (root.bridge && root.bridge.flacPath.length > 0) ? ("対象: " + root.bridge.flacPath) : "先に「素材インポート」タブで FLAC を選択してください"
                }
            }

            RowLayout {
                Layout.fillWidth: true
                spacing: 12

                Label {
                    text: "変化閾値 (BPM):"
                }

                SpinBox {
                    id: threshSpin

                    from: 1
                    to: 10
                    value: Math.round(root.tempoBridge.changeThresholdBpm)
                    onValueModified: root.tempoBridge.changeThresholdBpm = threshSpin.value
                }

                Label {
                    text: "最小継続拍:"
                }

                SpinBox {
                    id: minBeatsSpin

                    from: 1
                    to: 16
                    value: root.tempoBridge.minStableBeats
                    onValueModified: root.tempoBridge.minStableBeats = minBeatsSpin.value
                }

                Label {
                    text: "平滑化窓:"
                }

                SpinBox {
                    id: smoothSpin

                    from: 1
                    to: 15
                    stepSize: 2
                    value: root.tempoBridge.smoothWindow
                    onValueModified: root.tempoBridge.smoothWindow = smoothSpin.value
                }

                CheckBox {
                    id: trendCheck

                    checked: root.tempoBridge.enableTrendTracking
                    text: "漸減/加速を追従"
                    onToggled: root.tempoBridge.enableTrendTracking = trendCheck.checked
                }

                Item {
                    Layout.fillWidth: true
                }
            }
        }
    }

    GroupBox {
        Layout.fillWidth: true
        title: "拍位置タイムライン（手動微調整）"

        ColumnLayout {
            anchors.fill: parent
            spacing: 6

            RowLayout {
                Layout.fillWidth: true
                spacing: 8

                Label {
                    color: "#666666"
                    font.pixelSize: 11
                    Layout.fillWidth: true
                    text: "操作: 拍線をドラッグで移動 / Shift+クリックで追加 / 右クリックで削除 / 空き領域クリックでシーク"
                }

                Label {
                    font.pixelSize: 12
                    text: "ズーム:"
                }

                Slider {
                    id: zoomSlider

                    Layout.preferredWidth: 160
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

            BeatTimelineView {
                id: timeline

                Layout.fillWidth: true
                beatTimes: root.tempoBridge.beatTimes
                durationSec: root.tempoBridge.durationSec
                playheadSec: root.tempoBridge.playheadSec
                waveformPeaks: root.tempoBridge.waveformPeaks
                zoomFactor: zoomSlider.value
                onBeatAdded: function (sec) {
                    root.tempoBridge.addBeat(sec);
                }
                onBeatMoved: function (index, newSec) {
                    root.tempoBridge.moveBeat(index, newSec);
                }
                onBeatMoveFinished: root.tempoBridge.commitBeatEdits()
                onBeatRemoved: function (index) {
                    root.tempoBridge.removeBeat(index);
                }
                onSeekRequested: function (sec) {
                    root.tempoBridge.seekTo(sec);
                }
            }
        }
    }

    GroupBox {
        Layout.fillWidth: true
        title: "クリック音付き試聴（個別音量調節）"

        RowLayout {
            anchors.fill: parent
            spacing: 12

            Button {
                enabled: root.tempoBridge.durationSec > 0
                text: root.tempoBridge.playing ? "停止" : "再生"
                onClicked: root.tempoBridge.togglePlayback()
            }

            Label {
                font.family: Qt.platform.os === "osx" ? "Menlo" : "monospace"
                text: root.formatTime(root.tempoBridge.playheadSec) + " / " + root.formatTime(root.tempoBridge.durationSec)
            }

            Label {
                text: "楽曲音量:"
            }

            Slider {
                id: musicVolSlider

                Layout.preferredWidth: 100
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

            Label {
                text: "クリック音量:"
            }

            Slider {
                id: clickVolSlider

                Layout.preferredWidth: 100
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

            Item {
                Layout.fillWidth: true
            }
        }
    }

    GroupBox {
        Layout.fillHeight: true
        Layout.fillWidth: true
        title: "検出テンポイベント一覧 & SoundCraft 反映"

        RowLayout {
            anchors.fill: parent
            spacing: 12

            ListView {
                Layout.fillHeight: true
                Layout.fillWidth: true
                clip: true
                model: root.tempoBridge.tempoEventLabels

                delegate: Label {
                    required property string modelData

                    font.family: Qt.platform.os === "osx" ? "Menlo" : "monospace"
                    font.pixelSize: 12
                    padding: 2
                    text: modelData
                }
            }

            Button {
                enabled: !root.tempoBridge.busy && root.tempoBridge.tempoEventLabels.length > 0
                highlighted: true
                text: "テンポトラックへ反映"
                onClicked: root.tempoBridge.applyTempoTrackToSoundCraft()
            }
        }
    }
}
