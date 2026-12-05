pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Controls
import QtQuick.Layouts

ColumnLayout {
    id: root

    required property var syncBridge

    spacing: 12

    GroupBox {
        Layout.fillWidth: true
        title: "変換対象 MIDI トラック選択"

        ColumnLayout {
            anchors.fill: parent
            spacing: 8

            RowLayout {
                Layout.fillWidth: true
                spacing: 8

                Label {
                    Layout.fillWidth: true
                    Layout.minimumWidth: 0
                    Layout.preferredWidth: 0
                    opacity: 0.8
                    text: "SMF 書き出し→時間伸縮→再取り込み方式でクリップ長とサステイン (CC#64) を保ったまま変換します。"
                    wrapMode: Text.WordWrap
                }

                Button {
                    enabled: !root.syncBridge.busy
                    text: "トラック一覧を更新"
                    onClicked: root.syncBridge.refreshTracks()
                }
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
                        visible: targetCheck.modelData.kind === "instrument" || targetCheck.modelData.kind === "midi"
                        onToggled: root.syncBridge.setTargetTrackChecked(targetCheck.index, targetCheck.checked)
                    }
                }
            }
        }
    }

    GroupBox {
        Layout.fillWidth: true
        title: "MIDI テンポ倍率・速度変換オプション"

        ColumnLayout {
            anchors.fill: parent
            spacing: 10

            Flow {
                Layout.fillWidth: true
                Layout.minimumWidth: 0
                Layout.preferredWidth: 0
                spacing: 10

                RowLayout {
                    spacing: 8

                    Label {
                        text: "変換倍率モード:"
                    }

                    ComboBox {
                        id: scaleCombo

                        Layout.preferredWidth: 270
                        currentIndex: root.syncBridge.scaleModeIndex
                        enabled: !root.syncBridge.busy
                        model: ["そのまま (1.0x)", "2 倍にする (2.0x: 60→120BPM 等)", "0.5 倍にする (0.5x)", "任意テンポから変換 (録音BPM指定)"]
                        onActivated: function (idx) {
                            root.syncBridge.scaleModeIndex = idx;
                        }
                    }
                }

                RowLayout {
                    spacing: 6
                    visible: root.syncBridge.scaleModeIndex === 3

                    Label {
                        text: "録音時 BPM:"
                    }

                    TextField {
                        id: recBpmField

                        Layout.preferredWidth: 96
                        enabled: !root.syncBridge.busy
                        placeholderText: "120.0"
                        selectByMouse: true
                        text: root.syncBridge.recordedBpm.toFixed(2)
                        onEditingFinished: {
                            const val = parseFloat(recBpmField.text);
                            if (!isNaN(val) && val > 0)
                                root.syncBridge.recordedBpm = val;
                        }
                    }
                }

                Button {
                    enabled: !root.syncBridge.busy && root.syncBridge.scaleModeIndex > 0
                    highlighted: true
                    text: "選択トラックの MIDI 倍率を変換して反映"
                    onClicked: root.syncBridge.scaleTargetNotes()
                }
            }

            Label {
                Layout.fillWidth: true
                Layout.minimumWidth: 0
                Layout.preferredWidth: 0
                font.pixelSize: 11
                opacity: 0.78
                text: "例: PianoTranscription (120 BPM 出力) の MIDI を 129 BPM のセッションへ合わせる場合は「任意テンポから変換」で録音時 BPM に 120.00 を指定します。元トラックはミュートされ、変換済み新規トラックが追加されます。"
                wrapMode: Text.WordWrap
            }
        }
    }

    Item {
        Layout.fillHeight: true
    }
}
