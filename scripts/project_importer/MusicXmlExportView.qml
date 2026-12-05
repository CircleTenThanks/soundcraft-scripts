import QtQuick
import QtQuick.Controls
import QtQuick.Dialogs
import QtQuick.Layouts

Item {
    id: root

    required property var musicXmlBridge

    FileDialog {
        id: chordJsonDialog

        currentFolder: root.musicXmlBridge.cacheDirUrl
        nameFilters: ["Chord JSON (*.json)"]
        title: "コード解析 JSON を選択"
        onAccepted: root.musicXmlBridge.setChordJsonFromUrl(selectedFile.toString())
    }

    FileDialog {
        id: outputFileDialog

        currentFolder: root.musicXmlBridge.workDirUrl
        fileMode: FileDialog.SaveFile
        nameFilters: ["MusicXML (*.musicxml *.xml)"]
        title: "MusicXML 出力先を選択"
        onAccepted: root.musicXmlBridge.setOutputPathFromUrl(selectedFile.toString())
    }

    ColumnLayout {
        anchors.fill: parent
        spacing: 10

        GroupBox {
            Layout.fillWidth: true
            title: "対象トラック・コードソース設定"

            GridLayout {
                anchors.fill: parent
                columnSpacing: 10
                columns: 3
                rowSpacing: 8

                Label {
                    text: "右手 (RH) / 単一トラック:"
                }

                ComboBox {
                    Layout.fillWidth: true
                    currentIndex: root.musicXmlBridge.selectedRhIndex
                    enabled: !root.musicXmlBridge.busy
                    model: root.musicXmlBridge.rhTrackLabels
                    onActivated: function (idx) {
                        root.musicXmlBridge.selectedRhIndex = idx;
                    }
                }

                Button {
                    enabled: !root.musicXmlBridge.busy
                    text: "トラック更新"
                    onClicked: root.musicXmlBridge.refreshTracks()
                }

                Label {
                    text: "左手 (LH) トラック:"
                }

                ComboBox {
                    Layout.columnSpan: 2
                    Layout.fillWidth: true
                    currentIndex: root.musicXmlBridge.selectedLhIndex
                    enabled: !root.musicXmlBridge.busy
                    model: root.musicXmlBridge.lhTrackLabels
                    onActivated: function (idx) {
                        root.musicXmlBridge.selectedLhIndex = idx;
                    }
                }

                Label {
                    text: "コード/調ソース:"
                }

                ComboBox {
                    Layout.columnSpan: 2
                    Layout.fillWidth: true
                    currentIndex: root.musicXmlBridge.chordSourceIndex
                    enabled: !root.musicXmlBridge.busy
                    model: root.musicXmlBridge.chordSourceLabels
                    onActivated: function (idx) {
                        root.musicXmlBridge.chordSourceIndex = idx;
                    }
                }

                Label {
                    text: "コード JSON:"
                    visible: root.musicXmlBridge.chordSourceIndex === 2
                }

                TextField {
                    Layout.fillWidth: true
                    enabled: !root.musicXmlBridge.busy
                    placeholderText: "cache/chords_*.json"
                    selectByMouse: true
                    text: root.musicXmlBridge.chordJsonPath
                    visible: root.musicXmlBridge.chordSourceIndex === 2
                    onTextEdited: root.musicXmlBridge.chordJsonPath = text
                }

                Button {
                    enabled: !root.musicXmlBridge.busy
                    text: "参照..."
                    visible: root.musicXmlBridge.chordSourceIndex === 2
                    onClicked: chordJsonDialog.open()
                }
            }
        }

        GroupBox {
            Layout.fillWidth: true
            title: "譜面メタデータ・量子化・出力先"

            GridLayout {
                anchors.fill: parent
                columnSpacing: 10
                columns: 4
                rowSpacing: 8

                Label {
                    text: "譜面タイトル:"
                }

                TextField {
                    Layout.fillWidth: true
                    enabled: !root.musicXmlBridge.busy
                    selectByMouse: true
                    text: root.musicXmlBridge.title
                    onTextEdited: root.musicXmlBridge.title = text
                }

                Label {
                    text: "作曲/編曲者:"
                }

                TextField {
                    Layout.fillWidth: true
                    enabled: !root.musicXmlBridge.busy
                    selectByMouse: true
                    text: root.musicXmlBridge.composer
                    onTextEdited: root.musicXmlBridge.composer = text
                }

                Label {
                    text: "最小音価:"
                }

                ComboBox {
                    Layout.fillWidth: true
                    currentIndex: root.musicXmlBridge.quantizeIndex
                    enabled: !root.musicXmlBridge.busy
                    model: root.musicXmlBridge.quantizeLabels
                    onActivated: function (idx) {
                        root.musicXmlBridge.quantizeIndex = idx;
                    }
                }

                CheckBox {
                    Layout.columnSpan: 2
                    checked: root.musicXmlBridge.allowTriplets
                    enabled: !root.musicXmlBridge.busy
                    text: "3連符 (<time-modification>) を許可"
                    onToggled: root.musicXmlBridge.allowTriplets = checked
                }

                Label {
                    text: "出力先 (.musicxml):"
                }

                TextField {
                    Layout.columnSpan: 2
                    Layout.fillWidth: true
                    enabled: !root.musicXmlBridge.busy
                    selectByMouse: true
                    text: root.musicXmlBridge.outputPath
                    onTextEdited: root.musicXmlBridge.outputPath = text
                }

                Button {
                    enabled: !root.musicXmlBridge.busy
                    text: "保存先..."
                    onClicked: outputFileDialog.open()
                }
            }
        }

        GroupBox {
            Layout.fillHeight: true
            Layout.fillWidth: true
            title: "小節プレビュー要約"

            ScrollView {
                anchors.fill: parent

                TextArea {
                    font.family: "Menlo, Monaco, Consolas, monospace"
                    font.pixelSize: 12
                    readOnly: true
                    selectByMouse: true
                    text: root.musicXmlBridge.summaryText
                    wrapMode: TextArea.NoWrap
                }
            }
        }

        RowLayout {
            Layout.fillWidth: true
            spacing: 12

            BusyIndicator {
                Layout.preferredHeight: 28
                Layout.preferredWidth: 28
                running: root.musicXmlBridge.busy
                visible: root.musicXmlBridge.busy
            }

            Item {
                Layout.fillWidth: true
            }

            Button {
                enabled: !root.musicXmlBridge.busy
                highlighted: true
                text: root.musicXmlBridge.busy ? "書き出し中..." : "MusicXML 書き出し"
                onClicked: root.musicXmlBridge.exportMusicXml()
            }
        }
    }
}
