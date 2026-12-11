import QtQuick

// One resource meter: icon, name, live percentage and a bar that turns amber at 70% and red at 90%.
Glass {
    id: card
    property string icon
    property string label
    property real value: 0
    property bool available: true
    readonly property color tone: !available ? Theme.ink4
        : value >= 90 ? Theme.danger : value >= 70 ? Theme.amber : Theme.accent

    implicitHeight: Theme.s(46)
    radius: Theme.s(12)

    Row {
        id: lead
        anchors.left: parent.left
        anchors.leftMargin: Theme.s(12)
        anchors.verticalCenter: parent.verticalCenter
        spacing: Theme.s(8)
        Icon {
            anchors.verticalCenter: parent.verticalCenter
            name: card.icon
            size: 18
            color: card.tone
        }
        Text {
            anchors.verticalCenter: parent.verticalCenter
            text: card.label
            color: Theme.ink2
            font.pixelSize: Theme.s(13)
            font.weight: Font.DemiBold
        }
        Text {
            anchors.verticalCenter: parent.verticalCenter
            text: card.available ? Math.round(card.value) + "%" : "n/a"
            color: card.available ? Theme.ink : Theme.ink4
            font.pixelSize: Theme.s(13)
            font.weight: Font.DemiBold
        }
    }
    Rectangle {
        visible: card.available
        anchors.left: lead.right
        anchors.leftMargin: Theme.s(12)
        anchors.right: parent.right
        anchors.rightMargin: Theme.s(14)
        anchors.verticalCenter: parent.verticalCenter
        height: Theme.s(6)
        radius: height / 2
        color: Theme.track
        Rectangle {
            width: parent.width * Math.max(0, Math.min(1, card.value / 100))
            height: parent.height
            radius: parent.radius
            gradient: Gradient {
                orientation: Gradient.Horizontal
                GradientStop { position: 0.0; color: Theme.alpha(card.tone, 0.55) }
                GradientStop { position: 1.0; color: card.tone }
            }
            Behavior on width { NumberAnimation { duration: 450; easing.type: Easing.OutCubic } }
        }
    }
}
