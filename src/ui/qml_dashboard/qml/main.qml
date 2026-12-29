import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import QtQuick.Window

ApplicationWindow {
    id: window
    visible: true
    width: Theme.s(820)
    height: Math.max(Theme.s(680), Math.round(Screen.height * 0.97))
    minimumWidth: Theme.s(800)
    minimumHeight: Theme.s(600)
    title: "Local Assistant — Command Center"
    // Qt.Tool keeps the dashboard out of the taskbar; the collapsed bubble is the way back.
    flags: Qt.Tool | Qt.FramelessWindowHint
    color: backend.glassEnabled ? "transparent" : Theme.base

    // How solid the window backdrop is: lighter when the desktop behind is blurred.
    readonly property real tint: !backend.glassEnabled ? 1 : (backend.blurActive ? 0.74 : 0.9)
    property int tool: 0
    readonly property var tools: [
        { name: "Rephrase", icon: "auto_fix_high" },
        { name: "Jira", icon: "table_view" },
        { name: "Notes", icon: "keyboard_voice" },
        { name: "Live", icon: "groups" },
        { name: "Chat", icon: "forum" },
        { name: "Code", icon: "code" },
        { name: "Folder", icon: "folder_open" }
    ]
    // On the General Chat tab the chat takes the full height and System Output is hidden.
    readonly property bool chatFocus: window.tools[window.tool].name === "Chat"
        || window.tools[window.tool].name === "Code"
    // True from "Ask" until the first streamed words arrive (then the answer itself shows progress).
    readonly property bool chatWaiting: backend.chatBusy
        && (chatModel.count === 0 || chatModel.get(chatModel.count - 1).role !== "assistant")

    function log(message, level) {
        logModel.append({ message: String(message), level: level })
        if (logModel.count > 1000)
            logModel.remove(0, logModel.count - 1000)
        Qt.callLater(function () { logView.positionViewAtEnd() })
    }
    function levelColor(level) {
        switch (level) {
        case "ok": return Theme.success
        case "warn": return Theme.amber
        case "err": return Theme.danger
        case "dim": return Theme.ink3
        default: return Theme.ink2
        }
    }
    function submitTask() {
        if (taskField.text.trim() === "")
            return
        backend.addTask(taskField.text)
        taskField.text = ""
    }
    function submitChat() {
        if (chatField.text.trim() === "" || backend.chatBusy)
            return
        backend.askChat(chatField.text)
        chatField.text = ""
    }
    function copyLog() {
        var lines = []
        for (var i = 0; i < logModel.count; i++)
            lines.push(logModel.get(i).message)
        backend.copyText(lines.join("\n"))
    }

    // Minimise = collapse into the floating bubble; clicking the bubble restores the window.
    function collapse() {
        if (!bubble.placed) {
            bubble.x = window.x + window.width - bubble.width - Theme.s(24)
            bubble.y = window.y + Theme.s(24)
        }
        bubble.clampToScreen()
        bubble.show()
        window.hide()
    }
    function expand() {
        bubble.hide()
        window.showNormal()
        window.raise()
        window.requestActivate()
    }

    Bubble {
        id: bubble
        transientParent: null   // declared inside the window, but must not hide with it
        onRestoreRequested: window.expand()
    }

    Component.onCompleted: {
        x = Screen.virtualX + Screen.width - width
        y = Screen.virtualY
        log("Workspace ready.", "dim")
        if (backend.startCollapsed)
            collapse()
    }

    // A shortcut set to "Run: Minimized" starts the window minimised, and with no taskbar button it
    // would be unreachable: bring it back to a normal window (unless we deliberately start as the bubble).
    Timer {
        interval: 400
        running: !backend.startCollapsed
        onTriggered: {
            if (window.visibility === Window.Minimized || !window.visible)
                window.expand()
        }
    }

    ListModel { id: logModel }
    ListModel { id: chatModel }

    Connections {
        target: backend
        function onLogAdded(message, level) { window.log(message, level) }
        function onRephraseDone(text) { rephraseOutput.text = text }
        function onChatMessage(sender, role, body) {
            chatModel.append({ sender: sender, role: role, body: body })
            Qt.callLater(function () { chatView.positionViewAtEnd() })
        }
        function onChatAppend(text) {
            if (chatModel.count === 0)
                return
            var last = chatModel.count - 1
            chatModel.setProperty(last, "body", chatModel.get(last).body + text)
            Qt.callLater(function () { chatView.positionViewAtEnd() })
        }
        function onChatReplaceLast(text) {
            if (chatModel.count === 0)
                return
            chatModel.setProperty(chatModel.count - 1, "body", text)
            Qt.callLater(function () { chatView.positionViewAtEnd() })
        }
        function onChatCleared() { chatModel.clear() }
        function onNotice(title, message) { toast.show(title, message) }
    }

    // ----- backdrop: tinted glass with soft colour glows -----
    Rectangle {
        anchors.fill: parent
        color: Qt.rgba(Theme.backdrop.r, Theme.backdrop.g, Theme.backdrop.b, window.tint)
        border.width: 1
        border.color: Theme.panelLine
    }
    Binding { target: Theme; property: "dark"; value: backend.darkMode }

    Canvas {
        anchors.fill: parent
        readonly property bool dark: Theme.dark
        onDarkChanged: requestPaint()
        onWidthChanged: requestPaint()
        onHeightChanged: requestPaint()
        onPaint: {
            var ctx = getContext("2d")
            var w = width
            var h = height
            ctx.reset()
            function glow(cx, cy, r, rgb, a) {
                var g = ctx.createRadialGradient(cx, cy, 0, cx, cy, r)
                g.addColorStop(0, "rgba(" + rgb + "," + a + ")")
                g.addColorStop(1, "rgba(" + rgb + ",0)")
                ctx.fillStyle = g
                ctx.fillRect(0, 0, w, h)
            }
            var k = Theme.glowStrength
            glow(w * 0.05, h * 0.22, w * 0.6, "88,215,245", 0.10 * k)
            glow(w * 0.98, h * 0.88, w * 0.65, "166,107,255", 0.13 * k)
            glow(w * 0.62, 0, w * 0.38, "91,140,255", 0.08 * k)
        }
    }

    ColumnLayout {
        anchors.fill: parent
        anchors.margins: 1
        spacing: 0

        // ----- 1. Header: title, Ollama status, window controls -----
        Rectangle {
            Layout.fillWidth: true
            Layout.preferredHeight: Theme.s(58)
            color: Theme.bar

            Rectangle {
                anchors.left: parent.left
                anchors.right: parent.right
                anchors.bottom: parent.bottom
                height: 1
                color: Theme.panelLine
            }
            MouseArea {
                anchors.fill: parent
                onPressed: window.startSystemMove()
            }
            Row {
                anchors.left: parent.left
                anchors.leftMargin: Theme.s(20)
                anchors.verticalCenter: parent.verticalCenter
                spacing: Theme.s(10)
                Icon {
                    anchors.verticalCenter: parent.verticalCenter
                    name: "auto_awesome"
                    size: 22
                    color: Theme.accent
                }
                Text {
                    anchors.verticalCenter: parent.verticalCenter
                    text: "LOCAL ASSISTANT"
                    color: Theme.ink
                    font.pixelSize: Theme.s(16)
                    font.weight: Font.Bold
                    font.letterSpacing: Theme.s(0.6)
                }
                Text {
                    anchors.verticalCenter: parent.verticalCenter
                    text: "// COMMAND CENTER"
                    color: Theme.ink3
                    font.pixelSize: Theme.s(13)
                    font.letterSpacing: Theme.s(1)
                }
            }
            Row {
                anchors.right: parent.right
                anchors.rightMargin: Theme.s(12)
                anchors.verticalCenter: parent.verticalCenter
                spacing: Theme.s(6)

                // Light / night switch: click anywhere on the slider to flip it.
                Row {
                    anchors.verticalCenter: parent.verticalCenter
                    spacing: Theme.s(7)
                    Icon {
                        anchors.verticalCenter: parent.verticalCenter
                        name: "light_mode"
                        size: 18
                        color: Theme.dark ? Theme.ink4 : Theme.amber
                        Behavior on color { ColorAnimation { duration: 200 } }
                    }
                    Rectangle {
                        id: themeSwitch
                        anchors.verticalCenter: parent.verticalCenter
                        width: Theme.s(46)
                        height: Theme.s(24)
                        radius: height / 2
                        color: Theme.dark ? Theme.alpha(Theme.accent, 0.3) : Theme.alpha(Theme.amber, 0.35)
                        border.width: 1
                        border.color: Theme.dark ? Theme.alpha(Theme.accent, 0.6) : Theme.alpha(Theme.amber, 0.7)
                        Behavior on color { ColorAnimation { duration: 200 } }
                        Rectangle {
                            width: Theme.s(18)
                            height: width
                            radius: width / 2
                            y: (parent.height - height) / 2
                            x: Theme.dark ? parent.width - width - Theme.s(3) : Theme.s(3)
                            color: Theme.dark ? Theme.accent : Theme.amber
                            Behavior on x { NumberAnimation { duration: 180; easing.type: Easing.OutCubic } }
                            Behavior on color { ColorAnimation { duration: 200 } }
                        }
                        MouseArea {
                            anchors.fill: parent
                            anchors.margins: -Theme.s(4)
                            cursorShape: Qt.PointingHandCursor
                            onClicked: backend.setDarkMode(!backend.darkMode)
                        }
                    }
                    Icon {
                        anchors.verticalCenter: parent.verticalCenter
                        name: "dark_mode"
                        size: 18
                        color: Theme.dark ? Theme.accent : Theme.ink4
                        Behavior on color { ColorAnimation { duration: 200 } }
                    }
                }
                Item { width: Theme.s(6); height: 1 }

                Rectangle {
                    id: statusPill
                    readonly property color tone: backend.statusLevel === "online" ? Theme.success
                        : backend.statusLevel === "offline" ? Theme.danger : Theme.amber
                    anchors.verticalCenter: parent.verticalCenter
                    height: Theme.s(32)
                    width: statusRow.implicitWidth + Theme.s(26)
                    radius: height / 2
                    color: Theme.alpha(tone, statusArea.containsMouse ? 0.2 : 0.1)
                    border.width: 1
                    border.color: Theme.alpha(tone, 0.4)
                    Behavior on color { ColorAnimation { duration: 160 } }
                    Row {
                        id: statusRow
                        anchors.centerIn: parent
                        spacing: Theme.s(8)
                        Rectangle {
                            anchors.verticalCenter: parent.verticalCenter
                            width: Theme.s(9)
                            height: width
                            radius: width / 2
                            color: statusPill.tone
                            SequentialAnimation on opacity {
                                running: backend.statusLevel === "checking"
                                loops: Animation.Infinite
                                alwaysRunToEnd: true
                                NumberAnimation { to: 0.25; duration: 420 }
                                NumberAnimation { to: 1; duration: 420 }
                            }
                        }
                        Text {
                            anchors.verticalCenter: parent.verticalCenter
                            text: backend.statusText
                            color: statusPill.tone
                            font.pixelSize: Theme.s(13)
                            font.weight: Font.DemiBold
                        }
                    }
                    MouseArea {
                        id: statusArea
                        anchors.fill: parent
                        hoverEnabled: true
                        cursorShape: Qt.PointingHandCursor
                        onClicked: backend.checkOllama()
                    }
                }
                Item { width: Theme.s(6); height: 1 }
                IconButton {
                    anchors.verticalCenter: parent.verticalCenter
                    implicitWidth: Theme.s(38)
                    implicitHeight: Theme.s(34)
                    icon: "remove"
                    size: 20
                    onClicked: window.collapse()
                }
                IconButton {
                    anchors.verticalCenter: parent.verticalCenter
                    implicitWidth: Theme.s(38)
                    implicitHeight: Theme.s(34)
                    icon: "close"
                    size: 20
                    hoverFill: Theme.alpha(Theme.danger, 0.35)
                    onClicked: Qt.quit()
                }
            }
        }

        // ----- 2. Model settings -----
        RowLayout {
            Layout.fillWidth: true
            // Same margins and spacing as the meter row below, so the four columns line up with CPU / RAM / GPU / NPU.
            Layout.leftMargin: Theme.s(16)
            Layout.rightMargin: Theme.s(16)
            Layout.topMargin: Theme.s(10)
            spacing: Theme.s(9)

            RowLayout {
                Layout.fillWidth: true
                Layout.preferredWidth: 1
                Layout.horizontalStretchFactor: 15   // combos get more room than the buttons
                spacing: Theme.s(8)
                Text {
                    text: "LLM:"
                    color: Theme.ink3
                    font.pixelSize: Theme.s(13)
                    font.weight: Font.DemiBold
                }
                GlassCombo {
                    Layout.fillWidth: true
                    Layout.minimumWidth: 0
                    model: backend.llmLabels
                    currentIndex: backend.llmModels.indexOf(backend.llmModel)
                    onActivated: function (index) { backend.setLlmModel(backend.llmModels[index]) }
                }
            }
            GlassButton {
                Layout.fillWidth: true
                Layout.preferredWidth: 1
                Layout.horizontalStretchFactor: 12
                text: backend.llmRuntime
                tip: "LLM runtime: click to switch between Ollama and OpenVINO"
                frosted: true
                tint: backend.llmRuntime === "OpenVINO" ? Theme.info : Theme.ink2
                onClicked: backend.toggleLlmBackend()
            }
            GlassButton {
                Layout.fillWidth: true
                Layout.preferredWidth: 1
                Layout.horizontalStretchFactor: 8
                icon: "psychology"
                text: "Think"
                frosted: true
                tint: backend.thinkEnabled ? Theme.success : Theme.danger
                onClicked: backend.toggleThink()
            }
            GlassCombo {
                Layout.fillWidth: true
                Layout.preferredWidth: 1
                Layout.horizontalStretchFactor: 9
                Layout.minimumWidth: 0
                valueColor: Theme.info
                model: backend.llmDevices
                currentIndex: backend.llmDevices.indexOf(backend.llmDevicePref)
                onActivated: function (index) { backend.setLlmDevice(textAt(index)) }
            }
            RowLayout {
                Layout.fillWidth: true
                Layout.preferredWidth: 1
                Layout.horizontalStretchFactor: 17
                spacing: Theme.s(8)
                Text {
                    text: "Whisper:"
                    color: Theme.ink3
                    font.pixelSize: Theme.s(13)
                    font.weight: Font.DemiBold
                }
                GlassCombo {
                    Layout.fillWidth: true
                    Layout.minimumWidth: 0
                    valueColor: Theme.amber
                    model: backend.whisperModels
                    currentIndex: backend.whisperModels.indexOf(backend.whisperModel)
                    onActivated: function (index) { backend.setWhisperModel(textAt(index)) }
                }
            }
            GlassCombo {
                Layout.fillWidth: true
                Layout.preferredWidth: 1
                Layout.horizontalStretchFactor: 9
                Layout.minimumWidth: 0
                valueColor: Theme.info
                model: backend.whisperDevices
                currentIndex: backend.whisperDevices.indexOf(backend.whisperDevice)
                onActivated: function (index) { backend.setWhisperDevice(textAt(index)) }
            }
        }

        // ----- 3. Resource meters -----
        RowLayout {
            Layout.fillWidth: true
            Layout.leftMargin: Theme.s(16)
            Layout.rightMargin: Theme.s(16)
            Layout.topMargin: Theme.s(10)
            spacing: Theme.s(12)
            MetricCard {
                Layout.fillWidth: true
                Layout.preferredWidth: 1
                icon: "memory"
                label: "CPU"
                value: backend.cpu
            }
            MetricCard {
                Layout.fillWidth: true
                Layout.preferredWidth: 1
                icon: "save"
                label: "RAM"
                value: backend.ram
            }
            MetricCard {
                Layout.fillWidth: true
                Layout.preferredWidth: 1
                icon: "developer_board"
                label: "GPU"
                value: backend.gpu
                available: backend.gpuAvailable
            }
            MetricCard {
                Layout.fillWidth: true
                Layout.preferredWidth: 1
                icon: "hub"
                label: "NPU"
                value: backend.npu
                available: backend.npuAvailable
            }
        }

        // ----- 4. Workspace: To-Do on the left, tools and output on the right -----
        RowLayout {
            Layout.fillWidth: true
            Layout.fillHeight: true
            Layout.margins: Theme.s(16)
            spacing: Theme.s(16)

            Glass {
                Layout.preferredWidth: Theme.s(350)
                Layout.fillHeight: true

                ColumnLayout {
                    anchors.fill: parent
                    anchors.margins: Theme.s(14)
                    spacing: Theme.s(10)

                    RowLayout {
                        Layout.fillWidth: true
                        spacing: Theme.s(8)
                        Text {
                            text: "TO-DO TASKS"
                            color: Theme.ink
                            font.pixelSize: Theme.s(14)
                            font.weight: Font.Bold
                            font.letterSpacing: Theme.s(0.5)
                        }
                        Rectangle {
                            Layout.preferredHeight: Theme.s(22)
                            Layout.preferredWidth: pendingText.implicitWidth + Theme.s(16)
                            radius: height / 2
                            color: Theme.alpha(Theme.accent, 0.14)
                            border.width: 1
                            border.color: Theme.alpha(Theme.accent, 0.35)
                            Text {
                                id: pendingText
                                anchors.centerIn: parent
                                text: "Pending: " + backend.pendingCount
                                color: Theme.accent
                                font.pixelSize: Theme.s(12)
                                font.weight: Font.DemiBold
                            }
                        }
                        Item { Layout.fillWidth: true }
                        GlassButton {
                            implicitHeight: Theme.s(22)
                            Layout.alignment: Qt.AlignRight
                            text: backend.hideCompleted ? "Show Done" : "Hide Done"
                            fontSize: 12
                            bold: false
                            onClicked: backend.toggleHideCompleted()
                        }
                    }

                    // Date navigator: arrows move a day, the label toggles ALL DATES.
                    Rectangle {
                        Layout.fillWidth: true
                        Layout.preferredHeight: Theme.s(44)
                        radius: Theme.s(11)
                        color: Theme.row
                        border.width: 1
                        border.color: Theme.panelLine

                        IconButton {
                            id: prevDay
                            anchors.left: parent.left
                            anchors.leftMargin: Theme.s(6)
                            anchors.verticalCenter: parent.verticalCenter
                            icon: "chevron_left"
                            size: 22
                            tint: Theme.ink2
                            onClicked: backend.shiftDate(-1)
                        }
                        IconButton {
                            id: nextDay
                            anchors.right: parent.right
                            anchors.rightMargin: Theme.s(6)
                            anchors.verticalCenter: parent.verticalCenter
                            icon: "chevron_right"
                            size: 22
                            tint: Theme.ink2
                            onClicked: backend.shiftDate(1)
                        }
                        MouseArea {
                            id: dateArea
                            anchors.left: prevDay.right
                            anchors.right: nextDay.left
                            anchors.top: parent.top
                            anchors.bottom: parent.bottom
                            hoverEnabled: true
                            cursorShape: Qt.PointingHandCursor
                            onClicked: backend.toggleDateFilter()
                        }
                        Row {
                            anchors.centerIn: parent
                            spacing: Theme.s(8)
                            opacity: dateArea.containsMouse ? 0.85 : 1
                            Icon {
                                anchors.verticalCenter: parent.verticalCenter
                                name: backend.filterByDate ? "event" : "date_range"
                                size: 18
                                color: dateText.color
                            }
                            Text {
                                id: dateText
                                anchors.verticalCenter: parent.verticalCenter
                                text: backend.dateLabel
                                color: backend.filterByDate ? Theme.accent : Theme.success
                                font.pixelSize: Theme.s(15)
                                font.weight: Font.DemiBold
                            }
                        }
                    }

                    // Quick add: type or dictate a task; the LLM extracts deadlines.
                    RowLayout {
                        Layout.fillWidth: true
                        spacing: Theme.s(6)
                        GlassInput {
                            id: taskField
                            Layout.fillWidth: true
                            enabled: !backend.taskBusy && backend.taskVoiceState === "idle"
                            placeholderText: backend.taskVoiceState === "recording" ? "Listening… click the mic to stop"
                                : backend.taskVoiceState === "transcribing" ? "Transcribing…"
                                : backend.taskBusy ? "Adding task…" : "Type your task here . . ."
                            onAccepted: window.submitTask()
                        }
                        GlassButton {
                            readonly property bool recording: backend.taskVoiceState === "recording"
                            implicitWidth: Theme.s(38)
                            implicitHeight: Theme.s(38)
                            icon: recording ? "stop" : backend.taskVoiceState === "transcribing" ? "hourglass_empty" : "mic"
                            iconSize: 20
                            filled: recording
                            tint: Theme.danger
                            textColor: recording ? "white" : Theme.ink2
                            enabled: backend.taskVoiceState !== "transcribing" && !backend.taskBusy
                            onClicked: backend.toggleTaskRecording()
                        }
                        GlassButton {
                            implicitWidth: Theme.s(38)
                            implicitHeight: Theme.s(38)
                            icon: "add"
                            iconSize: 22
                            filled: true
                            tint: Theme.accent
                            enabled: taskField.enabled
                            onClicked: window.submitTask()
                        }
                    }

                    Item {
                        Layout.fillWidth: true
                        Layout.fillHeight: true

                        ListView {
                            id: todoList
                            anchors.fill: parent
                            clip: true
                            spacing: Theme.s(8)
                            boundsBehavior: Flickable.StopAtBounds
                            model: backend.todos
                            ScrollBar.vertical: GlassScrollBar {}
                            delegate: TodoItem {
                                // Full width so the card edges line up with the date bar and the + button;
                                // only make room for the scrollbar when the list actually scrolls.
                                width: todoList.width - (todoList.contentHeight > todoList.height ? Theme.s(10) : 0)
                                title: modelData.title
                                done: modelData.done
                                due: modelData.due
                                createdAt: modelData.createdAt
                                onToggled: backend.toggleTask(modelData.id)
                                onEditRequested: editPopup.openFor(modelData.id, modelData.title)
                                onDeleteRequested: deletePopup.openFor(modelData.id, modelData.title)
                            }
                        }
                        Column {
                            visible: todoList.count === 0
                            anchors.horizontalCenter: parent.horizontalCenter
                            y: Theme.s(36)
                            spacing: Theme.s(8)
                            Icon {
                                anchors.horizontalCenter: parent.horizontalCenter
                                name: "playlist_add_check"
                                size: 40
                                color: Theme.ink4
                            }
                            Text {
                                anchors.horizontalCenter: parent.horizontalCenter
                                text: "No tasks yet"
                                color: Theme.ink3
                                font.pixelSize: Theme.s(14)
                            }
                            Text {
                                anchors.horizontalCenter: parent.horizontalCenter
                                text: "Type a task above or use the mic"
                                color: Theme.ink4
                                font.pixelSize: Theme.s(12)
                            }
                        }
                    }
                }
            }

            ColumnLayout {
                id: rightColumn
                Layout.fillWidth: true
                Layout.fillHeight: true
                spacing: Theme.s(12)

                RowLayout {
                    id: tabs
                    Layout.fillWidth: true
                    spacing: Theme.s(8)
                    Repeater {
                        model: window.tools
                        GlassButton {
                            readonly property bool current: window.tool === index
                            Layout.fillWidth: current
                            Layout.preferredWidth: current ? -1 : Theme.s(44)
                            implicitHeight: Theme.s(40)
                            icon: modelData.icon
                            text: current ? modelData.name : ""
                            tip: current ? "" : modelData.name
                            fontSize: 14
                            filled: current
                            tint: Theme.violet
                            textColor: current ? "white" : Theme.ink3
                            onClicked: window.tool = index
                        }
                    }
                }

                Glass {
                    id: toolPanel
                    Layout.fillWidth: true
                    Layout.fillHeight: window.chatFocus
                    Layout.preferredHeight: Math.max(Theme.s(300), (rightColumn.height - tabs.height - rightColumn.spacing * 2) * 0.55)

                    StackLayout {
                        anchors.fill: parent
                        anchors.margins: Theme.s(14)
                        currentIndex: window.tool

                        // Rephraser
                        ColumnLayout {
                            spacing: Theme.s(10)
                            RowLayout {
                                Layout.fillWidth: true
                                spacing: Theme.s(10)
                                Text {
                                    text: "Tone"
                                    color: Theme.ink2
                                    font.pixelSize: Theme.s(13)
                                }
                                GlassCombo {
                                    id: toneCombo
                                    Layout.preferredWidth: Theme.s(170)
                                    fontSize: 12
                                    model: backend.tones
                                    // Set once: a binding here would snap back to "professional" whenever it re-evaluates.
                                    Component.onCompleted: currentIndex = Math.max(0, backend.tones.indexOf("professional"))
                                }
                                Item { Layout.fillWidth: true }
                                GlassButton {
                                    filled: true
                                    tint: Theme.violet
                                    icon: backend.rephraseBusy ? "hourglass_empty" : "auto_awesome"
                                    text: backend.rephraseBusy ? "Rephrasing…" : "Rephrase"
                                    enabled: !backend.rephraseBusy
                                    onClicked: {
                                        if (rephraseInput.text.trim() === "")
                                            return
                                        rephraseOutput.text = ""
                                        backend.rephrase(rephraseInput.text, toneCombo.currentText)
                                    }
                                }
                            }
                            GlassTextArea {
                                id: rephraseInput
                                Layout.fillWidth: true
                                Layout.preferredHeight: Theme.s(110)
                                placeholderText: "Type or paste the text you want to rephrase…"
                            }
                            Item {
                                Layout.fillWidth: true
                                Layout.fillHeight: true
                                GlassTextArea {
                                    id: rephraseOutput
                                    anchors.fill: parent
                                    readOnly: true
                                    textColor: Theme.success
                                    placeholderText: "The rephrased text appears here."
                                }
                                IconButton {
                                    anchors.top: parent.top
                                    anchors.right: parent.right
                                    anchors.margins: Theme.s(8)
                                    visible: rephraseOutput.text !== ""
                                    icon: "content_copy"
                                    size: 16
                                    onClicked: backend.copyText(rephraseOutput.text)
                                }
                            }
                        }

                        // Excel -> Jira
                        ToolPage {
                            icon: "table_view"
                            tone: Theme.success
                            title: "Excel / CSV → Jira tickets"
                            hint: "Pick a .xlsx, .xls or .csv task sheet. Each row becomes a Jira ticket with a summary, description and priority, saved as CSV in data/jira_exports."
                            actionIcon: backend.jiraBusy ? "hourglass_empty" : "upload_file"
                            actionText: backend.jiraBusy ? "Generating tickets…" : "Select File & Generate Jira"
                            busy: backend.jiraBusy
                            pulsing: backend.jiraBusy
                            onTriggered: backend.runExcelToJira()
                        }

                        // Voice notes
                        ToolPage {
                            readonly property bool recording: backend.voiceNoteState === "recording"
                            readonly property bool processing: backend.voiceNoteState === "processing"
                            icon: "keyboard_voice"
                            tone: Theme.amber
                            title: recording ? "Recording… speak now" : processing ? "Structuring your note…" : "Voice Notes"
                            hint: "Dictate a note. Whisper transcribes it locally, the LLM turns it into a Markdown note in data/notes, and any action items go to your To-Do list."
                            actionTint: recording ? Theme.danger : Theme.amber
                            actionIcon: recording ? "stop" : processing ? "hourglass_empty" : "fiber_manual_record"
                            actionText: recording ? "Stop Recording" : processing ? "Processing…" : "Record Voice Note"
                            busy: processing
                            pulsing: recording || processing
                            onTriggered: backend.toggleVoiceNote()
                        }

                        // Live meeting
                        ToolPage {
                            id: meetingPage
                            readonly property bool running: backend.meetingState === "running"
                            readonly property bool stopping: backend.meetingState === "stopping"
                            property bool addTodos: true
                            property bool lecture: false   // study notes from system audio instead of meeting minutes
                            hintLines: 2
                            contentSpacing: Theme.s(6)   // gap below the controls, above the button
                            extrasGap: Theme.s(6)        // gap between the hint text and the file name field
                            icon: lecture ? "school" : "groups"
                            tone: Theme.coral
                            title: lecture
                                ? (running ? "Capturing the lecture…" : stopping ? "Writing the notes…" : "Lecture Notes")
                                : (running ? "Capturing the meeting…" : stopping ? "Generating minutes…" : "Live Meeting Minutes")
                            hint: lecture ? "Capture a lecture or video playing on this PC and get study notes"
                                          : "Capture a live call and get Minutes of Meeting"
                            actionTint: running ? Theme.danger : Theme.coral
                            actionIcon: running ? "stop" : stopping ? "hourglass_empty" : "play_arrow"
                            actionText: lecture
                                ? (running ? "Stop & Write Notes" : stopping ? "Writing Notes…" : "Start Lecture")
                                : (running ? "Stop & Generate MoM" : stopping ? "Generating MoM…" : "Start Live Meeting")
                            busy: stopping
                            pulsing: (running && !backend.meetingPaused) || stopping
                            onTriggered: backend.toggleMeeting(meetingPage.addTodos, meetingName.text, meetingPage.lecture)

                            // Options apply when the meeting starts; locked while one is in progress.
                            // While capturing, the options are locked, so this row gives way to Pause and Mute.
                            RowLayout {
                                width: parent.width
                                spacing: Theme.s(10)
                                visible: meetingPage.running
                                GlassButton {
                                    Layout.fillWidth: true
                                    pill: true
                                    filled: backend.meetingPaused
                                    tint: Theme.coral
                                    icon: backend.meetingPaused ? "play_arrow" : "pause"
                                    text: backend.meetingPaused ? "Resume" : "Pause"
                                    tip: "Stop recording for a while; nothing is captured until you resume"
                                    onClicked: backend.toggleMeetingPause()
                                }
                                GlassButton {
                                    Layout.fillWidth: true
                                    pill: true
                                    filled: backend.meetingMuted
                                    tint: Theme.danger
                                    icon: backend.meetingMuted ? "mic_off" : "mic"
                                    text: backend.meetingMuted ? "Unmute" : "Mute"
                                    tip: "Mute your microphone; the speakers are still captured"
                                    onClicked: backend.toggleMeetingMute()
                                }
                            }
                            RowLayout {
                                width: parent.width
                                spacing: Theme.s(14)
                                visible: !meetingPage.running
                                GlassInput {
                                    id: meetingName
                                    Layout.fillWidth: true
                                    Layout.minimumWidth: 0
                                    enabled: backend.meetingState === "idle"
                                    placeholderText: "File name (optional)"
                                }
                                CheckOption {
                                    Layout.alignment: Qt.AlignVCenter
                                    text: "To-Do?"
                                    // Lecture notes have no action items, so the option is off while Lecture is on.
                                    checked: meetingPage.addTodos && !meetingPage.lecture
                                    enabled: backend.meetingState === "idle" && !meetingPage.lecture
                                    onClicked: meetingPage.addTodos = !meetingPage.addTodos
                                }
                                CheckOption {
                                    Layout.alignment: Qt.AlignVCenter
                                    text: "Lecture"
                                    checked: meetingPage.lecture
                                    enabled: backend.meetingState === "idle"
                                    onClicked: meetingPage.lecture = !meetingPage.lecture
                                }
                            }
                        }

                        // General chat
                        ColumnLayout {
                            spacing: Theme.s(10)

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
                                    Icon {
                                        name: "attach_file"
                                        size: 16
                                        color: backend.chatContext !== "" ? Theme.success : Theme.ink4
                                    }
                                    Text {
                                        Layout.fillWidth: true
                                        text: "Context: " + (backend.chatContext !== "" ? backend.chatContext : "None")
                                        color: backend.chatContext !== "" ? Theme.success : Theme.ink3
                                        font.pixelSize: Theme.s(12)
                                        font.weight: Font.DemiBold
                                        elide: Text.ElideRight
                                    }
                                    IconButton {
                                        visible: backend.chatContext !== ""
                                        implicitWidth: Theme.s(26)
                                        implicitHeight: Theme.s(26)
                                        icon: "close"
                                        size: 15
                                        tip: "Remove context"
                                        onClicked: backend.clearChatContext()
                                    }
                                    GlassButton {
                                        implicitHeight: Theme.s(30)
                                        icon: "attach_file"
                                        tip: "Attach file"
                                        iconSize: 16
                                        onClicked: backend.attachChatFile()
                                    }
                                    GlassButton {
                                        implicitHeight: Theme.s(30)
                                        icon: "content_paste"
                                        tip: "Use clipboard"
                                        iconSize: 16
                                        onClicked: backend.attachClipboard()
                                    }
                                    GlassButton {
                                        implicitHeight: Theme.s(30)
                                        text: "New Chat"
                                        icon: "add_comment"
                                        tip: "Start a new chat with no context"
                                        fontSize: 12
                                        iconSize: 15
                                        enabled: !backend.chatBusy
                                        onClicked: backend.clearChat()
                                    }
                                    GlassButton {
                                        implicitHeight: Theme.s(30)
                                        text: "History"
                                        icon: "history"
                                        tip: "Open a saved chat"
                                        fontSize: 12
                                        iconSize: 15
                                        onClicked: historyPopup.openList()
                                    }
                                }
                            }

                            RowLayout {
                                Layout.fillWidth: true
                                spacing: Theme.s(8)
                                GlassInput {
                                    id: chatField
                                    Layout.fillWidth: true
                                    implicitHeight: Theme.s(40)
                                    enabled: !backend.chatBusy
                                    placeholderText: "Ask a question or describe what you need..."
                                    onAccepted: window.submitChat()
                                }
                                GlassButton {
                                    implicitHeight: Theme.s(40)
                                    filled: true
                                    tint: Theme.violet
                                    icon: backend.chatBusy ? "hourglass_empty" : "send"
                                    text: backend.chatBusy ? "Thinking…" : "Ask"
                                    enabled: !backend.chatBusy
                                    onClicked: window.submitChat()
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
                                    id: chatView
                                    anchors.fill: parent
                                    anchors.margins: Theme.s(12)
                                    clip: true
                                    spacing: Theme.s(12)
                                    boundsBehavior: Flickable.StopAtBounds
                                    model: chatModel
                                    ScrollBar.vertical: GlassScrollBar {}
                                    delegate: Item {
                                        width: ListView.view.width - Theme.s(12)
                                        height: bubble.implicitHeight
                                        Column {
                                            id: bubble
                                            width: parent.width - Theme.s(30)
                                            spacing: Theme.s(3)
                                            Text {
                                                text: model.sender
                                                color: model.role === "user" ? Theme.accent
                                                    : model.role === "error" ? Theme.danger : Theme.success
                                                font.pixelSize: Theme.s(12)
                                                font.weight: Font.Bold
                                            }
                                            TextEdit {
                                                width: parent.width
                                                text: model.body
                                                readOnly: true
                                                selectByMouse: true
                                                wrapMode: TextEdit.Wrap
                                                color: model.role === "error" ? Theme.danger : Theme.ink
                                                selectionColor: Theme.alpha(Theme.accent, 0.35)
                                                selectedTextColor: Theme.ink
                                                font.pixelSize: Theme.s(13)
                                            }
                                        }
                                        IconButton {
                                            anchors.right: parent.right
                                            anchors.top: parent.top
                                            visible: model.role === "assistant"
                                            implicitWidth: Theme.s(26)
                                            implicitHeight: Theme.s(26)
                                            icon: "content_copy"
                                            size: 14
                                            onClicked: backend.copyText(model.body)
                                        }
                                    }
                                    footer: Item {
                                        width: chatView.width
                                        height: window.chatWaiting ? Theme.s(30) : 0
                                        Text {
                                            visible: window.chatWaiting
                                            anchors.bottom: parent.bottom
                                            text: "Assistant is thinking…"
                                            color: Theme.ink3
                                            font.pixelSize: Theme.s(12)
                                            font.italic: true
                                            SequentialAnimation on opacity {
                                                running: window.chatWaiting
                                                loops: Animation.Infinite
                                                NumberAnimation { to: 0.35; duration: 600 }
                                                NumberAnimation { to: 1; duration: 600 }
                                            }
                                        }
                                    }
                                }
                                Column {
                                    visible: chatModel.count === 0 && !backend.chatBusy
                                    anchors.centerIn: parent
                                    spacing: Theme.s(8)
                                    Icon {
                                        anchors.horizontalCenter: parent.horizontalCenter
                                        name: "forum"
                                        size: 34
                                        color: Theme.ink4
                                    }
                                    Text {
                                        anchors.horizontalCenter: parent.horizontalCenter
                                        text: "Ask anything. Attach a file or clipboard text for context."
                                        color: Theme.ink4
                                        font.pixelSize: Theme.s(12)
                                    }
                                }
                            }
                        }

                        // Code chat (separate from General Chat)
                        CodeChatCard {
                            chat: codeChat
                        }

                        // Data folder
                        ToolPage {
                            icon: "folder_open"
                            tone: Theme.info
                            title: "Data Folder"
                            hint: "Open the local data folder with your voice notes, meeting minutes, Jira exports and to-do files."
                            actionIcon: "folder_open"
                            actionText: "Open Data Folder"
                            onTriggered: backend.openDataFolder()
                        }
                    }
                }

                // System output (hidden on the General Chat tab so the chat can use the whole column)
                Glass {
                    visible: !window.chatFocus
                    Layout.fillWidth: true
                    Layout.fillHeight: true
                    Layout.minimumHeight: Theme.s(150)

                    ColumnLayout {
                        anchors.fill: parent
                        anchors.margins: Theme.s(12)
                        spacing: Theme.s(8)

                        RowLayout {
                            Layout.fillWidth: true
                            spacing: Theme.s(8)
                            Icon {
                                name: "dvr"
                                size: 18
                                color: Theme.accent
                            }
                            Text {
                                text: "SYSTEM OUTPUT"
                                color: Theme.ink
                                font.pixelSize: Theme.s(13)
                                font.weight: Font.Bold
                                font.letterSpacing: Theme.s(0.5)
                            }
                            Item { Layout.fillWidth: true }
                            GlassButton {
                                implicitHeight: Theme.s(28)
                                text: "Copy"
                                icon: "content_copy"
                                fontSize: 12
                                iconSize: 14
                                bold: false
                                onClicked: window.copyLog()
                            }
                            GlassButton {
                                implicitHeight: Theme.s(28)
                                text: "Clear"
                                fontSize: 12
                                bold: false
                                onClicked: logModel.clear()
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
                                id: logView
                                anchors.fill: parent
                                anchors.margins: Theme.s(10)
                                clip: true
                                spacing: Theme.s(3)
                                boundsBehavior: Flickable.StopAtBounds
                                model: logModel
                                ScrollBar.vertical: GlassScrollBar {}
                                delegate: Text {
                                    width: ListView.view.width - Theme.s(12)
                                    text: model.message
                                    color: window.levelColor(model.level)
                                    wrapMode: Text.Wrap
                                    font.pixelSize: Theme.s(13)
                                }
                            }
                        }
                    }
                }
            }
        }
    }

    // ----- Saved chats -----
    Popup {
        id: historyPopup
        function openList() {
            backend.refreshChatHistory()
            open()
        }
        anchors.centerIn: Overlay.overlay
        width: Theme.s(520)
        height: Math.min(Theme.s(460), window.height - Theme.s(60))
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
                Icon {
                    name: "history"
                    size: 22
                    color: Theme.accent
                }
                Text {
                    Layout.fillWidth: true
                    text: "Saved chats"
                    color: Theme.ink
                    font.pixelSize: Theme.s(16)
                    font.weight: Font.DemiBold
                }
                GlassButton {
                    text: "Close"
                    onClicked: historyPopup.close()
                }
            }
            Text {
                Layout.fillWidth: true
                text: "Open a chat to continue it. The assistant remembers its last few turns."
                color: Theme.ink3
                font.pixelSize: Theme.s(12)
                wrapMode: Text.Wrap
            }
            Item {
                Layout.fillWidth: true
                Layout.fillHeight: true
                ListView {
                    id: historyList
                    anchors.fill: parent
                    clip: true
                    spacing: Theme.s(6)
                    boundsBehavior: Flickable.StopAtBounds
                    model: backend.chatHistory
                    ScrollBar.vertical: GlassScrollBar {}
                    delegate: Rectangle {
                        width: ListView.view.width - Theme.s(10)
                        height: Theme.s(54)
                        radius: Theme.s(10)
                        color: Theme.row
                        border.width: 1
                        border.color: modelData.id === backend.chatId ? Theme.accent : Theme.panelLine
                        MouseArea {
                            anchors.fill: parent
                            cursorShape: Qt.PointingHandCursor
                            onClicked: {
                                backend.loadChat(modelData.id)
                                historyPopup.close()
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
                                          + (modelData.model !== "" ? "  ·  " + backend.modelLabel(modelData.model) : "")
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
                                onClicked: backend.deleteChat(modelData.id)
                            }
                        }
                    }
                }
                Text {
                    visible: historyList.count === 0
                    anchors.centerIn: parent
                    text: "No saved chats yet. Chats are saved automatically after each answer."
                    color: Theme.ink4
                    font.pixelSize: Theme.s(12)
                }
            }
        }
    }

    // ----- Edit / delete dialogs -----
    Popup {
        id: editPopup
        property string taskId
        function openFor(key, title) {
            taskId = key
            editField.text = title
            open()
        }
        function save() {
            backend.editTask(taskId, editField.text)
            close()
        }
        anchors.centerIn: Overlay.overlay
        width: Theme.s(440)
        modal: true
        focus: true
        padding: Theme.s(20)
        onOpened: {
            editField.forceActiveFocus()
            editField.selectAll()
        }
        Overlay.modal: Rectangle { color: "#73000000" }
        background: Rectangle {
            radius: Theme.s(16)
            color: Theme.popup
            border.width: 1
            border.color: Theme.panelLine
        }
        contentItem: ColumnLayout {
            spacing: Theme.s(14)
            Text {
                text: "Edit task"
                color: Theme.ink
                font.pixelSize: Theme.s(16)
                font.weight: Font.DemiBold
            }
            GlassInput {
                id: editField
                Layout.fillWidth: true
                onAccepted: editPopup.save()
            }
            RowLayout {
                Layout.fillWidth: true
                spacing: Theme.s(8)
                Item { Layout.fillWidth: true }
                GlassButton {
                    text: "Cancel"
                    onClicked: editPopup.close()
                }
                GlassButton {
                    text: "Save"
                    icon: "check"
                    filled: true
                    tint: Theme.accent
                    onClicked: editPopup.save()
                }
            }
        }
    }

    Popup {
        id: deletePopup
        property string taskId
        property string taskTitle
        function openFor(key, title) {
            taskId = key
            taskTitle = title
            open()
        }
        anchors.centerIn: Overlay.overlay
        width: Theme.s(420)
        modal: true
        focus: true
        padding: Theme.s(20)
        Overlay.modal: Rectangle { color: "#73000000" }
        background: Rectangle {
            radius: Theme.s(16)
            color: Theme.popup
            border.width: 1
            border.color: Theme.alpha(Theme.danger, 0.35)
        }
        contentItem: ColumnLayout {
            spacing: Theme.s(12)
            RowLayout {
                spacing: Theme.s(8)
                Icon {
                    name: "delete_outline"
                    size: 22
                    color: Theme.danger
                }
                Text {
                    text: "Delete task?"
                    color: Theme.ink
                    font.pixelSize: Theme.s(16)
                    font.weight: Font.DemiBold
                }
            }
            Text {
                Layout.fillWidth: true
                text: deletePopup.taskTitle
                wrapMode: Text.Wrap
                color: Theme.ink2
                font.pixelSize: Theme.s(13)
            }
            RowLayout {
                Layout.fillWidth: true
                spacing: Theme.s(8)
                Item { Layout.fillWidth: true }
                GlassButton {
                    text: "Cancel"
                    onClicked: deletePopup.close()
                }
                GlassButton {
                    text: "Delete"
                    icon: "delete_outline"
                    filled: true
                    tint: Theme.danger
                    onClicked: {
                        backend.deleteTask(deletePopup.taskId)
                        deletePopup.close()
                    }
                }
            }
        }
    }

    // ----- Notice toast -----
    Rectangle {
        id: toast
        property string title
        property string message
        function show(t, m) {
            title = t
            message = m
            opacity = 1
            toastTimer.restart()
        }
        anchors.horizontalCenter: parent.horizontalCenter
        anchors.bottom: parent.bottom
        anchors.bottomMargin: Theme.s(28)
        width: Math.min(window.width - Theme.s(80), Theme.s(480))
        height: toastBody.implicitHeight + Theme.s(26)
        radius: Theme.s(14)
        color: Theme.popup
        border.width: 1
        border.color: Theme.alpha(Theme.success, 0.5)
        opacity: 0
        visible: opacity > 0
        Behavior on opacity { NumberAnimation { duration: 220 } }

        Row {
            id: toastBody
            anchors.left: parent.left
            anchors.leftMargin: Theme.s(16)
            anchors.verticalCenter: parent.verticalCenter
            spacing: Theme.s(12)
            Icon {
                name: "check_circle"
                size: 24
                color: Theme.success
            }
            Column {
                width: toast.width - Theme.s(70)
                spacing: Theme.s(2)
                Text {
                    text: toast.title
                    color: Theme.ink
                    font.pixelSize: Theme.s(14)
                    font.weight: Font.DemiBold
                }
                Text {
                    width: parent.width
                    text: toast.message
                    color: Theme.ink2
                    font.pixelSize: Theme.s(12)
                    wrapMode: Text.WrapAnywhere
                }
            }
        }
        Timer {
            id: toastTimer
            interval: 5000
            onTriggered: toast.opacity = 0
        }
        MouseArea {
            anchors.fill: parent
            onClicked: toast.opacity = 0
        }
    }

    // ----- Resize grips (the window has no system frame) -----
    MouseArea {
        anchors.left: parent.left
        anchors.top: parent.top
        anchors.bottom: parent.bottom
        anchors.topMargin: Theme.s(58)
        width: Theme.s(5)
        cursorShape: Qt.SizeHorCursor
        onPressed: window.startSystemResize(Qt.LeftEdge)
    }
    MouseArea {
        anchors.right: parent.right
        anchors.top: parent.top
        anchors.bottom: parent.bottom
        anchors.topMargin: Theme.s(58)
        width: Theme.s(5)
        cursorShape: Qt.SizeHorCursor
        onPressed: window.startSystemResize(Qt.RightEdge)
    }
    MouseArea {
        anchors.left: parent.left
        anchors.right: parent.right
        anchors.bottom: parent.bottom
        height: Theme.s(5)
        cursorShape: Qt.SizeVerCursor
        onPressed: window.startSystemResize(Qt.BottomEdge)
    }
    MouseArea {
        anchors.left: parent.left
        anchors.bottom: parent.bottom
        width: Theme.s(12)
        height: Theme.s(12)
        cursorShape: Qt.SizeBDiagCursor
        onPressed: window.startSystemResize(Qt.LeftEdge | Qt.BottomEdge)
    }
    MouseArea {
        anchors.right: parent.right
        anchors.bottom: parent.bottom
        width: Theme.s(12)
        height: Theme.s(12)
        cursorShape: Qt.SizeFDiagCursor
        onPressed: window.startSystemResize(Qt.RightEdge | Qt.BottomEdge)
    }
}
