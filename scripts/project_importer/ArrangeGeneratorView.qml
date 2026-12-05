pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Controls
import QtQuick.Dialogs
import QtQuick.Layouts
import "../common/components"

ColumnLayout {
    id: root

    required property var arrangeBridge

    spacing: 8

    FileDialog {
        id: jsonDialog

        currentFolder: root.arrangeBridge.workDirUrl
        nameFilters: ["コード進行 JSON (*.json)", "すべてのファイル (*)"]
        title: "確定コード進行 JSON を選択"
        onAccepted: root.arrangeBridge.setChordJsonUrl(jsonDialog.selectedFile)
    }

    GroupBox {
        Layout.fillWidth: true
        title: "生成対象素材＆オプション設定"

        ColumnLayout {
            anchors.fill: parent
            spacing: 8

            Flow {
                Layout.fillWidth: true
                Layout.minimumWidth: 0
                Layout.preferredWidth: 0
                spacing: 8

                RowLayout {
                    spacing: 4

                    Label {
                        text: "基準音声:"
                    }

                    ComboBox {
                        Layout.preferredWidth: 165
                        currentIndex: root.arrangeBridge.selectedAudioTrackIndex
                        enabled: !root.arrangeBridge.busy
                        model: root.arrangeBridge.audioTrackLabels
                        onActivated: idx => root.arrangeBridge.selectedAudioTrackIndex = idx
                    }
                }

                RowLayout {
                    spacing: 4

                    Label {
                        text: "主旋律MIDI:"
                    }

                    ComboBox {
                        Layout.preferredWidth: 165
                        currentIndex: root.arrangeBridge.selectedMelodyTrackIndex
                        enabled: !root.arrangeBridge.busy
                        model: root.arrangeBridge.midiTrackLabels
                        onActivated: idx => root.arrangeBridge.selectedMelodyTrackIndex = idx
                    }
                }

                RowLayout {
                    spacing: 4

                    Label {
                        text: "ベースMIDI:"
                    }

                    ComboBox {
                        Layout.preferredWidth: 165
                        currentIndex: root.arrangeBridge.selectedBassTrackIndex
                        enabled: !root.arrangeBridge.busy
                        model: root.arrangeBridge.midiTrackLabels
                        onActivated: idx => root.arrangeBridge.selectedBassTrackIndex = idx
                    }
                }

                Button {
                    enabled: !root.arrangeBridge.busy
                    text: "セッション再読込"
                    onClicked: root.arrangeBridge.refreshSessionAndPresets()
                }
            }

            Flow {
                Layout.fillWidth: true
                Layout.minimumWidth: 0
                Layout.preferredWidth: 0
                spacing: 8

                RowLayout {
                    spacing: 4

                    Label {
                        text: "コードJSON (任意):"
                    }

                    TextField {
                        Layout.preferredWidth: 210
                        enabled: !root.arrangeBridge.busy
                        placeholderText: "(未指定時は SoundCraft Chords/Key)"
                        selectByMouse: true
                        text: root.arrangeBridge.chordJsonPath
                        onEditingFinished: root.arrangeBridge.chordJsonPath = text
                    }

                    Button {
                        enabled: !root.arrangeBridge.busy
                        text: "参照..."
                        onClicked: jsonDialog.open()
                    }
                }

                RowLayout {
                    spacing: 4

                    Label {
                        text: "出力音源:"
                    }

                    ComboBox {
                        Layout.preferredWidth: 190
                        currentIndex: root.arrangeBridge.selectedInstrumentIndex
                        enabled: !root.arrangeBridge.busy
                        model: root.arrangeBridge.instrumentLabels
                        onActivated: idx => root.arrangeBridge.selectedInstrumentIndex = idx
                    }
                }
            }

            Flow {
                Layout.fillWidth: true
                spacing: 12

                CheckBox {
                    checked: root.arrangeBridge.includeMelodySkeleton
                    enabled: !root.arrangeBridge.busy
                    text: "主旋律骨格を含める"
                    onToggled: root.arrangeBridge.includeMelodySkeleton = checked
                }

                CheckBox {
                    checked: root.arrangeBridge.includeBassSkeleton
                    enabled: !root.arrangeBridge.busy
                    text: "ベース骨格を含める"
                    onToggled: root.arrangeBridge.includeBassSkeleton = checked
                }

                CheckBox {
                    checked: root.arrangeBridge.applyCleanup
                    enabled: !root.arrangeBridge.busy
                    text: "重複/サステイン/5音制限仕上げ"
                    onToggled: root.arrangeBridge.applyCleanup = checked
                }

                CheckBox {
                    checked: root.arrangeBridge.applyHandSplit
                    enabled: !root.arrangeBridge.busy
                    text: "右手→左手へ分離出力"
                    onToggled: root.arrangeBridge.applyHandSplit = checked
                }
            }
        }
    }

    GroupBox {
        Layout.fillWidth: true
        title: "生成前提チェック＆実行"

        ColumnLayout {
            anchors.fill: parent
            spacing: 6

            Flow {
                Layout.fillWidth: true
                spacing: 10

                Repeater {
                    model: root.arrangeBridge.prereqItems

                    delegate: RowLayout {
                        id: preRow

                        required property var modelData

                        spacing: 4

                        Label {
                            color: preRow.modelData.ok ? "#4caf50" : "#ef5350"
                            font.bold: true
                            text: preRow.modelData.ok ? "✓" : "✗"
                        }

                        Label {
                            font.bold: true
                            font.pixelSize: 11
                            text: preRow.modelData.label
                        }

                        Label {
                            color: "#9aa0aa"
                            font.pixelSize: 10
                            text: "(" + preRow.modelData.detail + ")"
                        }
                    }
                }
            }

            RowLayout {
                Layout.fillWidth: true
                spacing: 10

                Button {
                    enabled: !root.arrangeBridge.busy && root.arrangeBridge.prereqOk
                    highlighted: true
                    text: root.arrangeBridge.busy ? "生成中..." : "ピアノアレンジを自動生成"
                    onClicked: root.arrangeBridge.generateArrangement()
                }

                Button {
                    enabled: !root.arrangeBridge.busy && root.arrangeBridge.hasPlan
                    text: "SoundCraft に出力"
                    onClicked: root.arrangeBridge.applyToSoundCraft()
                }

                BusyIndicator {
                    height: 24
                    running: root.arrangeBridge.busy
                    visible: root.arrangeBridge.busy
                    width: 24
                }
            }
        }
    }

    SplitView {
        Layout.fillHeight: true
        Layout.fillWidth: true
        orientation: Qt.Horizontal

        GroupBox {
            SplitView.minimumWidth: 230
            SplitView.preferredWidth: 320
            title: "小節／区間別 採用パターン"

            ScrollView {
                anchors.fill: parent
                clip: true

                ListView {
                    model: root.arrangeBridge.segmentPlans
                    spacing: 3

                    delegate: Rectangle {
                        id: segRow

                        required property var modelData

                        readonly property bool isSel: segRow.modelData.index === root.arrangeBridge.selectedSegmentIndex

                        border.color: isSel ? "#5891e6" : "#333845"
                        color: isSel ? "#263147" : "#20222b"
                        height: 34
                        radius: 3
                        width: ListView.view.width

                        RowLayout {
                            anchors.fill: parent
                            anchors.leftMargin: 6
                            anchors.rightMargin: 6
                            spacing: 6

                            Label {
                                Layout.preferredWidth: 36
                                color: "#9aa0aa"
                                font.pixelSize: 10
                                text: segRow.modelData.barLabel
                            }

                            Label {
                                Layout.preferredWidth: 58
                                color: "#ffffff"
                                elide: Text.ElideRight
                                font.bold: true
                                font.pixelSize: 12
                                text: segRow.modelData.chord
                            }

                            Label {
                                Layout.fillWidth: true
                                color: "#cbd5f0"
                                elide: Text.ElideRight
                                font.pixelSize: 10
                                text: segRow.modelData.patternLabel
                            }

                            Label {
                                color: "#9ec5ff"
                                font.pixelSize: 10
                                text: segRow.modelData.leadLabel
                                visible: text.length > 0
                            }
                        }

                        MouseArea {
                            anchors.fill: parent
                            cursorShape: Qt.PointingHandCursor
                            onClicked: root.arrangeBridge.selectSegment(segRow.modelData.index)
                        }
                    }
                }
            }
        }

        GroupBox {
            SplitView.fillWidth: true
            title: "選択区間の代替候補（ワンクリック差し替え）"

            ScrollView {
                anchors.fill: parent
                clip: true

                ListView {
                    model: root.arrangeBridge.selectedSegmentCandidates
                    spacing: 4

                    delegate: Rectangle {
                        id: candRow

                        required property var modelData

                        border.color: candRow.modelData.selected ? "#4caf50" : "#333845"
                        color: candRow.modelData.selected ? "#1f3026" : "#22252e"
                        height: 36
                        radius: 4
                        width: ListView.view.width

                        RowLayout {
                            anchors.fill: parent
                            anchors.leftMargin: 8
                            anchors.rightMargin: 8
                            spacing: 8

                            Label {
                                Layout.fillWidth: true
                                color: "#ffffff"
                                elide: Text.ElideRight
                                font.pixelSize: 11
                                text: candRow.modelData.reason
                            }

                            Label {
                                Layout.preferredWidth: 38
                                color: "#a8c957"
                                font.pixelSize: 11
                                horizontalAlignment: Text.AlignRight
                                text: Math.round(candRow.modelData.score * 100) + "%"
                            }

                            Button {
                                Layout.preferredHeight: 24
                                enabled: !candRow.modelData.selected && !root.arrangeBridge.busy
                                text: candRow.modelData.selected ? "採用中" : "差し替え"
                                onClicked: root.arrangeBridge.replaceSegmentCandidate(root.arrangeBridge.selectedSegmentIndex, candRow.modelData.index)
                            }
                        }
                    }
                }
            }
        }
    }

    PlaybackTransportBar {
        Layout.fillWidth: true
        chordOverlayVolume: root.arrangeBridge.arrangeVolume
        clickMuted: root.arrangeBridge.clickMuted
        clickVolume: root.arrangeBridge.clickVolume
        durationSec: root.arrangeBridge.durationSec
        musicMuted: root.arrangeBridge.musicMuted
        musicVolume: root.arrangeBridge.musicVolume
        playWithChords: root.arrangeBridge.playWithArrange
        playheadSec: root.arrangeBridge.playheadSec
        playing: root.arrangeBridge.playing
        showChordOverlay: true
        onChordOverlayVolumeMoved: v => root.arrangeBridge.arrangeVolume = v
        onClickMuteToggled: c => root.arrangeBridge.clickMuted = c
        onClickVolumeMoved: v => root.arrangeBridge.clickVolume = v
        onMusicMuteToggled: c => root.arrangeBridge.musicMuted = c
        onMusicVolumeMoved: v => root.arrangeBridge.musicVolume = v
        onPlayWithChordsToggled: c => root.arrangeBridge.playWithArrange = c
        onSeekToStartRequested: root.arrangeBridge.seekTo(0.0)
        onStepBarRequested: d => root.arrangeBridge.stepBar(d)
        onStopPlaybackRequested: root.arrangeBridge.stopPlayback()
        onTogglePlaybackRequested: root.arrangeBridge.togglePlayback()
    }
}
