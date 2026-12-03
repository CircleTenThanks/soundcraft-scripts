pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Controls
import QtQuick.Dialogs
import QtQuick.Layouts

ColumnLayout {
    id: root

    required property var datasetBridge

    spacing: 10

    FileDialog {
        id: jsonDialog

        currentFolder: root.datasetBridge.workDirUrl
        nameFilters: ["コード進行 JSON (*.json)", "すべてのファイル (*)"]
        title: "確定コード進行 JSON を選択"
        onAccepted: root.datasetBridge.setChordJsonUrl(jsonDialog.selectedFile)
    }

    GroupBox {
        Layout.fillWidth: true
        title: "収録対象トラック＆コード情報設定（RH/LH 分離済み MIDI 前提）"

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
                        Layout.preferredWidth: 190
                        currentIndex: root.datasetBridge.selectedAudioTrackIndex
                        enabled: !root.datasetBridge.busy
                        model: root.datasetBridge.audioTrackLabels
                        onActivated: idx => root.datasetBridge.selectedAudioTrackIndex = idx
                    }
                }

                RowLayout {
                    spacing: 4

                    Label {
                        text: "右手 (RH):"
                    }

                    ComboBox {
                        Layout.preferredWidth: 190
                        currentIndex: root.datasetBridge.selectedRhTrackIndex
                        enabled: !root.datasetBridge.busy
                        model: root.datasetBridge.rhTrackLabels
                        onActivated: idx => root.datasetBridge.selectedRhTrackIndex = idx
                    }
                }

                RowLayout {
                    spacing: 4

                    Label {
                        text: "左手 (LH):"
                    }

                    ComboBox {
                        Layout.preferredWidth: 190
                        currentIndex: root.datasetBridge.selectedLhTrackIndex
                        enabled: !root.datasetBridge.busy
                        model: root.datasetBridge.lhTrackLabels
                        onActivated: idx => root.datasetBridge.selectedLhTrackIndex = idx
                    }
                }

                Button {
                    enabled: !root.datasetBridge.busy
                    text: "セッション再読込"
                    onClicked: root.datasetBridge.refreshSessionAndStats()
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
                        Layout.preferredWidth: 180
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
                        Layout.preferredWidth: 250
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
        title: "収録前の必須準備チェック（すべて ✓ で収録可能）"

        ColumnLayout {
            anchors.fill: parent
            spacing: 6

            Repeater {
                model: root.datasetBridge.prereqItems

                delegate: RowLayout {
                    id: prereqRow

                    required property var modelData

                    spacing: 8

                    Label {
                        color: prereqRow.modelData.ok ? "#4caf50" : "#ef5350"
                        font.bold: true
                        text: prereqRow.modelData.ok ? "✓" : "✗"
                    }

                    Label {
                        font.bold: true
                        text: prereqRow.modelData.label
                    }

                    Label {
                        color: "#9aa0aa"
                        text: "(" + prereqRow.modelData.detail + ")"
                    }
                }
            }

            Flow {
                Layout.fillWidth: true
                spacing: 10

                Button {
                    enabled: !root.datasetBridge.busy && root.datasetBridge.prereqOk
                    highlighted: true
                    text: root.datasetBridge.busy ? "収録中..." : "全小節をアレンジ＆抑揚データセットへ追記"
                    onClicked: root.datasetBridge.recordToDatasets()
                }

                BusyIndicator {
                    running: root.datasetBridge.busy
                    visible: root.datasetBridge.busy
                    width: 26
                    height: 26
                }
            }
        }
    }

    GroupBox {
        Layout.fillHeight: true
        Layout.fillWidth: true
        title: "登録済みデータセット管理 (datasets/piano_arrange & velocity_dynamics)"

        ColumnLayout {
            anchors.fill: parent
            spacing: 6

            Label {
                Layout.fillWidth: true
                font.pixelSize: 12
                text: root.datasetBridge.statsText
                wrapMode: Text.WordWrap
            }

            ScrollView {
                Layout.fillHeight: true
                Layout.fillWidth: true
                clip: true

                ListView {
                    model: root.datasetBridge.registeredSongs
                    spacing: 4

                    delegate: Rectangle {
                        id: songRow

                        required property var modelData

                        border.color: "#333845"
                        color: "#22242c"
                        height: 36
                        radius: 4
                        width: ListView.view.width

                        RowLayout {
                            anchors.fill: parent
                            anchors.leftMargin: 10
                            anchors.rightMargin: 10
                            spacing: 10

                            Label {
                                Layout.fillWidth: true
                                color: "#ffffff"
                                elide: Text.ElideRight
                                font.bold: true
                                text: songRow.modelData.song_title + " (" + songRow.modelData.song_id + ")"
                            }

                            Label {
                                color: "#a8c957"
                                font.pixelSize: 11
                                text: "アレンジ: " + songRow.modelData.arrange_count + "件"
                            }

                            Label {
                                color: "#4fc3f7"
                                font.pixelSize: 11
                                text: "抑揚: " + songRow.modelData.velocity_count + "件"
                            }

                            Button {
                                Layout.preferredHeight: 24
                                text: "削除"
                                onClicked: root.datasetBridge.deleteSong(songRow.modelData.song_id)
                            }
                        }
                    }
                }
            }
        }
    }
}
