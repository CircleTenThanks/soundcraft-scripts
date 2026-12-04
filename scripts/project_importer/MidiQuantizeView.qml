import QtQuick
import QtQuick.Controls
import QtQuick.Layouts

Item {
    id: root
    required property var quantizeBridge

    Connections {
        target: root.quantizeBridge
        function onParamsChanged() {
            gridCanvas.requestPaint();
        }
    }

    ScrollView {
        anchors.fill: parent
        clip: true
        contentWidth: availableWidth

        ColumnLayout {
            width: root.width - 24
            anchors.horizontalCenter: parent.horizontalCenter
            spacing: 12

            Item {
                height: 4
            }

            GroupBox {
                title: "対象トラック"
                Layout.fillWidth: true

                Flow {
                    width: parent.width
                    spacing: 10

                    Label {
                        text: "MIDI トラック:"
                        height: 32
                        verticalAlignment: Text.AlignVCenter
                    }

                    ComboBox {
                        id: trackCombo
                        width: 280
                        model: root.quantizeBridge.trackLabels
                        currentIndex: root.quantizeBridge.selectedTrackIndex
                        enabled: !root.quantizeBridge.busy
                        onActivated: index => {
                            root.quantizeBridge.selectedTrackIndex = index;
                        }
                    }

                    Button {
                        text: "トラック再読込"
                        enabled: !root.quantizeBridge.busy
                        onClicked: root.quantizeBridge.refreshTracks()
                    }

                    Label {
                        text: "出力トラック名:"
                        height: 32
                        verticalAlignment: Text.AlignVCenter
                    }

                    TextField {
                        width: 220
                        text: root.quantizeBridge.outputTrackName
                        enabled: !root.quantizeBridge.busy
                        placeholderText: "(未指定時は自動命名)"
                        onEditingFinished: root.quantizeBridge.outputTrackName = text
                    }
                }
            }

            GroupBox {
                title: "Cubase 互換クオンタイズパネル"
                Layout.fillWidth: true

                ColumnLayout {
                    width: parent.width
                    spacing: 10

                    Flow {
                        Layout.fillWidth: true
                        spacing: 14

                        CheckBox {
                            text: "クオンタイズを有効にする"
                            checked: root.quantizeBridge.enableQuantize
                            enabled: !root.quantizeBridge.busy
                            onToggled: root.quantizeBridge.enableQuantize = checked
                        }

                        CheckBox {
                            text: "Soft Quantize"
                            checked: root.quantizeBridge.softQuantize
                            enabled: !root.quantizeBridge.busy && root.quantizeBridge.enableQuantize
                            onToggled: root.quantizeBridge.softQuantize = checked
                        }

                        Row {
                            spacing: 6
                            Label {
                                text: "Quantize Strength:"
                                height: 32
                                verticalAlignment: Text.AlignVCenter
                                opacity: root.quantizeBridge.softQuantize && root.quantizeBridge.enableQuantize ? 1.0 : 0.5
                            }
                            SpinBox {
                                from: 0
                                to: 100
                                stepSize: 5
                                value: Math.round(root.quantizeBridge.strengthPct)
                                enabled: !root.quantizeBridge.busy && root.quantizeBridge.enableQuantize && root.quantizeBridge.softQuantize
                                textFromValue: function (value) {
                                    return value + " %";
                                }
                                valueFromText: function (text) {
                                    return parseInt(text) || 0;
                                }
                                onValueModified: root.quantizeBridge.strengthPct = value
                            }
                        }

                        CheckBox {
                            text: "ノート長もクオンタイズ (Length Quantize)"
                            checked: root.quantizeBridge.lengthQuantize
                            enabled: !root.quantizeBridge.busy && root.quantizeBridge.enableQuantize
                            onToggled: root.quantizeBridge.lengthQuantize = checked
                        }
                    }

                    GridLayout {
                        Layout.fillWidth: true
                        columns: root.width >= 760 ? 4 : 2
                        columnSpacing: 14
                        rowSpacing: 8
                        enabled: !root.quantizeBridge.busy && root.quantizeBridge.enableQuantize

                        Label {
                            text: "Grid Type"
                        }
                        Row {
                            spacing: 8
                            ComboBox {
                                width: 100
                                model: root.quantizeBridge.gridTypeLabels
                                currentIndex: root.quantizeBridge.gridIndex
                                onActivated: index => {
                                    root.quantizeBridge.gridIndex = index;
                                }
                            }
                            CheckBox {
                                text: "付点 (.)"
                                checked: root.quantizeBridge.dotted
                                onToggled: root.quantizeBridge.dotted = checked
                            }
                        }

                        Label {
                            text: "Catch Range (Ticks)"
                        }
                        SpinBox {
                            from: 0
                            to: 960
                            stepSize: 10
                            editable: true
                            value: root.quantizeBridge.catchRangeTicks
                            textFromValue: function (value) {
                                return value === 0 ? "-" : value + " Ticks";
                            }
                            valueFromText: function (text) {
                                return text.trim() === "-" ? 0 : (parseInt(text) || 0);
                            }
                            onValueModified: root.quantizeBridge.catchRangeTicks = value
                        }

                        Label {
                            text: "Quantize Tuplet"
                        }
                        SpinBox {
                            from: 1
                            to: 11
                            value: root.quantizeBridge.tupletN
                            textFromValue: function (value) {
                                return value <= 1 ? "Off" : value + "-連符";
                            }
                            valueFromText: function (text) {
                                return text.trim() === "Off" ? 1 : (parseInt(text) || 1);
                            }
                            onValueModified: root.quantizeBridge.tupletN = value
                        }

                        Label {
                            text: "Safe Range (Ticks)"
                        }
                        SpinBox {
                            from: 0
                            to: 480
                            stepSize: 5
                            editable: true
                            value: root.quantizeBridge.safeRangeTicks
                            textFromValue: function (value) {
                                return value + " Ticks";
                            }
                            valueFromText: function (text) {
                                return parseInt(text) || 0;
                            }
                            onValueModified: root.quantizeBridge.safeRangeTicks = value
                        }

                        Label {
                            text: "Quantize Swing"
                        }
                        SpinBox {
                            from: 0
                            to: 100
                            stepSize: 5
                            editable: true
                            value: Math.round(root.quantizeBridge.swingPct)
                            textFromValue: function (value) {
                                return value + " %";
                            }
                            valueFromText: function (text) {
                                return parseInt(text) || 0;
                            }
                            onValueModified: root.quantizeBridge.swingPct = value
                        }

                        Label {
                            text: "Rough Quantize (Ticks)"
                        }
                        SpinBox {
                            from: 0
                            to: 240
                            stepSize: 5
                            editable: true
                            value: root.quantizeBridge.roughTicks
                            textFromValue: function (value) {
                                return value + " Ticks";
                            }
                            valueFromText: function (text) {
                                return parseInt(text) || 0;
                            }
                            onValueModified: root.quantizeBridge.roughTicks = value
                        }
                    }

                    Rectangle {
                        Layout.fillWidth: true
                        height: 82
                        color: "#15171a"
                        border.color: "#343942"
                        radius: 4

                        Canvas {
                            id: gridCanvas
                            anchors.fill: parent
                            anchors.margins: 6
                            renderTarget: Canvas.Image

                            Component.onCompleted: requestPaint()
                            onWidthChanged: requestPaint()

                            onPaint: {
                                if (width <= 0 || height <= 0) {
                                    return;
                                }
                                const ctx = getContext("2d");
                                ctx.clearRect(0, 0, width, height);

                                const positions = root.quantizeBridge.gridPreviewPositions || [];
                                const usableW = Math.max(10, width - 12);
                                const leftPad = 6;

                                // 16分音符の薄い参照線
                                ctx.strokeStyle = "#2b3038";
                                ctx.lineWidth = 1;
                                for (let i = 0; i <= 16; i++) {
                                    const rx = leftPad + (i / 16.0) * usableW;
                                    ctx.beginPath();
                                    ctx.moveTo(rx, 4);
                                    ctx.lineTo(rx, height - 4);
                                    ctx.stroke();
                                }

                                // クオンタイズグリッド線（スイング・連符反映）
                                ctx.strokeStyle = "#4caf50";
                                ctx.lineWidth = 1.5;
                                for (let j = 0; j < positions.length; j++) {
                                    const px = leftPad + positions[j] * usableW;
                                    ctx.beginPath();
                                    ctx.moveTo(px, height * 0.42);
                                    ctx.lineTo(px, height - 4);
                                    ctx.stroke();
                                }

                                // 拍線（1, 2, 3, 4）
                                ctx.fillStyle = "#e0e4eb";
                                ctx.font = "11px sans-serif";
                                for (let b = 0; b < 4; b++) {
                                    const bx = leftPad + (b / 4.0) * usableW;
                                    ctx.strokeStyle = "#d8dde6";
                                    ctx.lineWidth = 1.5;
                                    ctx.beginPath();
                                    ctx.moveTo(bx, 4);
                                    ctx.lineTo(bx, height * 0.45);
                                    ctx.stroke();
                                    ctx.fillText(String(b + 1), bx + 4, height * 0.48);
                                }
                            }
                        }
                    }
                }
            }

            GroupBox {
                title: "MIDI 整理・最適化オプション"
                Layout.fillWidth: true

                Flow {
                    width: parent.width
                    spacing: 16

                    CheckBox {
                        text: "同音程重複ノート除去（開始早い ＞ 長い ＞ 高ベロシティ優先）"
                        checked: root.quantizeBridge.enableDedup
                        enabled: !root.quantizeBridge.busy
                        onToggled: root.quantizeBridge.enableDedup = checked
                    }

                    CheckBox {
                        text: "サステイン (CC#64) 併用で 16分音符上限へ短縮（既存ペダル維持）"
                        checked: root.quantizeBridge.enableSustain
                        enabled: !root.quantizeBridge.busy
                        onToggled: root.quantizeBridge.enableSustain = checked
                    }

                    CheckBox {
                        text: "1オクターブ収束（競合時は削除）＆ 同時発音数 5音制限（コード考慮）"
                        checked: root.quantizeBridge.enableOctaveAnd5Voice
                        enabled: !root.quantizeBridge.busy
                        onToggled: root.quantizeBridge.enableOctaveAnd5Voice = checked
                    }

                    CheckBox {
                        text: "元トラックをミュート"
                        checked: root.quantizeBridge.muteSource
                        enabled: !root.quantizeBridge.busy
                        onToggled: root.quantizeBridge.muteSource = checked
                    }
                }
            }

            Flow {
                Layout.fillWidth: true
                spacing: 10

                Button {
                    text: "Reset Quantize"
                    enabled: !root.quantizeBridge.busy
                    onClicked: root.quantizeBridge.resetParams()
                }

                Button {
                    text: "プレビュー解析 (Dry-Run)"
                    enabled: !root.quantizeBridge.busy && root.quantizeBridge.trackLabels.length > 0
                    onClicked: root.quantizeBridge.previewDryRun()
                }

                Button {
                    text: "SoundCraft に反映"
                    highlighted: true
                    enabled: !root.quantizeBridge.busy && root.quantizeBridge.trackLabels.length > 0
                    onClicked: root.quantizeBridge.applyToSoundCraft()
                }

                BusyIndicator {
                    running: root.quantizeBridge.busy
                    visible: root.quantizeBridge.busy
                    width: 28
                    height: 28
                }
            }

            GroupBox {
                title: "解析・反映結果"
                Layout.fillWidth: true

                TextArea {
                    width: parent.width
                    height: 150
                    readOnly: true
                    wrapMode: TextArea.Wrap
                    text: root.quantizeBridge.reportText
                    placeholderText: "「プレビュー解析 (Dry-Run)」または「SoundCraft に反映」を実行すると結果が表示されます。"
                }
            }

            Item {
                height: 12
            }
        }
    }
}
