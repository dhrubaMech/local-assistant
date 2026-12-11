import QtQuick

// A frosted panel: translucent fill, a soft top sheen and a hairline border.
Item {
    id: glass
    property real radius: Theme.s(16)
    property color fill: Theme.panel
    property color line: Theme.panelLine
    default property alias content: inner.data

    Rectangle {
        anchors.fill: parent
        radius: glass.radius
        color: glass.fill
    }
    Rectangle {
        anchors.fill: parent
        radius: glass.radius
        gradient: Gradient {
            GradientStop { position: 0.0; color: Theme.sheen }
            GradientStop { position: 0.45; color: "#00FFFFFF" }
        }
    }
    Rectangle {
        anchors.fill: parent
        radius: glass.radius
        color: "transparent"
        border.width: 1
        border.color: glass.line
    }
    Item {
        id: inner
        anchors.fill: parent
    }
}
