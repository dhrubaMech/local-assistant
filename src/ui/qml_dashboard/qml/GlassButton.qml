import QtQuick
import QtQuick.Controls

// Pill button. Ghost glass by default; `filled` paints it with `tint`.
// `tip` shows a small label on hover, handy for icon-only buttons.
Rectangle {
    id: btn
    property string text
    property string tip
    property string icon
    property bool filled: false
    property bool frosted: false
    property color tint: Theme.violet
    property color textColor: filled ? Theme.accentInk : frosted ? tint : Theme.ink2
    property real fontSize: 13
    property real iconSize: 18
    property bool bold: true
    property bool pill: false
    signal clicked()

    implicitHeight: Theme.s(36)
    implicitWidth: row.implicitWidth + Theme.s(text !== "" ? 28 : 18)
    radius: pill ? height / 2 : Theme.s(9)
    opacity: enabled ? 1 : 0.55
    color: filled
        ? (area.pressed ? Qt.darker(tint, 1.18) : area.containsMouse ? Qt.lighter(tint, 1.08) : tint)
        : frosted
            ? (area.pressed ? Theme.chipPressed : area.containsMouse ? Theme.chipHover : Theme.panel)
            : (area.pressed ? Theme.chipPressed : area.containsMouse ? Theme.chipHover : Theme.chip)
    border.width: 1
    border.color: filled ? Qt.rgba(1, 1, 1, 0.22) : frosted ? Theme.alpha(tint, 0.4) : Theme.panelLine
    Behavior on color { ColorAnimation { duration: 140 } }

    Rectangle {
        visible: btn.frosted && !btn.filled
        anchors.fill: parent
        radius: btn.radius
        gradient: Gradient {
            GradientStop { position: 0.0; color: Theme.sheen }
            GradientStop { position: 0.45; color: "#00FFFFFF" }
        }
    }

    Row {
        id: row
        anchors.centerIn: parent
        spacing: Theme.s(7)
        Icon {
            visible: btn.icon !== ""
            anchors.verticalCenter: parent.verticalCenter
            name: btn.icon
            size: btn.iconSize
            color: btn.textColor
        }
        Text {
            visible: btn.text !== ""
            anchors.verticalCenter: parent.verticalCenter
            text: btn.text
            color: btn.textColor
            font.pixelSize: Theme.s(btn.fontSize)
            font.weight: btn.bold ? Font.DemiBold : Font.Normal
        }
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
