import QtQuick

// A tool tab with one main action, centred in the panel: badge icon, title, hint and button.
Item {
    id: page
    property string icon
    property color tone: Theme.accent
    property string title
    property string hint
    property string actionText
    property string actionIcon
    property color actionTint: tone
    property bool busy: false
    property bool pulsing: false
    // Lines reserved for the hint (3 keeps every card's icon/title/button at the same height).
    // A card with extra controls uses fewer so the controls fit in the space that frees up.
    property int hintLines: 3
    // Vertical gap between the icon, title, hint, extra controls and button. Cards can override it.
    property real contentSpacing: Theme.s(14)
    // Optional controls shown between the hint and the action button.
    // Gap from the hint text down to the first extra control (independent of contentSpacing).
    property real extrasGap: Theme.s(14)
    default property alias extras: extraColumn.data
    signal triggered()

    Column {
        id: content
        anchors.horizontalCenter: parent.horizontalCenter
        anchors.verticalCenter: parent.verticalCenter
        // Keep the icon and title where they are on the other cards: the extras grow the column downwards only.
        anchors.verticalCenterOffset: ((extraHolder.visible ? extraHolder.height + content.spacing : 0)
                                       - (3 - page.hintLines) * hintMetrics.height * hintText.lineHeight) / 2
        width: Math.min(parent.width - Theme.s(40), Theme.s(400))
        spacing: page.contentSpacing

        Item {
            anchors.horizontalCenter: parent.horizontalCenter
            width: Theme.s(76)
            height: width
            Rectangle {
                id: ring
                anchors.fill: parent
                radius: width / 2
                color: "transparent"
                border.width: 2
                border.color: page.actionTint
                visible: page.pulsing
                opacity: 0
            }
            ParallelAnimation {
                running: page.pulsing
                loops: Animation.Infinite
                NumberAnimation { target: ring; property: "scale"; from: 1; to: 1.6; duration: 1300; easing.type: Easing.OutCubic }
                NumberAnimation { target: ring; property: "opacity"; from: 0.85; to: 0; duration: 1300 }
            }
            Rectangle {
                anchors.fill: parent
                radius: width / 2
                color: Theme.alpha(page.pulsing ? page.actionTint : page.tone, 0.14)
                border.width: 1
                border.color: Theme.alpha(page.pulsing ? page.actionTint : page.tone, 0.4)
                Behavior on color { ColorAnimation { duration: 200 } }
                Icon {
                    anchors.centerIn: parent
                    name: page.icon
                    size: 36
                    color: page.pulsing ? page.actionTint : page.tone
                }
            }
        }
        Text {
            width: parent.width
            horizontalAlignment: Text.AlignHCenter
            text: page.title
            color: Theme.ink
            font.pixelSize: Theme.s(17)
            font.weight: Font.DemiBold
        }
        Text {
            id: hintText
            width: parent.width
            // Always reserve three lines so the icon, title and button sit at the same height on every card.
            height: Math.max(implicitHeight, hintMetrics.height * lineHeight * page.hintLines)
            horizontalAlignment: Text.AlignHCenter
            verticalAlignment: Text.AlignTop
            wrapMode: Text.Wrap
            text: page.hint
            color: Theme.ink3
            font.pixelSize: Theme.s(12)
            lineHeight: 1.15
            FontMetrics { id: hintMetrics; font: hintText.font }
        }
        Item {
            id: extraHolder
            width: parent.width
            // Only the part above the controls is extra; contentSpacing already adds the rest.
            // Negative values pull the controls up into the hint's spare space (never below 0 total gap).
            readonly property real topGap: page.extrasGap - content.spacing
            height: topGap + extraColumn.height
            visible: extraColumn.childrenRect.height > 0
            Column {
                id: extraColumn
                y: extraHolder.topGap
                width: parent.width
                spacing: Theme.s(10)
            }
        }
        Item { width: 1; height: Theme.s(2) }
        GlassButton {
            anchors.horizontalCenter: parent.horizontalCenter
            implicitHeight: Theme.s(42)
            width: Math.max(Theme.s(220), implicitWidth)
            pill: true
            filled: true
            tint: page.actionTint
            icon: page.actionIcon
            text: page.actionText
            enabled: !page.busy
            onClicked: page.triggered()
        }
    }
}
