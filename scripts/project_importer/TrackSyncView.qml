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
        title: "同期対象トラック選択（調整対象は複数選択してミックス比較）"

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

    RowLayout {
        Layout.fillWidth: true
        spacing: 12

        Button {
            enabled: !root.syncBridge.busy
            highlighted: true
            text: root.syncBridge.busy ? "処理中..." : "1 拍ごとの類似度解析 (Dry-Run)"
            onClicked: root.syncBridge.analyzeSync()
        }

        Item {
            Layout.fillWidth: true
        }

        Button {
            enabled: !root.syncBridge.busy && root.syncBridge.hasPlan
            highlighted: true
            text: "SoundCraft に同期を反映"
            onClicked: root.syncBridge.applySyncToSoundCraft()
        }
    }
}
