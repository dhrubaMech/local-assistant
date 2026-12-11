pragma Singleton
import QtQuick

// Colours, type and sizes for the dashboard. Surfaces are translucent so the
// (blurred) desktop behind the window shows through them. `dark` is bound to
// backend.darkMode from main.qml; every colour below follows it.
QtObject {
    id: theme
    property bool dark: true
    property real u: 1
    function s(v) { return Math.round(v * u) }
    function alpha(c, a) { return Qt.rgba(c.r, c.g, c.b, a) }

    readonly property string icons: iconLoader.name
    property FontLoader iconLoader: FontLoader { source: "../fonts/MaterialIconsRound-Regular.otf" }

    // Surfaces.
    readonly property color base: dark ? "#0A0E17" : "#EEF3FA"
    readonly property color backdrop: dark ? Qt.rgba(0.039, 0.055, 0.09, 1) : Qt.rgba(0.93, 0.95, 0.98, 1)
    readonly property real glowStrength: dark ? 1.0 : 0.55
    readonly property color bar: dark ? "#A60B1220" : "#CCFFFFFF"
    readonly property color panel: dark ? "#7A121B2C" : "#A6FFFFFF"
    readonly property color panelLine: dark ? "#1FFFFFFF" : "#260B1A33"
    readonly property color sheen: dark ? "#12FFFFFF" : "#66FFFFFF"
    readonly property color well: dark ? "#99060A14" : "#B3FFFFFF"
    readonly property color wellLine: dark ? "#17FFFFFF" : "#1F0B1A33"
    readonly property color chip: dark ? "#17FFFFFF" : "#140B1A33"
    readonly property color chipHover: dark ? "#26FFFFFF" : "#220B1A33"
    readonly property color chipPressed: dark ? "#33FFFFFF" : "#2E0B1A33"
    readonly property color row: dark ? "#0FFFFFFF" : "#80FFFFFF"
    readonly property color rowHover: dark ? "#1CFFFFFF" : "#B3FFFFFF"
    readonly property color track: dark ? "#14FFFFFF" : "#1A0B1A33"
    readonly property color thumb: dark ? "#2EFFFFFF" : "#380B1A33"
    readonly property color thumbHover: dark ? "#59FFFFFF" : "#660B1A33"
    readonly property color popup: dark ? "#F2111A2A" : "#F7FFFFFF"

    // Text.
    readonly property color ink: dark ? "#F2F5FA" : "#0E1A2B"
    readonly property color ink2: dark ? "#B9C4DD" : "#34445E"
    readonly property color ink3: dark ? "#8794B0" : "#5F6D86"
    readonly property color ink4: dark ? "#647089" : "#8A95A8"
    readonly property color accentInk: dark ? "#0A1020" : "#FFFFFF"

    // Accents (same hues as the classic dashboard; deeper in light mode for contrast on white).
    readonly property color accent: dark ? "#58D7F5" : "#0B8FB8"
    readonly property color violet: dark ? "#A66BFF" : "#7C4DFF"
    readonly property color success: dark ? "#55E6B0" : "#0E9F6E"
    readonly property color amber: dark ? "#FFD27A" : "#B7791F"
    readonly property color danger: dark ? "#FF6F91" : "#E11D48"
    readonly property color info: dark ? "#61DFD2" : "#0F9D91"
    readonly property color coral: dark ? "#FF9C83" : "#E2674A"
}
