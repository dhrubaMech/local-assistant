import QtQuick

// Labelled checkbox in the dashboard style; the caller owns `checked` and flips it in onClicked.
Item {
    id: opt
    property string text
    property bool checked: false
    property color tint: Theme.coral
    signal clicked()

    implicitWidth: row.width
    implicitHeight: Theme.s(24)
    opacity: enabled ? 1 : 0.6

    Row {
        id: row
        anchors.verticalCenter: parent.verticalCenter
        spacing: Theme.s(8)
        Rectangle {
            width: Theme.s(20)
            height: width
            anchors.verticalCenter: parent.verticalCenter
            radius: Theme.s(6)
            color: opt.checked ? opt.tint : Theme.well
            border.width: 1
            border.color: opt.checked ? opt.tint : Theme.wellLine
            Icon {
                anchors.centerIn: parent
                name: "check"
                size: 14
                color: Theme.accentInk
                visible: opt.checked
            }
        }
        Text {
            anchors.verticalCenter: parent.verticalCenter
            text: opt.text
            color: Theme.ink2
            font.pixelSize: Theme.s(13)
        }
    }
    MouseArea {
        anchors.fill: parent
        enabled: opt.enabled
        cursorShape: Qt.PointingHandCursor
        onClicked: opt.clicked()
    }
}
