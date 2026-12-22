import QtQuick
import QtQuick.Controls.Basic

// Drop-down in the glass style; `valueColor` tints the selected value and the chevron.
ComboBox {
    id: combo
    property color valueColor: Theme.ink
    property real fontSize: 13

    implicitHeight: Theme.s(36)
    implicitWidth: Theme.s(150)
    leftPadding: Theme.s(12)
    rightPadding: Theme.s(34)
    font.pixelSize: Theme.s(fontSize)
    font.weight: Font.DemiBold

    contentItem: Text {
        text: combo.displayText
        font: combo.font
        color: combo.valueColor
        verticalAlignment: Text.AlignVCenter
        elide: Text.ElideRight
    }
    indicator: Icon {
        x: combo.width - width - Theme.s(10)
        y: (combo.height - height) / 2
        name: "expand_more"
        size: 20
        color: combo.valueColor
        rotation: combo.popup.visible ? 180 : 0
        Behavior on rotation { NumberAnimation { duration: 150 } }
    }
    background: Rectangle {
        radius: Theme.s(9)
        color: combo.pressed ? Theme.chipPressed : combo.hovered ? Theme.chipHover : Theme.panel
        border.width: 1
        border.color: combo.popup.visible ? Theme.alpha(combo.valueColor, 0.6) : Theme.panelLine
        Behavior on color { ColorAnimation { duration: 140 } }
        Rectangle {
            anchors.fill: parent
            radius: parent.radius
            gradient: Gradient {
                GradientStop { position: 0.0; color: Theme.sheen }
                GradientStop { position: 0.45; color: "#00FFFFFF" }
            }
        }
    }
    delegate: ItemDelegate {
        id: option
        width: ListView.view ? ListView.view.width : combo.width
        height: Theme.s(32)
        highlighted: combo.highlightedIndex === index
        contentItem: Text {
            text: modelData
            color: index === combo.currentIndex ? combo.valueColor : Theme.ink
            font.pixelSize: Theme.s(13)
            font.weight: index === combo.currentIndex ? Font.DemiBold : Font.Normal
            verticalAlignment: Text.AlignVCenter
            leftPadding: Theme.s(4)
        }
        background: Rectangle {
            radius: Theme.s(7)
            color: option.highlighted ? Theme.chipHover : "transparent"
        }
    }
    popup: Popup {
        y: combo.height + Theme.s(4)
        width: Math.max(combo.width, Theme.s(140))
        padding: Theme.s(4)
        implicitHeight: contentItem.implicitHeight + Theme.s(8)
        contentItem: ListView {
            clip: true
            implicitHeight: contentHeight
            model: combo.popup.visible ? combo.delegateModel : null
            currentIndex: combo.highlightedIndex
        }
        background: Rectangle {
            radius: Theme.s(10)
            color: Theme.popup
            border.width: 1
            border.color: Theme.panelLine
        }
    }
}
