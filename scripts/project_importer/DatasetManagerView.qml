pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Controls
import QtQuick.Dialogs
import QtQuick.Layouts

ColumnLayout {
    id: root

    required property var datasetBridge

    spacing: 8

    FileDialog {
        id: jsonDialog

        currentFolder: root.datasetBridge.workDirUrl
        nameFilters: ["コード進行 JSON (*.json)", "すべてのファイル (*)"]
        title: "確定コード進行 JSON を選択"
        onAccepted: root.datasetBridge.setChordJsonUrl(jsonDialog.selectedFile)
    }

    GroupBox {
        Layout.fillWidth: true
        title: "収録対象トラック＆コード情報設定（未分離／複数 MIDI 統合対応）"

        ColumnLayout {
            anchors.fill: parent
            spacing: 8

            Flow {
                Layout.fillWidth: true
                spacing: 8

                RowLayout {
                    spacing: 4

                    Label {
                        text: "基準音声:"
                    }

                    ComboBox {
                        Layout.preferredWidth: 185
                        currentIndex: root.datasetBridge.selectedAudioTrackIndex
                        enabled: !root.datasetBridge.busy
                        model: root.datasetBridge.audioTrackLabels
                        onActivated: idx => root.datasetBridge.selectedAudioTrackIndex = idx
                    }
                }

                RowLayout {
                    spacing: 4

                    Label {
                        text: "主旋律除外:"
                    }

                    ComboBox {
                        Layout.preferredWidth: 165
                        currentIndex: root.datasetBridge.selectedMelodyTrackIndex
                        enabled: !root.datasetBridge.busy
                        model: root.datasetBridge.melodyTrackLabels
                        onActivated: idx => root.datasetBridge.selectedMelodyTrackIndex = idx
                    }
                }

                CheckBox {
                    checked: root.datasetBridge.maskTopMelody
                    enabled: !root.datasetBridge.busy
                    text: "高音メロディラインを除外"
                    onToggled: root.datasetBridge.maskTopMelody = checked
                }

                Button {
                    enabled: !root.datasetBridge.busy
                    text: "セッション再読込"
                    onClicked: root.datasetBridge.refreshSessionAndStats()
                }
            }

            RowLayout {
                Layout.fillWidth: true
                spacing: 8

                Label {
                    Layout.alignment: Qt.AlignTop
                    padding: 4
                    text: "ピアノMIDI:"
                }

                Flow {
                    Layout.fillWidth: true
                    spacing: 8

                    Repeater {
                        model: root.datasetBridge.midiTrackItems

                        delegate: CheckBox {
                            id: midiChk

                            required property int index
                            required property var modelData

                            checked: Boolean(midiChk.modelData.checked)
                            enabled: !root.datasetBridge.busy
                            text: midiChk.modelData.name + " (id:" + midiChk.modelData.id + ")"
                            onToggled: root.datasetBridge.setMidiTrackChecked(midiChk.index, midiChk.checked)
                        }
                    }

                    Label {
                        opacity: 0.7
                        padding: 4
                        text: "(MIDI トラックが見つかりません)"
                        visible: (root.datasetBridge.midiTrackItems || []).length === 0
                    }
                }
            }

            Flow {
                Layout.fillWidth: true
                spacing: 8

                RowLayout {
                    spacing: 4

                    Label {
                        text: "収録曲名:"
                    }

                    TextField {
                        Layout.preferredWidth: 170
                        enabled: !root.datasetBridge.busy
                        placeholderText: "例: Song_01"
                        selectByMouse: true
                        text: root.datasetBridge.songTitle
                        onEditingFinished: root.datasetBridge.songTitle = text
                    }
                }

                RowLayout {
                    spacing: 4

                    Label {
                        text: "コードJSON (任意):"
                    }

                    TextField {
                        Layout.preferredWidth: 230
                        enabled: !root.datasetBridge.busy
                        placeholderText: "(未指定時は SoundCraft Markers 2/3)"
                        selectByMouse: true
                        text: root.datasetBridge.chordJsonPath
                        onEditingFinished: root.datasetBridge.chordJsonPath = text
                    }

                    Button {
                        enabled: !root.datasetBridge.busy
                        text: "参照..."
                        onClicked: jsonDialog.open()
                    }
                }
            }
        }
    }

    GroupBox {
        Layout.fillWidth: true
        title: "収録前の準備チェック＆実行"

        ColumnLayout {
            anchors.fill: parent
            spacing: 6

            Flow {
                Layout.fillWidth: true
                spacing: 12

                Repeater {
                    model: root.datasetBridge.prereqItems

                    delegate: RowLayout {
                        id: prereqRow

                        required property var modelData

                        spacing: 4

                        Label {
                            color: prereqRow.modelData.ok ? "#4caf50" : "#ef5350"
                            font.bold: true
                            text: prereqRow.modelData.ok ? "✓" : "✗"
                        }

                        Label {
                            font.bold: true
                            font.pixelSize: 12
                            text: prereqRow.modelData.label
                        }

                        Label {
                            color: "#9aa0aa"
                            font.pixelSize: 11
                            text: "(" + prereqRow.modelData.detail + ")"
                        }
                    }
                }
            }

            RowLayout {
                Layout.fillWidth: true
                spacing: 10

                Button {
                    enabled: !root.datasetBridge.busy && root.datasetBridge.prereqOk
                    highlighted: true
                    text: root.datasetBridge.busy ? "収録中..." : "全小節をパターンMIDI＆抑揚データセットへ追記"
                    onClicked: root.datasetBridge.recordToDatasets()
                }

                BusyIndicator {
                    height: 24
                    running: root.datasetBridge.busy
                    visible: root.datasetBridge.busy
                    width: 24
                }
            }
        }
    }

    GroupBox {
        Layout.fillHeight: true
        Layout.fillWidth: true
        title: "データセット品質選別・試聴管理 (datasets/piano_arrange/clips/*.mid)"

        ColumnLayout {
            anchors.fill: parent
            spacing: 6

            Label {
                Layout.fillWidth: true
                font.pixelSize: 11
                text: root.datasetBridge.statsText
                wrapMode: Text.WordWrap
            }

            SplitView {
                Layout.fillHeight: true
                Layout.fillWidth: true
                orientation: Qt.Horizontal

                ScrollView {
                    SplitView.minimumWidth: 190
                    SplitView.preferredWidth: 250
                    clip: true

                    ListView {
                        model: root.datasetBridge.registeredSongs
                        spacing: 4

                        delegate: Rectangle {
                            id: songRow

                            required property var modelData

                            readonly property bool isSelected: songRow.modelData.song_id === root.datasetBridge.selectedSongId

                            border.color: isSelected ? "#5891e6" : "#333845"
                            color: isSelected ? "#263147" : "#22242c"
                            height: 44
                            radius: 4
                            width: ListView.view.width

                            RowLayout {
                                anchors.fill: parent
                                anchors.leftMargin: 8
                                anchors.rightMargin: 6
                                spacing: 6

                                ColumnLayout {
                                    Layout.fillWidth: true
                                    spacing: 1

                                    Label {
                                        Layout.fillWidth: true
                                        color: "#ffffff"
                                        elide: Text.ElideRight
                                        font.bold: true
                                        font.pixelSize: 12
                                        text: songRow.modelData.song_title
                                    }

                                    Label {
                                        color: "#a8c957"
                                        font.pixelSize: 10
                                        text: "MIDI: " + songRow.modelData.arrange_count + " (採用 " + (songRow.modelData.approved_count !== undefined ? songRow.modelData.approved_count : songRow.modelData.arrange_count) + ")"
                                    }
                                }

                                Button {
                                    Layout.preferredHeight: 24
                                    enabled: !root.datasetBridge.busy
                                    text: "削除"
                                    onClicked: root.datasetBridge.deleteSong(songRow.modelData.song_id)
                                }
                            }

                            MouseArea {
                                anchors.bottom: parent.bottom
                                anchors.left: parent.left
                                anchors.right: parent.right
                                anchors.rightMargin: 56
                                anchors.top: parent.top
                                cursorShape: Qt.PointingHandCursor
                                onClicked: root.datasetBridge.selectRegisteredSong(songRow.modelData.song_id)
                            }
                        }
                    }
                }

                ScrollView {
                    SplitView.fillWidth: true
                    clip: true

                    ListView {
                        model: root.datasetBridge.selectedSongPatterns
                        spacing: 3

                        delegate: Rectangle {
                            id: patRow

                            required property var modelData

                            readonly property bool isPlaying: patRow.modelData.clip_key === root.datasetBridge.playingClipKey
                            readonly property bool isRejected: patRow.modelData.status === "rejected"

                            border.color: isRejected ? "#5a3236" : "#333845"
                            color: isRejected ? "#2a1e22" : "#1f222a"
                            height: 34
                            opacity: isRejected ? 0.65 : 1.0
                            radius: 3
                            width: ListView.view.width

                            RowLayout {
                                anchors.fill: parent
                                anchors.leftMargin: 8
                                anchors.rightMargin: 6
                                spacing: 6

                                Button {
                                    ToolTip.delay: 300
                                    ToolTip.text: patRow.isPlaying ? "試聴停止" : "パターンMIDIを試聴"
                                    ToolTip.visible: hovered
                                    display: AbstractButton.IconOnly
                                    enabled: Boolean(patRow.modelData.has_clip)
                                    highlighted: patRow.isPlaying
                                    icon.color: patRow.isPlaying ? palette.highlightedText : palette.buttonText
                                    icon.height: 14
                                    icon.source: patRow.isPlaying ? "../common/icons/stop.svg" : "../common/icons/play.svg"
                                    icon.width: 14
                                    implicitHeight: 24
                                    implicitWidth: 28
                                    onClicked: root.datasetBridge.previewPatternClip(patRow.modelData.song_id, patRow.modelData.segment_index)
                                }

                                Label {
                                    Layout.preferredWidth: 34
                                    color: "#9aa0aa"
                                    font.pixelSize: 10
                                    text: "#" + (patRow.modelData.segment_index + 1)
                                }

                                Label {
                                    Layout.preferredWidth: 68
                                    color: "#ffffff"
                                    elide: Text.ElideRight
                                    font.bold: true
                                    font.pixelSize: 12
                                    text: patRow.modelData.chord
                                }

                                Label {
                                    Layout.preferredWidth: 52
                                    color: "#cbd5f0"
                                    font.pixelSize: 10
                                    text: patRow.modelData.duration_beats.toFixed(2) + "拍"
                                }

                                Label {
                                    Layout.preferredWidth: 74
                                    color: "#9ec5ff"
                                    elide: Text.ElideRight
                                    font.pixelSize: 10
                                    text: patRow.modelData.lead_label
                                }

                                Label {
                                    Layout.fillWidth: true
                                    color: "#b0b8c8"
                                    elide: Text.ElideRight
                                    font.pixelSize: 10
                                    text: patRow.modelData.atmosphere + " (" + patRow.modelData.note_count + "音)"
                                }

                                Button {
                                    Layout.preferredHeight: 24
                                    highlighted: !patRow.isRejected
                                    text: patRow.isRejected ? "除外中" : "採用"
                                    onClicked: root.datasetBridge.togglePatternStatus(patRow.modelData.song_id, patRow.modelData.segment_index)
                                }

                                Button {
                                    Layout.preferredHeight: 24
                                    text: "削除"
                                    onClicked: root.datasetBridge.deletePatternClip(patRow.modelData.song_id, patRow.modelData.segment_index)
                                }
                            }
                        }
                    }
                }
            }
        }
    }
}
