# UI style guide (from the AMD cockpit)

Use this when building a new dashboard or UI, so every project looks the same. This guide is self-contained: the
tokens and components are described here, so you can rebuild them without copying any other project file.

## Stack

- **PySide6 (Qt 6.12) with QML.** Python holds the logic and state. QML draws the screens.
- Python talks to QML through a `QObject` bridge that exposes `Property`, `Slot` and `Signal` values. Complex data is
  sent as JSON strings.
- Fonts, installed on the system by name: **Ubuntu Sans** (text), **Ubuntu Sans Mono** (code), and
  **Material Icons Round** (icons, ligature names such as `lock`, `bolt`, `opacity`, `close`).
- Test layouts offscreen with the environment variable `QT_QPA_PLATFORM=offscreen`. Check that nothing leaves its panel
  at several window sizes, and that the QML loads without warnings.

## Sizing

- Design for **1848 x 1015** (1920 x 1080 minus a 72 px dock). Write every size in design units.
- A global scale `u` (default 1) and a function `s(v)` that returns `Math.round(v * u)`.
- Set the scale once from the window size in the root QML:
  `u = Qt.binding(() => Math.min(window.width / 1848, window.height / 1015))`
- Never hard-code a pixel size. Wrap every number in `s(...)`.

## Theme tokens

Keep all colours, fonts and sizes in one singleton. Never write a colour value inside a component.

**Fonts**

| Token | Value |
|---|---|
| `font` | `"Ubuntu Sans"` |
| `mono` | `"Ubuntu Sans Mono"` |
| `icons` | `"Material Icons Round"` |

**Light glass (main screens, over the scene)**

| Token | Value | Use |
|---|---|---|
| `glass` | `#EBF6F8FA` | card fill |
| `glassClear` | `#8FF5F8FA` | card fill, see-through |
| `glassHover` | `#F5FFFFFF` | hover fill |
| `glassLine` | `#B3FFFFFF` | card border |
| `ink` | `#0E1A24` | main text |
| `ink2` | `#4A5A68` | secondary text |
| `ink3` | `#8392A0` | captions |
| `well` | `#14000000` | inset or pressed areas |

**Dark bars and panels (data screens)**

| Token | Value | Use |
|---|---|---|
| `bar` | `#E60B1218` | top bar |
| `panel` | `#EB0D151D` | data panel fill |
| `panelLine` | `#1FFFFFFF` | panel border |
| `barInk` | `#F2F5F7` | main text on dark |
| `barInk2` | `#9AA7B3` | secondary text on dark |
| `barInk3` | `#66737F` | captions on dark |
| `aiCard` | `rgba(14, 22, 32, surface)` | metric card fill (`surface` is the transparency setting) |

**Accents and status**

| Token | Value | Use |
|---|---|---|
| `accent` | `#2F6BFF` | active or selected state, primary |
| `accentBright` | `#5B8CFF` | highlights |
| `accentSoft` | `#DCE6FF` | soft backgrounds |
| `cool` | `#3D8BFD` | cool data series |
| `amber` | `#F5A524` | warning |
| `green` | `#17A673` | success |
| `red` | `#E5484D` | error |

**Heat scale** (three levels plus off): `low` `#F7B955`, `medium` `#F28A30`, `high` `#E5484D`. Clicking cycles
off, low, medium, high, off.

**Person colours** (one colour per person, used everywhere they appear): driver `#5B8CFF`, front passenger `#A78BFA`,
rear left `#F472B6`, rear centre `#22D3EE`, rear right `#FBBF24`. Unknown people: `#8A9AAB`. Show the first letter
of a name in a badge in that colour.

**Transparency setting:** one number `aiSurface` from 0.08 (almost clear) to 1 (solid), default 0.62. It multiplies
the opacity of dark panels, so the person can see the scene behind.

## Type

- Title on dark: 26, weight Medium. Subtitle: 14, `barInk3`.
- Card title: 13, DemiBold, letter spacing 1.2, in the card's tone colour.
- Big number: 30 to 34, weight Light.
- Body and buttons: 14 to 17. Captions: 12 to 13.
- Labels in caps (for example "TRANSPARENCY"): letter spacing 1.2, small size.
- Long text must shrink or be cut, never spill out of its box. Use an elide to the right, and let the text shrink to
  a minimum size (about 13) before it is cut.

## Shape and motion

- Corner radius: 22 for big cards, 16 for metric cards, 18 for tiles, 12 for chips.
- Borders: 1 unit. Selected: 2 units in the accent colour.
- Shadow: blur 28, offset y 8, very low opacity.
- Colour fades: 180 ms. Panel scale or slide: 260 ms, OutCubic easing.
- Pressed: lighten the fill. Hover: `glassHover`. Clickable areas show a pointing-hand cursor.

## Components

**Glass (card or panel)**
- `dark` (bool, default false): dark data panel instead of light glass.
- `translucent` (bool, default false): light glass that lets the scene show through.
- `surface` (0 to 1, default 1): multiplies the dark panel opacity. Bind it to `aiSurface` for panels that the person
  can make see-through.
- `radius` (default 22 scaled).
- Children are placed inside the card. It draws its own shadow and 1-unit border.

**Tile (large touch button for one function)**
- `icon` (Material Icons name), `label` (text), `detail` (state line, optional).
- `active` (bool, default false): highlights the tile in `tint`.
- `tint` (colour, default `accent`).
- `clicked()` signal.
- Size 196 x 100, radius 18. If the height is under 92, the icon sits beside the text instead of above it.

**MetricCard (live number with a history chart)**
- `title`, `unit`, `detail` (strings). `tone` (colour for the title, unit and chart line).
- `value` (number), `decimals` (int, default 0).
- `history` (array of numbers, newest last).
- `maximum` (default 100): the top of the chart scale.
- `span` (default 120): how many samples the chart shows.
- Radius 16, fill `aiCard`, border in `tone` at 35% opacity. The chart is a filled area with a 2-unit line, on a
  canvas with three faint grid lines. Long histories are averaged so the line stays readable.

**Icon**
- `name` (Material Icons ligature name, for example `lock`).
- `size` (default 24). Colour default `ink`.

**Other reusable pieces:** a round icon button (for headers and bars), a numeric slider, a top status bar, and a
bottom dock with icon buttons.

## Layout rules

- Header: title at 28 from the left and 18 from the top. Actions sit on the right.
- Keep all content inside its card. Lists scroll inside the card and never grow past it.
- Use a grid of cards for data, and a single column for conversation.
- Test at 1848 x 1015, 1280 x 800 and 1920 x 1080.

## Checklist for a new screen

1. Use the theme tokens. Do not write colours or pixel sizes inline.
2. Choose light glass (main screen) or dark panel (data).
3. Wrap every size in `s()`.
4. Add an elide or shrink to every text that can grow.
5. Use the accent only for the active state.
6. Run the offscreen layout test at three window sizes.
