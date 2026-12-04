pragma ComponentBehavior: Bound
import QtQuick

Item {
    id: root

    required property real durationSec
    property color lineColor: "#ff4d4f"
    property real lineWidth: 1.5
    required property real playheadSec

    anchors.fill: parent
    visible: root.durationSec > 0
    z: 50

    Rectangle {
        id: playheadLine

        color: root.lineColor
        height: parent.height
        width: root.lineWidth
        x: root.durationSec > 0 ? Math.max(0, Math.min(parent.width - width, (root.playheadSec / root.durationSec) * parent.width)) : 0
        y: 0
    }
}
