pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Controls

Rectangle {
    id: root

    property var nextMenus: []

    signal menuSelected(string menuId)

    visible: (root.nextMenus || []).length > 0
    color: "#1b2029"
    border.color: "#2e3746"
    border.width: 1
    radius: 6
    implicitWidth: 0
    implicitHeight: flowLayout.implicitHeight + 14

    Flow {
        id: flowLayout

        anchors.left: parent.left
        anchors.right: parent.right
        anchors.verticalCenter: parent.verticalCenter
        anchors.margins: 8
        spacing: 8

        Label {
            height: 28
            verticalAlignment: Text.AlignVCenter
            font.bold: true
            font.pixelSize: 12
            color: "#b7c3d6"
            text: "次のステップ候補:"
        }

        Repeater {
            model: root.nextMenus

            delegate: Button {
                id: nextBtn

                required property int index
                required property var modelData

                height: 28
                highlighted: nextBtn.index === 0
                text: (nextBtn.index + 1) + ". " + String(nextBtn.modelData.title || "") + " →"
                ToolTip.visible: hovered && String(nextBtn.modelData.reason || "").length > 0
                ToolTip.text: String(nextBtn.modelData.reason || "")
                onClicked: root.menuSelected(String(nextBtn.modelData.id || ""))
            }
        }
    }
}
