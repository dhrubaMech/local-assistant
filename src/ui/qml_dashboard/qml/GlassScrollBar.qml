import QtQuick
import QtQuick.Controls.Basic

// Thin scrollbar that only shows a thumb when there is something to scroll.
ScrollBar {
    id: bar
    implicitWidth: Theme.s(10)
    padding: Theme.s(3)
    contentItem: Rectangle {
        implicitWidth: Theme.s(4)
        radius: width / 2
        color: bar.pressed ? Theme.alpha(Theme.violet, 0.85) : bar.hovered ? Theme.thumbHover : Theme.thumb
        opacity: bar.size < 1.0 ? 1 : 0
        Behavior on color { ColorAnimation { duration: 120 } }
    }
    background: Item {}
}
