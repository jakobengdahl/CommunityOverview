# Theming the web UI

The web UI takes its colours, outlines, radii and typeface from design tokens:
CSS custom properties declared once in `frontend/web/src/styles/tokens.css`. A
deployment can change the accent colour without rebuilding the frontend.

## Tokens

The defaults are a dark, green-tinted palette with a coral accent. Surfaces are
flat: panels, dialogs and menus are set apart by an outline
(`--co-outline`), not by a shadow or a gradient. Names are semantic: a
stylesheet asks for the text colour on a raised surface, not for a particular
colour.

| Group | Tokens | Used for |
|---|---|---|
| Surfaces | `--co-surface-app`, `-raised`, `-menu`, `-floating`, `-floating-strong`, `-drawer`, `-drawer-strong`, `-popover`, `-popover-strong`, `-dropdown`, `-dropdown-soft`, `-control`, `-button`, `-button-hover`, `-hover`; `--co-scrim`, `--co-scrim-sheet` | The page and canvas; panels, dialogs, sheets, menus, the floating bars, drawers and popovers (all one panel colour today); inputs; secondary buttons and raised or active rows; hover overlays; modal backdrops |
| Text | `--co-text-strong`, `-bright`, `--co-text`, `-soft`, `-subtle`, `-muted`, `-dim`, `-faint`, `-disabled`, `-base`, `-on-color`, `-on-bright`; `--co-highlight` | From headings down to disabled labels; the base text of the page; dark text on a status or type colour and on a bright background; the quiet highlight of links and active items |
| Lines | `--co-outline-width`, `--co-outline`, `--co-border`, `--co-border-subtle`, `--co-border-strong`, `--co-handle`, `--co-scrollbar` | The 1.5 px outline of panels, dialogs and menus; dividers; the sheet grab handle; scrollbar thumbs |
| Accent | `--co-accent`, `--co-accent-hover`, `--co-accent-contrast` | Primary buttons, focus rings, selection; text on an accent background |
| Status | `--co-danger`, `--co-danger-hover`, `--co-danger-soft`, `--co-warning`, `--co-success`, `--co-success-hover`, and tints such as `--co-danger-a10` or `--co-warning-a30` | Destructive actions, warnings, success states; `-aNN` is the colour at NN % opacity |
| Session layer | `--co-staged`, `--co-staged-surface`, `--co-staged-text` | The dashed outline, badge and notice of work kept in the session |
| Overlays | `--co-tint-NN`, `--co-shade-NN` | White and black at NN % opacity: quiet highlights and shades |
| Light scheme | `--co-light-surface-app`, `--co-light-text` | The page background and base text under a light system colour scheme |
| Palette | `--co-<hue>-<lightness>`, such as `--co-amber-56` or `--co-red-71b-a12` | Status and data colours of single components with no semantic role yet, named by hue and HSL lightness in percent (`-aNN`: opacity; a `b` suffix tells two colours of the same name apart) |
| Shape | `--co-radius-sm` … `--co-radius-xl`; `--co-radius-field`, `-panel`, `-dialog` | 4, 6, 8 and 12 px corners; fields (12 px), floating panels (20 px) and dialogs and sheets (24 px) |
| Spacing | `--co-space-1` … `--co-space-6` | A 4 px-based scale, from 4 to 24 px |
| Type | `--co-font-family`, `--co-font-size-sm`, `-md`, `-lg` | The UI typeface, 12, 14 and 16 px |

Every colour in the `frontend/web` stylesheets and inline styles comes from a
token. Accent tints are written as
`color-mix(in srgb, var(--co-accent) N%, transparent)`, and every text on an
accent background uses `--co-accent-contrast`. The lighter accent-family
highlights used for links and active items read `--co-highlight`, so they
keep their colour under a configured accent. A value used by several
components in the same role has a semantic token; the palette tokens hold the
remaining status and data colours. Radii are on tokens in the shared chrome.
The spacing and type size tokens are declared for new and migrated styles;
existing layout still uses literal sizes.

`npm run check:colors` (`scripts/check_literal_colors.mjs`, run in the
`Frontend lint` CI job) fails on a literal colour (hex, `rgb()`, `hsl()`,
`color()`, `light-dark()` and related functions, or a CSS colour name, system
colours such as `Canvas` included in stylesheets) in `frontend/web/index.html`,
any stylesheet or script under `frontend/web/src`, test files apart, or the web
app manifest and scripts under `frontend/web/public`; image assets there are
not scanned. Its `EXCEPTIONS` list names the few colours that cannot be a
token, each with the number of times it may occur in its file and the reason:
the `theme-color` meta tag and the manifest's `background_color` and
`theme_color` (all equal to `--co-surface-app`), node type fallback colours (data, also
used in SVG `fill` attributes, which do not resolve `var()`), and the default
value of a colour input.

The check also covers `packages/ui-graph-canvas/src` and the widget's
`index.html` and `src`. There a literal may appear only as the fallback of a
token `tokens.css` declares, and in the canvas package only with that token's
value. `CANVAS_EXCEPTIONS` lists the canvas colours that stay literal: colours
a user picks for annotations, groups and notes, node type colours, the
staged-edge stroke, colours reactflow draws as SVG attributes, and system
colours under forced colours.

The graph canvas package (`packages/ui-graph-canvas`) and the embeddable
widget (`frontend/widget`) read the same token names, each use with a literal
fallback: `var(--co-surface-app, #0b2422)`. Inside the web app the
tokens win, so a token changed in `tokens.css` or by `presentation.theme`
changes the canvas too; on their own, both render their fallbacks.
The canvas package's fallbacks equal the token values, so it looks the same
inside the web app and alone; accent tints there are
`color-mix(in srgb, var(--co-accent, #ff6d8b) N%, transparent)`. Node cards
read the surface, text and accent tokens too, so their surface, text, focus
and selection ring and handles follow the palette; node type colours and
shapes do not. An edge without a colour of its own, and its arrowheads, draw
in `--co-border-strong` on dark canvases and `--co-text-on-color` on light
ones; an edge's own colour is data and stays as set. The widget
keeps its own palette as fallbacks under the shared names.
The widget defines no `--co-*` tokens itself, so it shows its fallbacks in dark
and light hosts alike.

When adding or changing styles in `frontend/web`, use a token where one fits
and add one to `tokens.css` when none has the value.

## Typeface

The UI is set in Familjen Grotesk, weights 400 to 700, under the SIL Open Font
License 1.1. The app serves the font files itself
(`frontend/web/src/assets/fonts/`, with the licence as `OFL.txt`), so no page
loads a font from a third party. `--co-font-family` names it first and falls
back to the system UI fonts.

## Contrast

Text reaches 4.5:1 on the surface it sits on. `literalColors.test.js` computes
the WCAG ratio for each text token on each surface it is used on by role, and
for every stylesheet rule in `frontend/web` and the canvas package that sets a
text colour, on its own background or on the panel; rules under a light system
scheme are left out. Only a disabled control's rule is exempt, as in WCAG;
`--co-text-disabled` is for those alone, and placeholder, empty-state or
close-button text takes `--co-text-faint` or stronger. Initials on a presence dot take black (`--co-shade-100`) or white
(`--co-gray-100`), whichever contrasts more with the user's colour; every colour
the server assigns reaches 4.5:1 that way (`tests/FloatingHeader.test.jsx`). The faint
text tokens (`--co-text-dim`, `--co-text-faint`) fall short on
`--co-surface-button`, `--co-surface-hover` and tinted rows; text there uses
`--co-text-soft` or stronger.

## Per-deployment overrides

A profile's `schema_config.json` can set the accent under `presentation.theme`:

```json
"presentation": {
  "title": "…",
  "theme": {
    "accent": "#0a7f5c",
    "accent_hover": "#086446",
    "accent_contrast": "#ffffff"
  }
}
```

| Key | Token | If left out |
|---|---|---|
| `accent` | `--co-accent` | The default accent, `#ff6d8b` |
| `accent_hover` | `--co-accent-hover` | With `accent` set, a darker shade of it (`color-mix(in srgb, <accent> 85%, var(--co-shade-100))`); otherwise the default, `#ff8fa6` |
| `accent_contrast` | `--co-accent-contrast` | With `accent` set, white (`#fff`), as before the palette changed; otherwise the default, `#2c0611` |

Values must be plain CSS colours: hex (`#rgb`, `#rgba`, `#rrggbb`,
`#rrggbbaa`) or `rgb()`, `rgba()`, `hsl()` and `hsla()` with numeric
arguments. The backend skips any other key or value with a warning in the log,
and the rest of the configuration loads as usual. `GET /api/presentation`
returns the kept entries as `theme`, and the web UI sets them on the root
element when the configuration loads.

Choose `accent_contrast` so that text on the accent stays readable. White on a
light accent does not. It colours only text on an accent background.

## What is not themable yet

The UI offers only its dark appearance. Under a light system colour scheme,
`index.css` and the graph canvas package switch a few base colours (the page
background and base text, some canvas elements), but dialogs, panels and menus
stay dark.
