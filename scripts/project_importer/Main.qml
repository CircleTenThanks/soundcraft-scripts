pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import "../common/components"

ApplicationWindow {
    id: window

    required property var bridge
    required property var splitBridge
    required property var syncBridge
    required property var tempoBridge

    height: 820
    minimumHeight: 680
    minimumWidth: 820
    title: "SoundCraft プロジェクト素材インポーター"
    visible: true
    width: 920

    ColumnLayout {
        anchors.fill: parent
        anchors.margins: 16
        spacing: 10

        TabBar {
            id: tabBar

            Layout.fillWidth: true

            TabButton {
                text: "素材インポート"
            }

            TabButton {
                text: "FLAC テンポ解析・拍調整"
            }

            TabButton {
                text: "トラック同期"
            }

            TabButton {
                text: "左右手分離"
            }
        }

        StackLayout {
            Layout.fillHeight: true
            Layout.fillWidth: true
            currentIndex: tabBar.currentIndex

            ColumnLayout {
                spacing: 10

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

                        Button {
                            enabled: !window.bridge.busy
                            text: "SoundCraft 起動 / 再起動"
                            onClicked: window.bridge.restartSoundCraft()
                        }
                    }
                }

                GroupBox {
                    Layout.fillWidth: true
                    title: "素材ファイル・トラック名指定"

                    ColumnLayout {
                        anchors.fill: parent
                        spacing: 8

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

                        RowLayout {
                            Layout.fillWidth: true
                            visible: window.bridge.flacPath.length > 0

                            Item {
                                Layout.preferredWidth: 128
                            }

                            Label {
                                color: "#666666"
                                font.pixelSize: 12
                                text: "反映トラック名:"
                            }

                            TextField {
                                id: audioNameField

                                Layout.fillWidth: true
                                enabled: !window.bridge.busy
                                placeholderText: "オーディオトラック名"
                                selectByMouse: true
                                text: window.bridge.audioTrackName
                                onTextEdited: window.bridge.audioTrackName = audioNameField.text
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
                                spacing: 4

                                Label {
                                    Layout.fillWidth: true
                                    color: "#666666"
                                    font.pixelSize: 12
                                    text: window.bridge.sketchTracksText
                                    wrapMode: Text.WordWrap
                                }

                                Repeater {
                                    model: window.bridge.sketchTrackItems

                                    delegate: RowLayout {
                                        id: sketchDelegate

                                        required property int index
                                        required property var modelData

                                        Layout.fillWidth: true
                                        spacing: 8

                                        Label {
                                            Layout.preferredWidth: 180
                                            color: "#555555"
                                            elide: Text.ElideRight
                                            font.pixelSize: 12
                                            text: sketchDelegate.modelData.originalName + " (" + sketchDelegate.modelData.noteCount + " notes) →"
                                        }

                                        TextField {
                                            id: sketchNameField

                                            Layout.fillWidth: true
                                            enabled: !window.bridge.busy
                                            placeholderText: "反映後のトラック名"
                                            selectByMouse: true
                                            text: sketchDelegate.modelData.editedName
                                            onTextEdited: window.bridge.setSketchTrackName(sketchDelegate.index, sketchNameField.text)
                                        }
                                    }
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
                                spacing: 4

                                Label {
                                    Layout.fillWidth: true
                                    color: "#666666"
                                    font.pixelSize: 12
                                    text: window.bridge.arrangeTracksText
                                    wrapMode: Text.WordWrap
                                }

                                Repeater {
                                    model: window.bridge.arrangeTrackItems

                                    delegate: RowLayout {
                                        id: arrangeDelegate

                                        required property int index
                                        required property var modelData

                                        Layout.fillWidth: true
                                        spacing: 8

                                        Label {
                                            Layout.preferredWidth: 180
                                            color: "#555555"
                                            elide: Text.ElideRight
                                            font.pixelSize: 12
                                            text: arrangeDelegate.modelData.originalName + " (" + arrangeDelegate.modelData.noteCount + " notes) →"
                                        }

                                        TextField {
                                            id: arrangeNameField

                                            Layout.fillWidth: true
                                            enabled: !window.bridge.busy
                                            placeholderText: "反映後のトラック名"
                                            selectByMouse: true
                                            text: arrangeDelegate.modelData.editedName
                                            onTextEdited: window.bridge.setArrangeTrackName(arrangeDelegate.index, arrangeNameField.text)
                                        }
                                    }
                                }
                            }
                        }
                    }
                }

                GroupBox {
                    Layout.fillWidth: true
                    title: "SoundCraft 反映設定（音源）"

                    ColumnLayout {
                        anchors.fill: parent
                        spacing: 8

                        RowLayout {
                            Layout.fillWidth: true
                            spacing: 8

                            Label {
                                text: "使用音源:"
                            }

                            ComboBox {
                                id: instrumentCombo

                                Layout.fillWidth: true
                                currentIndex: window.bridge.selectedInstrumentIndex
                                enabled: !window.bridge.busy
                                model: window.bridge.instrumentLabels
                                onActivated: function (index) {
                                    window.bridge.selectedInstrumentIndex = index;
                                }
                            }

                            Button {
                                enabled: !window.bridge.busy && window.bridge.selectedInstrumentIndex > 0
                                text: "全 MIDI トラックに適用"
                                onClicked: window.bridge.applyInstrumentToExistingTracks()
                            }

                            Button {
                                enabled: !window.bridge.busy
                                text: "音源一覧を更新"
                                onClicked: window.bridge.refreshInstruments()
                            }
                        }

                        RowLayout {
                            Layout.fillWidth: true
                            spacing: 12

                            Label {
                                text: "初期音量 - FLAC (dB):"
                            }

                            SpinBox {
                                id: audioVolSpin

                                enabled: !window.bridge.busy
                                from: -60
                                to: 12
                                value: Math.round(window.bridge.audioVolumeDb)
                                onValueModified: window.bridge.audioVolumeDb = audioVolSpin.value
                            }

                            Label {
                                text: "MIDI (dB):"
                            }

                            SpinBox {
                                id: midiVolSpin

                                enabled: !window.bridge.busy
                                from: -60
                                to: 12
                                value: Math.round(window.bridge.midiVolumeDb)
                                onValueModified: window.bridge.midiVolumeDb = midiVolSpin.value
                            }

                            Item {
                                Layout.fillWidth: true
                            }
                        }

                        RowLayout {
                            Layout.fillWidth: true

                            Button {
                                id: togglePresetSaveBtn

                                property bool expanded: false

                                flat: true
                                text: expanded ? "▼ 音色プリセットを新規保存 (隠す)" : "▶ 音色プリセットを新規保存..."
                                onClicked: expanded = !expanded
                            }

                            Item {
                                Layout.fillWidth: true
                            }
                        }

                        RowLayout {
                            Layout.fillWidth: true
                            spacing: 8
                            visible: togglePresetSaveBtn.expanded

                            Label {
                                text: "保存元トラック:"
                            }

                            ComboBox {
                                id: saveTrackCombo

                                Layout.preferredWidth: 200
                                currentIndex: window.bridge.selectedSaveTrackIndex
                                enabled: !window.bridge.busy
                                model: window.bridge.sessionTrackLabels
                                onActivated: function (index) {
                                    window.bridge.selectedSaveTrackIndex = index;
                                }
                            }

                            TextField {
                                id: presetNameField

                                Layout.fillWidth: true
                                enabled: !window.bridge.busy
                                placeholderText: "プリセット名 (例: ivory_piano)"
                                selectByMouse: true
                                text: window.bridge.presetSaveName
                                onTextEdited: window.bridge.presetSaveName = presetNameField.text
                            }

                            Button {
                                enabled: !window.bridge.busy
                                text: "プリセット保存"
                                onClicked: window.bridge.saveCurrentTrackPreset()
                            }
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
            }

            TempoAnalysisView {
                bridge: window.bridge
                tempoBridge: window.tempoBridge
            }

            TrackSyncView {
                syncBridge: window.syncBridge
            }

            HandSplitView {
                splitBridge: window.splitBridge
            }
        }

        LogPanel {
            Layout.fillWidth: true
            Layout.preferredHeight: 150
            logText: window.bridge.logText
            onClearRequested: window.bridge.clearLog()
        }
    }
}
