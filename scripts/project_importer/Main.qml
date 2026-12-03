pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import "../common/components"

ApplicationWindow {
    id: window

    required property var bridge
    required property var chordBridge
    required property var datasetBridge
    required property var quantizeBridge
    required property var splitBridge
    required property var syncBridge
    required property var tempoBridge
    required property var transcribeBridge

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
            onCurrentIndexChanged: {
                const tabNames = ["素材インポート", "音声テンポ解析", "トラック同期", "左右手分離", "コード検出", "MIDI クオンタイズ", "音声→MIDI変換", "パターン収録"];
                window.bridge.logUiAction("Main", "tab_change", tabNames[tabBar.currentIndex] || String(tabBar.currentIndex));
                if (tabBar.currentIndex === 1) {
                    window.tempoBridge.refreshTracks();
                } else if (tabBar.currentIndex === 2) {
                    window.syncBridge.refreshTracks();
                } else if (tabBar.currentIndex === 3) {
                    window.splitBridge.refreshTracks();
                } else if (tabBar.currentIndex === 4) {
                    window.chordBridge.refreshTracks();
                } else if (tabBar.currentIndex === 5) {
                    window.quantizeBridge.refreshTracks();
                } else if (tabBar.currentIndex === 6) {
                    window.transcribeBridge.refreshTracks();
                } else if (tabBar.currentIndex === 7) {
                    window.datasetBridge.refreshSessionAndStats();
                }
            }

            TabButton {
                text: "素材インポート"
            }

            TabButton {
                text: "音声テンポ解析・拍調整"
            }

            TabButton {
                text: "トラック同期"
            }

            TabButton {
                text: "左右手分離"
            }

            TabButton {
                text: "コード検出＆編集"
            }

            TabButton {
                text: "MIDI クオンタイズ"
            }

            TabButton {
                text: "音声→MIDI変換"
            }

            TabButton {
                text: "パターン収録"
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
                            text: "前回設定を初期化"
                            onClicked: window.bridge.resetSavedUiState()
                        }

                        Button {
                            enabled: !window.bridge.busy
                            text: "SoundCraft 起動 / 再起動"
                            onClicked: window.bridge.restartSoundCraft()
                        }
                    }
                }

                GroupBox {
                    Layout.fillHeight: true
                    Layout.fillWidth: true
                    title: "素材ファイル・トラック名指定（音声 / MIDI / 動画対応）"

                    ColumnLayout {
                        anchors.fill: parent
                        spacing: 8

                        ScrollView {
                            Layout.fillHeight: true
                            Layout.fillWidth: true
                            clip: true

                            ColumnLayout {
                                spacing: 10
                                width: parent.width

                                Repeater {
                                    model: window.bridge.mediaItems

                                    delegate: ColumnLayout {
                                        id: mediaRow

                                        required property int index
                                        required property var modelData

                                        Layout.fillWidth: true
                                        spacing: 4

                                        RowLayout {
                                            Layout.fillWidth: true
                                            spacing: 6

                                            FilePickerRow {
                                                Layout.fillWidth: true
                                                dialogTitle: "メディアファイルを選択 (音声 / MIDI / 動画)"
                                                enabled: !window.bridge.busy
                                                label: "素材 " + (mediaRow.index + 1) + ":"
                                                nameFilters: ["Supported Media (*.flac *.wav *.aiff *.aif *.mp3 *.ogg *.m4a *.aac *.opus *.mid *.midi *.mp4 *.mov *.mkv *.avi *.webm)", "Audio files (*.flac *.wav *.aiff *.aif *.mp3 *.ogg *.m4a *.aac *.opus)", "MIDI files (*.mid *.midi)", "Video files (*.mp4 *.mov *.mkv *.avi *.webm)", "All files (*)"]
                                                path: mediaRow.modelData.path
                                                onPathSelected: function (newPath) {
                                                    window.bridge.setMediaPath(mediaRow.index, newPath);
                                                }
                                            }

                                            Label {
                                                Layout.preferredWidth: 72
                                                color: mediaRow.modelData.kind === "unknown" ? "#c62828" : "#444444"
                                                font.pixelSize: 12
                                                horizontalAlignment: Text.AlignHCenter
                                                text: "[" + mediaRow.modelData.kindLabel + "]"
                                            }

                                            Button {
                                                Layout.preferredWidth: 34
                                                enabled: !window.bridge.busy
                                                text: "-"
                                                ToolTip.text: window.bridge.mediaItems.length > 1 ? "この行を削除" : "パスをクリア"
                                                ToolTip.visible: hovered
                                                onClicked: window.bridge.removeMediaRow(mediaRow.index)
                                            }
                                        }

                                        RowLayout {
                                            Layout.fillWidth: true
                                            visible: mediaRow.modelData.summaryText.length > 0 || mediaRow.modelData.trackItems.length > 0

                                            Item {
                                                Layout.preferredWidth: 128
                                            }

                                            ColumnLayout {
                                                Layout.fillWidth: true
                                                spacing: 4

                                                Label {
                                                    Layout.fillWidth: true
                                                    color: mediaRow.modelData.kind === "unknown" ? "#c62828" : "#666666"
                                                    font.pixelSize: 12
                                                    text: mediaRow.modelData.summaryText
                                                    visible: mediaRow.modelData.summaryText.length > 0
                                                    wrapMode: Text.WordWrap
                                                }

                                                Repeater {
                                                    model: mediaRow.modelData.trackItems

                                                    delegate: RowLayout {
                                                        id: trackNameRow

                                                        required property int index
                                                        required property var modelData

                                                        Layout.fillWidth: true
                                                        spacing: 8

                                                        Label {
                                                            Layout.preferredWidth: 180
                                                            color: "#555555"
                                                            elide: Text.ElideRight
                                                            font.pixelSize: 12
                                                            text: trackNameRow.modelData.originalName + " →"
                                                        }

                                                        TextField {
                                                            id: editedTrackNameField

                                                            Layout.fillWidth: true
                                                            enabled: !window.bridge.busy
                                                            placeholderText: "反映後のトラック名"
                                                            selectByMouse: true
                                                            text: trackNameRow.modelData.editedName
                                                            onTextEdited: window.bridge.setMediaTrackName(mediaRow.index, trackNameRow.index, editedTrackNameField.text)
                                                        }
                                                    }
                                                }
                                            }
                                        }
                                    }
                                }
                            }
                        }

                        RowLayout {
                            Layout.fillWidth: true

                            Button {
                                enabled: !window.bridge.busy
                                text: "+ 素材を追加"
                                onClicked: window.bridge.addMediaRow()
                            }

                            Item {
                                Layout.fillWidth: true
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
                                text: "初期音量 - 音声 (dB):"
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

            ChordAnalysisView {
                chordBridge: window.chordBridge
            }

            MidiQuantizeView {
                quantizeBridge: window.quantizeBridge
            }

            AudioToMidiView {
                transcribeBridge: window.transcribeBridge
            }

            DatasetManagerView {
                datasetBridge: window.datasetBridge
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
