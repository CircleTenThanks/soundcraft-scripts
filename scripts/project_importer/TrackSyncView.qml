pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Controls
import QtQuick.Layouts

ColumnLayout {
    id: root

    required property var syncBridge

    spacing: 10

    GroupBox {
        Layout.fillWidth: true
        title: "同期対象トラック選択（同時に鳴らすパートをセットで選択）"

        ColumnLayout {
            anchors.fill: parent
            spacing: 8

            RowLayout {
                Layout.fillWidth: true
                spacing: 8

                Label {
                    Layout.preferredWidth: 110
                    text: "基準トラック:"
                }

                ComboBox {
                    id: refCombo

                    Layout.fillWidth: true
                    currentIndex: root.syncBridge.refTrackIndex
                    enabled: !root.syncBridge.busy
                    model: root.syncBridge.trackLabels
                    onActivated: function (idx) {
                        root.syncBridge.refTrackIndex = idx;
                    }
                }

                Button {
                    enabled: !root.syncBridge.busy
                    text: "トラック一覧を更新"
                    onClicked: root.syncBridge.refreshTracks()
                }
            }

            RowLayout {
                Layout.fillWidth: true
                spacing: 8

                Label {
                    Layout.alignment: Qt.AlignTop
                    Layout.preferredWidth: 110
                    padding: 4
                    text: "調整対象セット:"
                }

                Flow {
                    Layout.fillWidth: true
                    Layout.minimumWidth: 0
                    Layout.preferredWidth: 0
                    spacing: 10

                    Repeater {
                        model: root.syncBridge.targetTrackItems

                        delegate: CheckBox {
                            id: targetCheck

                            required property int index
                            required property var modelData

                            checked: targetCheck.modelData.checked
                            enabled: !root.syncBridge.busy
                            text: targetCheck.modelData.name + " (" + targetCheck.modelData.kind + ", id:" + targetCheck.modelData.id + ")"
                            onToggled: root.syncBridge.setTargetTrackChecked(targetCheck.index, targetCheck.checked)
                        }
                    }
                }
            }

            Rectangle {
                Layout.fillWidth: true
                Layout.minimumWidth: 0
                Layout.preferredWidth: 0
                border.color: "#B8D0E8"
                border.width: 1
                color: "#F0F6FC"
                implicitHeight: guidanceLabel.implicitHeight + 12
                radius: 4

                Label {
                    id: guidanceLabel

                    anchors.left: parent.left
                    anchors.margins: 6
                    anchors.right: parent.right
                    anchors.top: parent.top
                    color: "#2B3A4A"
                    font.pixelSize: 12
                    text: "※ 右手 (Right Hand)＋左手 (Left Hand) など、同じ構成で同時に鳴る演奏セットをまとめてチェックしてください。\n関係ない別トラックを混ぜたり、すでに分割・同期済みのトラックを単独で再同期すると二重に分割されます。間違えた場合は下の「直前の同期を元に戻す」で復元してからやり直してください。"
                    wrapMode: Text.WordWrap
                }
            }
        }
    }

    GroupBox {
        Layout.fillWidth: true
        title: "類似度解析・同期オプション（倍率変換は「MIDI テンポ倍率・速度変換」メニューに集約）"

        ColumnLayout {
            anchors.fill: parent
            spacing: 8

            Flow {
                Layout.fillWidth: true
                Layout.minimumWidth: 0
                Layout.preferredWidth: 0
                spacing: 10

                RowLayout {
                    spacing: 6

                    Label {
                        text: "前後探索範囲 (拍):"
                    }

                    SpinBox {
                        id: searchSpin

                        enabled: !root.syncBridge.busy
                        from: 1
                        to: 64
                        value: Math.round(root.syncBridge.searchBeats)
                        onValueModified: root.syncBridge.searchBeats = searchSpin.value
                    }
                }

                RowLayout {
                    spacing: 6

                    Label {
                        text: "類似度閾値 (%):"
                    }

                    SpinBox {
                        id: simSpin

                        enabled: !root.syncBridge.busy
                        from: 20
                        to: 90
                        stepSize: 5
                        value: Math.round(root.syncBridge.similarityThreshold * 100)
                        onValueModified: root.syncBridge.similarityThreshold = simSpin.value / 100.0
                    }
                }

                RowLayout {
                    spacing: 6

                    Label {
                        text: "微調整基準:"
                    }

                    ComboBox {
                        id: refineModeCombo

                        Layout.preferredWidth: 230
                        currentIndex: root.syncBridge.refineModeIndex
                        enabled: !root.syncBridge.busy
                        model: root.syncBridge.refineModeLabels
                        onActivated: function (index) {
                            root.syncBridge.refineModeIndex = index;
                        }
                    }
                }
            }
        }
    }

    GroupBox {
        Layout.fillHeight: true
        Layout.fillWidth: true
        title: "1 拍ごとの類似度解析レポート (Dry-Run)"

        Item {
            anchors.fill: parent
            implicitHeight: 0
            implicitWidth: 0

            ScrollView {
                anchors.fill: parent
                clip: true

                TextArea {
                    font.family: Qt.platform.os === "osx" ? "Menlo" : "monospace"
                    font.pixelSize: 12
                    readOnly: true
                    selectByMouse: true
                    text: root.syncBridge.reportText
                    wrapMode: TextEdit.Wrap
                }
            }
        }
    }

    ColumnLayout {
        Layout.fillWidth: true
        Layout.minimumWidth: 0
        Layout.preferredWidth: 0
        spacing: 4

        Label {
            Layout.fillWidth: true
            Layout.minimumWidth: 0
            Layout.preferredWidth: 0
            color: "#4A5568"
            elide: Text.ElideRight
            font.pixelSize: 11
            maximumLineCount: 1
            text: root.syncBridge.canUndoSync ? "復元可能: " + root.syncBridge.undoSummary : ""
            visible: root.syncBridge.canUndoSync
        }

        Flow {
            Layout.fillWidth: true
            Layout.minimumWidth: 0
            Layout.preferredWidth: 0
            spacing: 10

            Button {
                enabled: !root.syncBridge.busy
                highlighted: true
                text: root.syncBridge.busy ? "処理中..." : "1 拍ごとの類似度解析 (Dry-Run)"
                onClicked: root.syncBridge.analyzeSync()
            }

            Button {
                enabled: !root.syncBridge.busy && root.syncBridge.canUndoSync
                text: "直前の同期を元に戻す"
                onClicked: root.syncBridge.undoLastSync()
            }

            Button {
                enabled: !root.syncBridge.busy && root.syncBridge.hasPlan
                highlighted: true
                text: "SoundCraft に同期を反映"
                onClicked: root.syncBridge.applySyncToSoundCraft()
            }
        }
    }
}
