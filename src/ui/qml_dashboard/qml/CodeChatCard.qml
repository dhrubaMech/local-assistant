import QtQuick
import QtQuick.Controls
import QtQuick.Layouts

// Code Chat (Stage 7.3): a coding conversation, separate from General Chat. Discussion only, no file access.
ColumnLayout {
    id: card
    required property var chat   // the codeChat backend (CodeChatBackend)
    readonly property bool waiting: chat.chatBusy
        && (codeModel.count === 0 || codeModel.get(codeModel.count - 1).role !== "assistant")
    property int elapsedSecs: 0
    spacing: Theme.s(10)

    Timer {
        interval: 1000
        repeat: true
        running: card.chat.chatBusy
        onRunningChanged: if (running) card.elapsedSecs = 0
        onTriggered: card.elapsedSecs += 1
    }

    function send() {
        if (codeField.text.trim() === "" || chat.chatBusy)
            return
        chat.ask(codeField.text)
        codeField.text = ""
    }

    ListModel { id: codeModel }

    function inlineCode(text) {
        var s = String(text).replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;")
        return s.replace(/`([^`\n]+)`/g,
            '<span style="font-family:Consolas; background-color:rgba(128,128,128,0.22);">&nbsp;$1&nbsp;</span>')
            .replace(/\n/g, "<br>")
    }

    // Each answer is split into text and code blocks; code blocks get their own copy button.
    function segments(text) {
        var out = [], re = /```([\w+-]*)\n?([\s\S]*?)```/g, last = 0, m
        while ((m = re.exec(text)) !== null) {
            if (m.index > last)
                out.push({ code: false, lang: "", text: text.slice(last, m.index) })
            out.push({ code: true, lang: m[1] || "text", text: m[2].replace(/\n$/, "") })
            last = re.lastIndex
        }
        if (last < text.length)
            out.push({ code: false, lang: "", text: text.slice(last) })
        return out
    }

    Connections {
        target: card.chat
        function onChatMessage(sender, role, body) {
            codeModel.append({ sender: sender, role: role, body: body })
            Qt.callLater(function () { codeView.positionViewAtEnd() })
        }
        function onChatAppend(text) {
            if (codeModel.count === 0)
                return
            var last = codeModel.count - 1
            codeModel.setProperty(last, "body", codeModel.get(last).body + text)
            Qt.callLater(function () { codeView.positionViewAtEnd() })
        }
        function onChatReplaceLast(text) {
            if (codeModel.count === 0)
                return
            codeModel.setProperty(codeModel.count - 1, "body", text)
            Qt.callLater(function () { codeView.positionViewAtEnd() })
        }
        function onChatCleared() { codeModel.clear() }
    }

    Rectangle {
        Layout.fillWidth: true
        Layout.preferredHeight: Theme.s(44)
        radius: Theme.s(10)
        color: Theme.row
        border.width: 1
        border.color: Theme.panelLine
        RowLayout {
            anchors.fill: parent
            anchors.leftMargin: Theme.s(12)
            anchors.rightMargin: Theme.s(6)
            spacing: Theme.s(6)
            
            GlassButton {
                Layout.preferredWidth: Theme.s(132)
                Layout.maximumWidth: Theme.s(132)
                implicitHeight: Theme.s(30)
                text: {
                    var n = card.chat.folderName
                    return n === "" ? "Project" : (n.length > 12 ? n.slice(0, 11) + "…" : n)
                }
                icon: "folder_open"
                tip: card.chat.folderPath !== ""
                    ? ("Project (read-only): " + card.chat.folderPath)
                    : "Pick the project folder the model may read (read-only)"
                fontSize: 12
                iconSize: 15
                enabled: !card.chat.chatBusy
                onClicked: card.chat.pickFolder()
            }
            Item { Layout.fillWidth: true }
            CheckOption {
                text: "Auto"
                checked: card.chat.autoAccept
                tint: Theme.success
                onClicked: card.chat.toggleAutoAccept()
            }
            IconButton {
                visible: card.chat.chatContext !== ""
                implicitWidth: Theme.s(26)
                implicitHeight: Theme.s(26)
                icon: "close"
                size: 15
                tip: "Remove context: " + card.chat.chatContext
                onClicked: card.chat.clearContext()
            }
            GlassButton {
                implicitHeight: Theme.s(30)
                icon: "attach_file"
                textColor: card.chat.chatContext !== "" ? Theme.success : Theme.ink2
                tip: card.chat.chatContext !== ""
                    ? ("Context: " + card.chat.chatContext + " (click to replace)")
                    : "Context: None (click to attach file)"
                iconSize: 16
                onClicked: card.chat.attachFile()
            }
            GlassButton {
                implicitHeight: Theme.s(30)
                text: ""
                icon: "add_comment"
                tip: "Start a new code chat"
                fontSize: 12
                iconSize: 15
                enabled: !card.chat.chatBusy
                onClicked: card.chat.clearChat()
            }
            GlassButton {
                implicitHeight: Theme.s(30)
                text: ""
                icon: "history"
                tip: "Open a saved code chat"
                fontSize: 12
                iconSize: 15
                onClicked: codePopup.openList()
            }
        }
    }

    RowLayout {
        Layout.fillWidth: true
        spacing: Theme.s(8)
        GlassInput {
            id: codeField
            Layout.fillWidth: true
            implicitHeight: Theme.s(40)
            enabled: !card.chat.chatBusy
            placeholderText: "Describe the code, paste an error, or ask how something works..."
            onAccepted: card.send()
        }
        GlassButton {
            visible: card.chat.canUndo
            implicitHeight: Theme.s(40)
            icon: "undo"
            text: "Undo"
            tip: "Undo the last applied change"
            onClicked: card.chat.undoLast()
        }
        GlassButton {
            visible: card.chat.chatBusy
            implicitHeight: Theme.s(40)
            icon: "stop"
            text: "Stop"
            tip: "Stop after the current step"
            onClicked: card.chat.stop()
        }
        GlassButton {
            implicitHeight: Theme.s(40)
            filled: true
            tint: Theme.violet
            icon: card.chat.chatBusy ? "hourglass_empty" : "send"
            text: card.chat.chatBusy ? "Thinking…" : "Ask"
            enabled: !card.chat.chatBusy
            onClicked: card.send()
        }
    }

    // Edit proposals from the last answer: nothing is written until Approve.
    ScrollView {
        id: changesScroll
        Layout.fillWidth: true
        Layout.preferredHeight: Math.min(changesCol.implicitHeight, Theme.s(220))
        visible: card.chat.pendingChanges.length > 0
        clip: true
        contentWidth: availableWidth
        ColumnLayout {
            id: changesCol
            width: changesScroll.availableWidth
            spacing: Theme.s(8)
            Repeater {
                model: card.chat.pendingChanges
                delegate: Rectangle {
                    Layout.fillWidth: true
                    implicitHeight: changeBox.implicitHeight + Theme.s(16)
                    radius: Theme.s(10)
                    color: Theme.row
                    border.width: 1
                    border.color: Theme.panelLine
                    ColumnLayout {
                        id: changeBox
                        anchors.fill: parent
                        anchors.margins: Theme.s(8)
                        spacing: Theme.s(6)
                        RowLayout {
                            Layout.fillWidth: true
                            spacing: Theme.s(6)
                            Text {
                                Layout.fillWidth: true
                                text: (modelData.kind === "create" ? "New file: " : "Edit: ") + modelData.path
                                color: Theme.ink
                                font.pixelSize: Theme.s(12)
                                font.weight: Font.DemiBold
                                elide: Text.ElideMiddle
                            }
                            GlassButton {
                                implicitHeight: Theme.s(28)
                                text: "Approve"
                                icon: "check"
                                filled: true
                                tint: Theme.success
                                fontSize: 12
                                iconSize: 14
                                onClicked: card.chat.approve(modelData.id)
                            }
                            GlassButton {
                                implicitHeight: Theme.s(28)
                                text: "Reject"
                                icon: "close"
                                fontSize: 12
                                iconSize: 14
                                onClicked: card.chat.reject(modelData.id)
                            }
                        }
                        TextEdit {
                            Layout.fillWidth: true
                            text: modelData.diff
                            readOnly: true
                            selectByMouse: true
                            wrapMode: TextEdit.NoWrap
                            font.family: "Consolas"
                            font.pixelSize: Theme.s(12)
                            color: Theme.ink2
                        }
                    }
                }
            }
        }
    }

    Rectangle {
        Layout.fillWidth: true
        Layout.fillHeight: true
        radius: Theme.s(10)
        color: Theme.well
        border.width: 1
        border.color: Theme.wellLine

        ListView {
            id: codeView
            anchors.fill: parent
            anchors.margins: Theme.s(12)
            clip: true
            spacing: Theme.s(12)
            boundsBehavior: Flickable.StopAtBounds
            model: codeModel
            ScrollBar.vertical: GlassScrollBar {}
            delegate: Item {
                id: msg
                readonly property string role: model.role
                readonly property string sender: model.sender
                readonly property string body: model.body
                width: ListView.view.width - Theme.s(12)
                height: msgCol.implicitHeight
                Column {
                    id: msgCol
                    width: parent.width
                    spacing: Theme.s(4)
                    RowLayout {
                        width: parent.width
                        Text {
                            Layout.fillWidth: true
                            text: msg.sender
                            color: msg.role === "user" ? Theme.accent
                                : msg.role === "error" ? Theme.danger : Theme.success
                            font.pixelSize: Theme.s(12)
                            font.weight: Font.Bold
                        }
                        IconButton {
                            visible: msg.role === "assistant"
                            implicitWidth: Theme.s(26)
                            implicitHeight: Theme.s(26)
                            icon: "content_copy"
                            size: 14
                            tip: "Copy the whole answer"
                            onClicked: backend.copyText(msg.body)
                        }
                    }
                    Repeater {
                        model: msg.role === "assistant"
                            ? card.segments(msg.body)
                            : [{ code: false, lang: "", text: msg.body }]
                        delegate: Item {
                            id: seg
                            width: msgCol.width
                            visible: modelData.code || modelData.text.trim() !== ""
                            height: visible ? (modelData.code ? codeBox.height : answerText.implicitHeight) : 0
                            Rectangle {
                                id: codeBox
                                visible: modelData.code
                                width: parent.width
                                height: codeCol.implicitHeight + Theme.s(12)
                                radius: Theme.s(8)
                                color: Theme.row
                                border.width: 1
                                border.color: Theme.panelLine
                                ColumnLayout {
                                    id: codeCol
                                    anchors.fill: parent
                                    anchors.margins: Theme.s(6)
                                    spacing: Theme.s(4)
                                    RowLayout {
                                        Layout.fillWidth: true
                                        Text {
                                            Layout.fillWidth: true
                                            text: modelData.lang
                                            color: Theme.ink3
                                            font.pixelSize: Theme.s(11)
                                        }
                                        IconButton {
                                            implicitWidth: Theme.s(24)
                                            implicitHeight: Theme.s(24)
                                            icon: "content_copy"
                                            size: 14
                                            tip: "Copy code"
                                            onClicked: backend.copyText(modelData.text)
                                        }
                                    }
                                    TextEdit {
                                        Layout.fillWidth: true
                                        text: modelData.text
                                        readOnly: true
                                        selectByMouse: true
                                        wrapMode: TextEdit.Wrap
                                        color: Theme.ink
                                        selectionColor: Theme.alpha(Theme.accent, 0.35)
                                        selectedTextColor: Theme.ink
                                        font.family: "Consolas"
                                        font.pixelSize: Theme.s(13)
                                    }
                                }
                            }
                            TextEdit {
                                id: answerText
                                visible: !modelData.code
                                width: parent.width
                                textFormat: TextEdit.RichText
                                text: card.inlineCode(modelData.text.trim())
                                readOnly: true
                                selectByMouse: true
                                wrapMode: TextEdit.Wrap
                                color: msg.role === "error" ? Theme.danger : Theme.ink
                                selectionColor: Theme.alpha(Theme.accent, 0.35)
                                selectedTextColor: Theme.ink
                                font.pixelSize: Theme.s(13)
                            }
                        }
                    }
                }
            }
            footer: Item {
                width: codeView.width
                height: card.waiting ? Theme.s(30) : 0
                Text {
                    visible: card.waiting
                    anchors.bottom: parent.bottom
                    text: (card.chat.statusText !== "" ? card.chat.statusText : "Assistant is thinking…")
                        + "  (" + card.elapsedSecs + "s)"
                    color: Theme.ink3
                    font.pixelSize: Theme.s(12)
                    font.italic: true
                    SequentialAnimation on opacity {
                        running: card.waiting
                        loops: Animation.Infinite
                        NumberAnimation { to: 0.35; duration: 600 }
                        NumberAnimation { to: 1; duration: 600 }
                    }
                }
            }
        }

        Column {
            visible: codeModel.count === 0 && !card.chat.chatBusy
            anchors.centerIn: parent
            spacing: Theme.s(8)
            Icon {
                anchors.horizontalCenter: parent.horizontalCenter
                name: "code"
                size: 34
                color: Theme.ink4
            }
            Text {
                // Uses natural text width when there's room, shrinks only when parent gets narrow
                width: Math.min(implicitWidth, parent.parent.width - Theme.s(32))
                horizontalAlignment: Text.AlignHCenter
                text: "Ask about code. Attach a file to discuss it. Chats are saved separately from General Chat."
                color: Theme.ink4
                font.pixelSize: Theme.s(12)
                wrapMode: Text.Wrap
            }
        }
    }

    // ----- Saved code chats -----
    Popup {
        id: codePopup
        function openList() {
            card.chat.refreshHistory()
            open()
        }
        anchors.centerIn: Overlay.overlay
        width: Theme.s(520)
        height: Math.min(Theme.s(460), card.height - Theme.s(60))
        modal: true
        focus: true
        padding: Theme.s(18)
        Overlay.modal: Rectangle { color: "#73000000" }
        background: Rectangle {
            radius: Theme.s(16)
            color: Theme.popup
            border.width: 1
            border.color: Theme.panelLine
        }
        contentItem: ColumnLayout {
            spacing: Theme.s(10)
            RowLayout {
                Layout.fillWidth: true
                spacing: Theme.s(8)
                Icon { name: "history"; size: 22; color: Theme.accent }
                Text {
                    Layout.fillWidth: true
                    text: "Saved code chats"
                    color: Theme.ink
                    font.pixelSize: Theme.s(16)
                    font.weight: Font.DemiBold
                }
                GlassButton {
                    text: "Close"
                    onClicked: codePopup.close()
                }
            }
            Item {
                Layout.fillWidth: true
                Layout.fillHeight: true
                ListView {
                    id: codeHistoryList
                    anchors.fill: parent
                    clip: true
                    spacing: Theme.s(6)
                    boundsBehavior: Flickable.StopAtBounds
                    model: card.chat.chatHistory
                    ScrollBar.vertical: GlassScrollBar {}
                    delegate: Rectangle {
                        width: ListView.view.width - Theme.s(10)
                        height: Theme.s(54)
                        radius: Theme.s(10)
                        color: Theme.row
                        border.width: 1
                        border.color: modelData.id === card.chat.chatId ? Theme.accent : Theme.panelLine
                        MouseArea {
                            anchors.fill: parent
                            cursorShape: Qt.PointingHandCursor
                            onClicked: {
                                card.chat.loadChat(modelData.id)
                                codePopup.close()
                            }
                        }
                        RowLayout {
                            anchors.fill: parent
                            anchors.leftMargin: Theme.s(12)
                            anchors.rightMargin: Theme.s(6)
                            spacing: Theme.s(8)
                            Column {
                                Layout.fillWidth: true
                                Layout.alignment: Qt.AlignVCenter
                                spacing: Theme.s(2)
                                Text {
                                    width: parent.width
                                    text: modelData.title
                                    color: Theme.ink
                                    font.pixelSize: Theme.s(13)
                                    font.weight: Font.DemiBold
                                    elide: Text.ElideRight
                                }
                                Text {
                                    width: parent.width
                                    text: modelData.updated.replace("T", " ") + "  ·  " + modelData.count + " Q&A"
                                    color: Theme.ink3
                                    font.pixelSize: Theme.s(11)
                                    elide: Text.ElideRight
                                }
                            }
                            IconButton {
                                implicitWidth: Theme.s(30)
                                implicitHeight: Theme.s(30)
                                icon: "delete_outline"
                                size: 16
                                onClicked: card.chat.deleteChat(modelData.id)
                            }
                        }
                    }
                }
                Text {
                    visible: codeHistoryList.count === 0
                    anchors.centerIn: parent
                    text: "No saved code chats yet."
                    color: Theme.ink4
                    font.pixelSize: Theme.s(12)
                }
            }
        }
    }
}
