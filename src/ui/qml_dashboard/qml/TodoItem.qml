import QtQuick

// One task row: checkbox, title, optional deadline, timestamp, and edit / delete actions.
Rectangle {
    id: row
    property string title
    property bool done: false
    property string due
    property string createdAt
    signal toggled()
    signal editRequested()
    signal deleteRequested()

    implicitHeight: Math.max(content.implicitHeight, actions.implicitHeight) + Theme.s(18)
    radius: Theme.s(11)
    color: hover.hovered ? Theme.rowHover : Theme.row
    border.width: 1
    border.color: done ? Theme.alpha(Theme.success, 0.28) : Theme.panelLine
    Behavior on color { ColorAnimation { duration: 140 } }

    HoverHandler { id: hover }

    Rectangle {
        id: check
        x: Theme.s(10)
        y: Theme.s(11)
        width: Theme.s(20)
        height: width
        radius: Theme.s(6)
        color: row.done ? Theme.success : "transparent"
        border.width: 2
        border.color: row.done ? Theme.success : checkArea.containsMouse ? Theme.accent : Theme.ink3
        Behavior on color { ColorAnimation { duration: 140 } }
        Icon {
            anchors.centerIn: parent
            visible: row.done
            name: "check"
            size: 16
            color: "#06231A"
        }
        MouseArea {
            id: checkArea
            anchors.fill: parent
            anchors.margins: -Theme.s(6)
            hoverEnabled: true
            cursorShape: Qt.PointingHandCursor
            onClicked: row.toggled()
        }
    }

    Column {
        id: content
        anchors.left: check.right
        anchors.leftMargin: Theme.s(10)
        anchors.right: actions.left
        anchors.rightMargin: Theme.s(4)
        y: Theme.s(9)
        spacing: Theme.s(3)
        Text {
            width: parent.width
            text: row.title
            wrapMode: Text.Wrap
            color: row.done ? Theme.ink3 : Theme.ink
            font.pixelSize: Theme.s(13)
            font.strikeout: row.done
        }
        Text {
            visible: row.due !== ""
            width: parent.width
            text: "Deadline: " + row.due
            color: Theme.amber
            font.pixelSize: Theme.s(11)
            font.weight: Font.DemiBold
            elide: Text.ElideRight
        }
        Text {
            width: parent.width
            text: row.createdAt
            color: Theme.ink4
            font.pixelSize: Theme.s(11)
        }
    }

    Column {
        id: actions
        anchors.right: parent.right
        anchors.rightMargin: Theme.s(6)
        y: Theme.s(6)
        spacing: Theme.s(2)
        IconButton {
            icon: "edit"
            size: 16
            implicitWidth: Theme.s(28)
            implicitHeight: Theme.s(28)
            onClicked: row.editRequested()
        }
        IconButton {
            icon: "delete_outline"
            size: 17
            implicitWidth: Theme.s(28)
            implicitHeight: Theme.s(28)
            tint: Theme.alpha(Theme.danger, 0.8)
            hoverTint: Theme.danger
            hoverFill: Theme.alpha(Theme.danger, 0.16)
            onClicked: row.deleteRequested()
        }
    }
}
