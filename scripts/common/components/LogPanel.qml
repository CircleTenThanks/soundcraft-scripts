import QtQuick
import QtQuick.Controls
import QtQuick.Layouts

ColumnLayout {
    id: root

    property string logText: ""
    property string title: "実行ログ"

    signal clearRequested

    spacing: 4

    RowLayout {
        Layout.fillWidth: true

        Label {
            Layout.fillWidth: true
            font.bold: true
            text: root.title
        }

        Button {
            text: "クリア"
            onClicked: root.clearRequested()
        }
    }

    ScrollView {
        id: scrollView

        Layout.fillHeight: true
        Layout.fillWidth: true
        clip: true

        TextArea {
            id: logArea

            font.family: Qt.platform.os === "osx" ? "Menlo" : "monospace"
            font.pixelSize: 12
            readOnly: true
            selectByMouse: true
            text: root.logText
            wrapMode: TextEdit.Wrap
            onTextChanged: {
                logArea.cursorPosition = logArea.length;
            }
        }
    }
}
