pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Controls
import QtQuick.Dialogs
import QtQuick.Layouts

ColumnLayout {
    id: root

    required property var transcribeBridge

    spacing: 10

    FileDialog {
        id: localAudioDialog

        nameFilters: ["音声ファイル (*.flac *.wav *.mp3 *.m4a *.aiff *.ogg)", "すべてのファイル (*)"]
        title: "MIDI 変換するピアノ音声を選択"
        onAccepted: root.transcribeBridge.setLocalAudioUrl(localAudioDialog.selectedFile)
    }

    GroupBox {
        Layout.fillWidth: true
        title: "PianoTranscription による音声 → MIDI 変換（変換後そのまま SoundCraft へ反映）"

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
                        text: "セッション内オーディオトラック:"
                    }

                    ComboBox {
                        Layout.preferredWidth: 260
                        currentIndex: root.transcribeBridge.selectedAudioTrackIndex
                        enabled: !root.transcribeBridge.busy
                        model: root.transcribeBridge.audioTrackLabels
                        onActivated: idx => root.transcribeBridge.selectedAudioTrackIndex = idx
                    }

                    Button {
                        enabled: !root.transcribeBridge.busy
                        text: "トラック一覧を更新"
                        onClicked: root.transcribeBridge.refreshTracks()
                    }
                }
            }

            Flow {
                Layout.fillWidth: true
                Layout.minimumWidth: 0
                Layout.preferredWidth: 0
                spacing: 8

                Label {
                    height: 30
                    text: "またはローカル音声ファイル:"
                    verticalAlignment: Text.AlignVCenter
                }

                TextField {
                    implicitWidth: 280
                    enabled: !root.transcribeBridge.busy
                    placeholderText: "(未指定時は上記オーディオトラックを使用)"
                    selectByMouse: true
                    text: root.transcribeBridge.localAudioPath
                    onEditingFinished: root.transcribeBridge.localAudioPath = text
                }

                Button {
                    enabled: !root.transcribeBridge.busy
                    text: "参照..."
                    onClicked: localAudioDialog.open()
                }

                Button {
                    enabled: !root.transcribeBridge.busy && root.transcribeBridge.localAudioPath.length > 0
                    text: "クリア"
                    onClicked: root.transcribeBridge.localAudioPath = ""
                }
            }

            Flow {
                Layout.fillWidth: true
                Layout.minimumWidth: 0
                Layout.preferredWidth: 0
                spacing: 12

                RowLayout {
                    spacing: 6

                    Label {
                        text: "出力トラック名:"
                    }

                    TextField {
                        Layout.preferredWidth: 200
                        enabled: !root.transcribeBridge.busy
                        placeholderText: "(未指定時は <音声名> (AMT))"
                        selectByMouse: true
                        text: root.transcribeBridge.outputTrackName
                        onEditingFinished: root.transcribeBridge.outputTrackName = text
                    }
                }

                RowLayout {
                    spacing: 6

                    Label {
                        text: "推論デバイス:"
                    }

                    ComboBox {
                        Layout.preferredWidth: 180
                        currentIndex: root.transcribeBridge.deviceIndex
                        enabled: !root.transcribeBridge.busy
                        model: root.transcribeBridge.deviceLabels
                        onActivated: idx => root.transcribeBridge.deviceIndex = idx
                    }
                }

                CheckBox {
                    checked: root.transcribeBridge.alignToBeatGrid
                    enabled: !root.transcribeBridge.busy
                    text: "セッション拍グリッドへ整列する（OFF=手を加えない生出力）"
                    onToggled: root.transcribeBridge.alignToBeatGrid = checked
                }
            }

            Flow {
                Layout.fillWidth: true
                Layout.minimumWidth: 0
                Layout.preferredWidth: 0
                spacing: 10

                Button {
                    enabled: !root.transcribeBridge.busy
                    highlighted: true
                    text: root.transcribeBridge.busy ? "MIDI 変換中..." : "MIDI 変換して SoundCraft に反映"
                    onClicked: root.transcribeBridge.transcribeAndImport()
                }

                BusyIndicator {
                    running: root.transcribeBridge.busy
                    visible: root.transcribeBridge.busy
                    width: 28
                    height: 28
                }
            }
        }
    }

    GroupBox {
        Layout.fillHeight: true
        Layout.fillWidth: true
        title: "変換結果・ワークフロー案内"

        ScrollView {
            anchors.fill: parent
            clip: true

            TextArea {
                font.family: Qt.platform.os === "osx" ? "Menlo" : "monospace"
                font.pixelSize: 12
                readOnly: true
                selectByMouse: true
                text: root.transcribeBridge.reportText
                wrapMode: TextEdit.Wrap
            }
        }
    }
}
