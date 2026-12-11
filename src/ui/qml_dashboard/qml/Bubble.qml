import QtQuick
import QtQuick.Window

// The collapsed dashboard: a small round widget that stays on top of every window.
// Drag it anywhere; click it to bring the dashboard back.
Window {
    id: bubble
    signal restoreRequested()
    property bool placed: false      // true once the user has dragged it somewhere

    readonly property bool recording: backend.voiceNoteState === "recording"
        || backend.meetingState === "running" || backend.taskVoiceState === "recording"
    readonly property bool busy: backend.rephraseBusy || backend.chatBusy || backend.jiraBusy || backend.taskBusy
        || backend.voiceNoteState === "processing" || backend.meetingState === "stopping"
        || backend.taskVoiceState === "transcribing"
    readonly property color ringTone: recording ? Theme.danger : Theme.violet

    function clampToScreen() {
        x = Math.max(Screen.virtualX, Math.min(x, Screen.virtualX + Screen.width - width))
        y = Math.max(Screen.virtualY, Math.min(y, Screen.virtualY + Screen.height - height))
    }

    width: Theme.s(84)
    height: width
    visible: false
    title: "Local Assistant"
    // Tool windows have no taskbar button.
    flags: Qt.Tool | Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint
    color: "transparent"

    Item {
        anchors.fill: parent

        // Activity ring: red while recording, violet while the LLM / Whisper is working.
        Rectangle {
            id: ring
            anchors.centerIn: parent
            width: Theme.s(56)
            height: width
            radius: width / 2
            color: "transparent"
            border.width: 2
            border.color: bubble.ringTone
            visible: bubble.recording || bubble.busy
            opacity: 0
        }
        ParallelAnimation {
            running: bubble.recording || bubble.busy
            loops: Animation.Infinite
            NumberAnimation { target: ring; property: "scale"; from: 1; to: 1.45; duration: 1200; easing.type: Easing.OutCubic }
            NumberAnimation { target: ring; property: "opacity"; from: 0.9; to: 0; duration: 1200 }
        }

        // Soft drop shadow: stacked translucent discs fall away below the glass.
        Repeater {
            model: 4
            Rectangle {
                anchors.centerIn: parent
                anchors.verticalCenterOffset: Theme.s(4 + index)
                width: Theme.s(56 + index * 4)
                height: width
                radius: width / 2
                color: Qt.rgba(0, 0, 0, 0.11 - index * 0.022)
            }
        }

        // The glass sphere: tinted body, edge shading for roundness, a bright rim,
        // a glow gathering at the bottom and a curved highlight across the top.
        Item {
            id: disc
            anchors.centerIn: parent
            width: Theme.s(56)
            height: width
            scale: area.pressed ? 0.94 : area.containsMouse ? 1.05 : 1
            Behavior on scale { NumberAnimation { duration: 120 } }

            Canvas {
                id: glassFace
                anchors.fill: parent
                readonly property bool dark: Theme.dark
                onDarkChanged: requestPaint()
                onWidthChanged: requestPaint()
                onPaint: {
                    var ctx = getContext("2d")
                    var w = width
                    var h = height
                    var r = w / 2
                    ctx.reset()

                    ctx.save()
                    ctx.beginPath()
                    ctx.arc(r, r, r - 0.5, 0, Math.PI * 2)
                    ctx.clip()

                    // Translucent tinted body.
                    var body = ctx.createLinearGradient(w * 0.15, 0, w * 0.85, h)
                    body.addColorStop(0, Theme.alpha(Theme.accent, 0.78))
                    body.addColorStop(1, Theme.alpha(Theme.violet, 0.88))
                    ctx.fillStyle = body
                    ctx.fillRect(0, 0, w, h)

                    // Darker toward the edge, lit from the upper left: this is what makes it read as a sphere.
                    var shade = ctx.createRadialGradient(w * 0.4, h * 0.34, w * 0.1, r, r, r)
                    shade.addColorStop(0, "rgba(255,255,255,0.20)")
                    shade.addColorStop(0.55, "rgba(255,255,255,0)")
                    shade.addColorStop(1, "rgba(8,6,40,0.42)")
                    ctx.fillStyle = shade
                    ctx.fillRect(0, 0, w, h)

                    // Light gathering at the bottom, as if shining through the glass.
                    var glow = ctx.createRadialGradient(r, h * 1.02, 0, r, h * 1.02, h * 0.62)
                    glow.addColorStop(0, "rgba(255,255,255,0.50)")
                    glow.addColorStop(1, "rgba(255,255,255,0)")
                    ctx.fillStyle = glow
                    ctx.fillRect(0, 0, w, h)
                    ctx.restore()

                    // Curved specular highlight across the top.
                    ctx.save()
                    ctx.beginPath()
                    ctx.arc(r, r, r - 0.5, 0, Math.PI * 2)
                    ctx.clip()
                    var shine = ctx.createLinearGradient(0, h * 0.04, 0, h * 0.5)
                    shine.addColorStop(0, "rgba(255,255,255,0.85)")
                    shine.addColorStop(1, "rgba(255,255,255,0.04)")
                    ctx.fillStyle = shine
                    ctx.beginPath()
                    ctx.ellipse(w * 0.17, h * 0.05, w * 0.66, h * 0.42)
                    ctx.fill()
                    ctx.restore()

                    // Rim: bright where the light hits (top left), faint on the far side.
                    var rim = ctx.createLinearGradient(0, 0, w, h)
                    rim.addColorStop(0, "rgba(255,255,255,0.95)")
                    rim.addColorStop(0.5, "rgba(255,255,255,0.22)")
                    rim.addColorStop(1, "rgba(255,255,255,0.55)")
                    ctx.strokeStyle = rim
                    ctx.lineWidth = 1.5
                    ctx.beginPath()
                    ctx.arc(r, r, r - 0.9, 0, Math.PI * 2)
                    ctx.stroke()
                }
            }

            // Icon with a faint shadow so it floats above the glass.
            Icon {
                anchors.centerIn: parent
                anchors.verticalCenterOffset: Theme.s(2)
                name: bubble.recording ? "mic" : "auto_awesome"
                size: 28
                color: "#40000000"
            }
            Icon {
                anchors.centerIn: parent
                anchors.verticalCenterOffset: Theme.s(1)
                name: bubble.recording ? "mic" : "auto_awesome"
                size: 28
                color: "white"
            }
        }

        // Ollama status dot.
        Rectangle {
            x: disc.x + disc.width - width - Theme.s(2)
            y: disc.y + disc.height - height - Theme.s(2)
            width: Theme.s(14)
            height: width
            radius: width / 2
            border.width: 2
            border.color: Theme.popup
            color: backend.statusLevel === "online" ? Theme.success
                : backend.statusLevel === "offline" ? Theme.danger : Theme.amber
        }

        MouseArea {
            id: area
            property real pressX: 0
            property real pressY: 0
            property bool moved: false
            anchors.fill: parent
            hoverEnabled: true
            cursorShape: Qt.PointingHandCursor
            onPressed: function (m) { pressX = m.x; pressY = m.y; moved = false }
            onPositionChanged: function (m) {
                if (!pressed)
                    return
                var dx = m.x - pressX
                var dy = m.y - pressY
                if (!moved && Math.abs(dx) + Math.abs(dy) < 4)
                    return
                moved = true
                bubble.placed = true
                bubble.x += dx   // the window follows the pointer, so pressX/pressY stay valid
                bubble.y += dy
            }
            onReleased: {
                if (moved)
                    bubble.clampToScreen()
                else
                    bubble.restoreRequested()
            }
        }
    }
}
