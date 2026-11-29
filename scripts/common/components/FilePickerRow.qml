import QtQuick
import QtQuick.Controls
import QtQuick.Dialogs
import QtQuick.Layouts

RowLayout {
    id: root

    property string dialogTitle: "ファイルを選択"
    property string label: "ファイル"
    property var nameFilters: ["All files (*)"]
    property string path: ""
    property string placeholderText: "ファイルパスを入力または選択してください"

    signal pathSelected(string newPath)

    spacing: 8

    Label {
        Layout.preferredWidth: 120
        elide: Text.ElideRight
        text: root.label
    }

    TextField {
        id: pathField

        Layout.fillWidth: true
        placeholderText: root.placeholderText
        selectByMouse: true
        text: root.path
        onTextEdited: {
            root.path = pathField.text;
            root.pathSelected(root.path);
        }
    }

    Button {
        text: "参照..."
        onClicked: fileDialog.open()
    }

    FileDialog {
        id: fileDialog

        nameFilters: root.nameFilters
        title: root.dialogTitle
        onAccepted: {
            const rawUrl = fileDialog.selectedFile.toString();
            const localPath = decodeURIComponent(rawUrl.replace(/^file:\/\//, ""));
            root.path = localPath;
            root.pathSelected(localPath);
        }
    }
}
