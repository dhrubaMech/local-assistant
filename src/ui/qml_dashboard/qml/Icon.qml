import QtQuick

// One Material Icons glyph, by ligature name, for example Icon { name: "mic" }.
Text {
    property string name
    property real size: 18
    text: name
    font.family: Theme.icons
    font.pixelSize: Theme.s(size)
    color: Theme.ink
    horizontalAlignment: Text.AlignHCenter
    verticalAlignment: Text.AlignVCenter
    renderType: Text.QtRendering
}
