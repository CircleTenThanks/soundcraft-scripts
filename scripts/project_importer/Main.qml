import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import "../common/components"

ApplicationWindow {
    id: window

    required property var bridge

    height: 620
    minimumHeight: 520
    minimumWidth: 680
    title: "SoundCraft プロジェクト素材インポーター"
    visible: true
    width: 760

    ColumnLayout {
        anchors.fill: parent
        anchors.margins: 16
        spacing: 12

        GroupBox {
            Layout.fillWidth: true
            title: "SoundCraft 接続設定"

            RowLayout {
                anchors.fill: parent
                spacing: 8

                Label {
                    text: "Control Port:"
                }

                SpinBox {
                    id: portSpin

                    editable: true
                    enabled: !window.bridge.busy
                    from: 1
                    to: 65535
                    value: window.bridge.port
                    onValueModified: window.bridge.port = portSpin.value
                }

                Item {
                    Layout.fillWidth: true
                }
            }
        }

        GroupBox {
            Layout.fillWidth: true
            title: "素材ファイル指定"

            ColumnLayout {
                anchors.fill: parent
                spacing: 10

                FilePickerRow {
                    id: flacRow

                    Layout.fillWidth: true
                    dialogTitle: "FLAC 音声ファイルを選択"
                    enabled: !window.bridge.busy
                    label: "FLAC (音声):"
                    nameFilters: ["FLAC files (*.flac)", "Audio files (*.flac *.wav *.aiff)", "All files (*)"]
                    path: window.bridge.flacPath
                    onPathSelected: function (newPath) {
                        window.bridge.flacPath = newPath;
                    }
                }

                FilePickerRow {
                    id: sketchMidiRow

                    Layout.fillWidth: true
                    dialogTitle: "スケッチ用 MIDI ファイルを選択"
                    enabled: !window.bridge.busy
                    label: "スケッチ MIDI:"
                    nameFilters: ["MIDI files (*.mid *.midi)", "All files (*)"]
                    path: window.bridge.sketchMidiPath
                    onPathSelected: function (newPath) {
                        window.bridge.sketchMidiPath = newPath;
                    }
                }

                RowLayout {
                    Layout.fillWidth: true

                    Item {
                        Layout.preferredWidth: 128
                    }

                    ColumnLayout {
                        Layout.fillWidth: true
                        spacing: 2

                        Label {
                            Layout.fillWidth: true
                            color: "#666666"
                            font.pixelSize: 12
                            text: "検出テンポ: " + window.bridge.sketchTempoText
                        }

                        Label {
                            Layout.fillWidth: true
                            color: "#666666"
                            font.pixelSize: 12
                            text: "検出トラック: " + window.bridge.sketchTracksText
                            wrapMode: Text.WordWrap
                        }
                    }
                }

                FilePickerRow {
                    id: arrangeMidiRow

                    Layout.fillWidth: true
                    dialogTitle: "アレンジ用 MIDI ファイルを選択"
                    enabled: !window.bridge.busy
                    label: "アレンジ MIDI:"
                    nameFilters: ["MIDI files (*.mid *.midi)", "All files (*)"]
                    path: window.bridge.arrangeMidiPath
                    onPathSelected: function (newPath) {
                        window.bridge.arrangeMidiPath = newPath;
                    }
                }

                RowLayout {
                    Layout.fillWidth: true

                    Item {
                        Layout.preferredWidth: 128
                    }

                    ColumnLayout {
                        Layout.fillWidth: true
                        spacing: 2

                        Label {
                            Layout.fillWidth: true
                            color: "#666666"
                            font.pixelSize: 12
                            text: "検出テンポ: " + window.bridge.arrangeTempoText
                        }

                        Label {
                            Layout.fillWidth: true
                            color: "#666666"
                            font.pixelSize: 12
                            text: "検出トラック: " + window.bridge.arrangeTracksText
                            wrapMode: Text.WordWrap
                        }
                    }
                }
            }
        }

        GroupBox {
            Layout.fillWidth: true
            title: "SoundCraft 反映テンポ設定"

            RowLayout {
                anchors.fill: parent
                spacing: 8

                Label {
                    text: "反映 BPM:"
                }

                TextField {
                    id: bpmField

                    Layout.preferredWidth: 110
                    enabled: !window.bridge.busy
                    placeholderText: "例: 120.00"
                    selectByMouse: true
                    text: window.bridge.targetBpmText
                    onTextEdited: window.bridge.targetBpmText = bpmField.text
                }

                Button {
                    enabled: !window.bridge.busy && window.bridge.sketchTempoBpm > 0
                    text: "スケッチ MIDI を採用"
                    onClicked: window.bridge.useSketchTempo()
                }

                Button {
                    enabled: !window.bridge.busy && window.bridge.arrangeTempoBpm > 0
                    text: "アレンジ MIDI を採用"
                    onClicked: window.bridge.useArrangeTempo()
                }

                Item {
                    Layout.fillWidth: true
                }
            }
        }

        RowLayout {
            Layout.fillWidth: true
            spacing: 12

            BusyIndicator {
                Layout.preferredHeight: 28
                Layout.preferredWidth: 28
                running: window.bridge.busy
                visible: window.bridge.busy
            }

            Item {
                Layout.fillWidth: true
            }

            Button {
                enabled: !window.bridge.busy
                highlighted: true
                text: window.bridge.busy ? "反映中..." : "SoundCraft に反映"
                onClicked: window.bridge.applyToSoundCraft()
            }
        }

        LogPanel {
            Layout.fillHeight: true
            Layout.fillWidth: true
            logText: window.bridge.logText
            onClearRequested: window.bridge.clearLog()
        }
    }
}
