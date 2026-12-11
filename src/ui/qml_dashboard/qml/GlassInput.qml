import QtQuick
import QtQuick.Controls.Basic

// Single-line text field sunk into the glass.
TextField {
    id: field
    implicitHeight: Theme.s(38)
    leftPadding: Theme.s(12)
    rightPadding: Theme.s(12)
    font.pixelSize: Theme.s(13)
    color: Theme.ink
    placeholderTextColor: Theme.ink4
    selectionColor: Theme.alpha(Theme.accent, 0.4)
    selectedTextColor: Theme.ink
    verticalAlignment: TextInput.AlignVCenter
    selectByMouse: true
    opacity: enabled ? 1 : 0.7

    background: Rectangle {
        radius: Theme.s(9)
        color: Theme.well
        border.width: 1
        border.color: field.activeFocus ? Theme.alpha(Theme.accent, 0.7) : Theme.wellLine
        Behavior on border.color { ColorAnimation { duration: 150 } }
    }
}
