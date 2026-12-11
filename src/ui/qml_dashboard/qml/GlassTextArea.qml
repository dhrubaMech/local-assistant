import QtQuick
import QtQuick.Controls.Basic

// Multi-line, scrollable text box sunk into the glass.
ScrollView {
    id: view
    property alias text: editor.text
    property alias placeholderText: editor.placeholderText
    property alias readOnly: editor.readOnly
    property alias textColor: editor.color
    property alias textArea: editor

    clip: true
    ScrollBar.horizontal.policy: ScrollBar.AlwaysOff
    ScrollBar.vertical: GlassScrollBar {
        parent: view
        x: view.width - width - Theme.s(2)
        y: view.topPadding + Theme.s(4)
        height: view.availableHeight - Theme.s(8)
    }
    background: Rectangle {
        radius: Theme.s(10)
        color: Theme.well
        border.width: 1
        border.color: editor.activeFocus && !editor.readOnly ? Theme.alpha(Theme.accent, 0.6) : Theme.wellLine
        Behavior on border.color { ColorAnimation { duration: 150 } }
    }

    TextArea {
        id: editor
        wrapMode: TextEdit.Wrap
        color: Theme.ink
        font.pixelSize: Theme.s(13)
        placeholderTextColor: Theme.ink4
        selectionColor: Theme.alpha(Theme.accent, 0.4)
        selectedTextColor: Theme.ink
        selectByMouse: true
        padding: Theme.s(12)
        background: null
    }
}
