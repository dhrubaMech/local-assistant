import QtQuick
import QtQuick.Controls

// Compact icon-only button: transparent until hovered, or filled with `activeFill` while `active`.
// `tip` shows a small label on hover.
Rectangle {
    id: btn
    property string tip
    property string icon
    property real size: 18
    property color tint: Theme.ink3
    property color hoverTint: Theme.ink
    property color hoverFill: Theme.chipHover
    property bool active: false
    property color activeFill: Theme.danger
    signal clicked()

    implicitWidth: Theme.s(32)
    implicitHeight: Theme.s(32)
    radius: Theme.s(8)
    color: active ? activeFill : area.pressed ? Theme.chipPressed : area.containsMouse ? hoverFill : "transparent"
    opacity: enabled ? 1 : 0.45
    Behavior on color { ColorAnimation { duration: 120 } }

    Icon {
        anchors.centerIn: parent
        name: btn.icon
        size: btn.size
        color: btn.active ? "white" : area.containsMouse ? btn.hoverTint : btn.tint
    }
    MouseArea {
        id: area
        anchors.fill: parent
        hoverEnabled: true
        cursorShape: Qt.PointingHandCursor
        onClicked: btn.clicked()
    }
    ToolTip {
        visible: btn.tip !== "" && area.containsMouse
        delay: 350
        text: btn.tip
        padding: Theme.s(7)
        contentItem: Text {
            text: btn.tip
            color: Theme.ink
            font.pixelSize: Theme.s(12)
        }
        background: Rectangle {
            radius: Theme.s(7)
            color: Theme.popup
            border.width: 1
            border.color: Theme.panelLine
        }
    }
}
