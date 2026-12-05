pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Controls
import QtQuick.Layouts

Item {
    id: placeholder

    property string categoryName: ""
    property string descriptionText: ""
    property var tags: []
    property string titleText: ""

    ColumnLayout {
        anchors.centerIn: parent
        spacing: 12
        width: Math.max(200, Math.min(placeholder.width - 48, 560))

        Label {
            Layout.fillWidth: true
            Layout.minimumWidth: 0
            Layout.preferredWidth: 0
            elide: Text.ElideRight
            font.pixelSize: 12
            opacity: 0.7
            text: placeholder.categoryName
        }

        Label {
            Layout.fillWidth: true
            Layout.minimumWidth: 0
            Layout.preferredWidth: 0
            font.bold: true
            font.pixelSize: 18
            text: placeholder.titleText + "（実装予定）"
            wrapMode: Text.WordWrap
        }

        Rectangle {
            Layout.fillWidth: true
            Layout.minimumWidth: 0
            Layout.preferredWidth: 0
            border.color: palette.mid
            border.width: 1
            color: palette.alternateBase
            implicitHeight: descLabel.implicitHeight + 24
            radius: 6

            Label {
                id: descLabel

                anchors.left: parent.left
                anchors.margins: 12
                anchors.right: parent.right
                anchors.top: parent.top
                text: placeholder.descriptionText || "この機能は今後のフェーズで実装予定です。カテゴリメニューの構成・導線・検索タグ検証用に配置されています。"
                wrapMode: Text.WordWrap
            }
        }

        Flow {
            Layout.fillWidth: true
            Layout.minimumWidth: 0
            Layout.preferredWidth: 0
            spacing: 6
            visible: (placeholder.tags || []).length > 0

            Label {
                font.pixelSize: 11
                opacity: 0.75
                padding: 4
                text: "検索タグ:"
            }

            Repeater {
                model: placeholder.tags || []

                delegate: Rectangle {
                    id: tagChip

                    required property string modelData

                    border.color: palette.mid
                    border.width: 1
                    color: palette.window
                    implicitHeight: tagLbl.implicitHeight + 6
                    implicitWidth: tagLbl.implicitWidth + 12
                    radius: 10

                    Label {
                        id: tagLbl

                        anchors.centerIn: parent
                        font.pixelSize: 11
                        text: tagChip.modelData
                    }
                }
            }
        }
    }
}
