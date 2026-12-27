# Theming the web UI

The web UI takes its colours, outlines, radii and typeface from design tokens:
CSS custom properties declared once in `frontend/web/src/styles/tokens.css`. An
installation can change its colours, name, logotype and favicon without
rebuilding the frontend (see [Per-deployment overrides](#per-deployment-overrides)).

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
| Waiting | `--co-pending`, `--co-pending-surface` | The dashed apricot outline and fill of something waiting for an answer: a proposal, an invitation, a second approval. An outline colour (3:1), never text; text on the fill is `--co-text` |
| Graph pictures | `--co-picture-surface`, `--co-picture-line`, `--co-picture-text`, `--co-picture-text-soft`, `--co-category-1` … `-10` | Small pictures of a graph and text drawn on them, always on a dark surface in both appearances; the categories stand in for node types whose own colour is not known there (the customer app's graph cards); `--co-picture-line` is decorative (connections), so it has no contrast requirement |
| Overlays | `--co-tint-NN`, `--co-shade-NN` | White and black at NN % opacity: quiet highlights and shades |
| Light scheme | `--co-light-surface-app`, `--co-light-text` | The page background and base text under a light system colour scheme |
| Palette | `--co-<hue>-<lightness>`, such as `--co-amber-56` or `--co-red-71b-a12` | Status and data colours of single components with no semantic role yet, named by hue and HSL lightness in percent (`-aNN`: opacity; a `b` suffix tells two colours of the same name apart) |
| Shape | `--co-radius-sm` … `--co-radius-xl`; `--co-radius-field`, `-thumb`, `-panel`, `-dialog`, `-pill` | 4, 6, 8 and 12 px corners; fields (12 px), graph pictures (16 px), floating panels and cards (20 px), dialogs and sheets (24 px) and pill buttons (999 px) |
| Spacing | `--co-space-1` … `--co-space-10` | 4, 8, 12, 16, 20, 24, 32, 40, 56 and 72 px |
| Type | `--co-font-family`, `--co-font-size-sm`, `-md`, `-lg`, `-xl`, `-2xl`, `-3xl`, `-display`; `--co-line-height-tight`, `-body` | The UI typeface; 12, 14 and 16 px for labels, help and body text, 22 px for a section, 30 px for a panel or dialog, 40 px for a page heading and 52 px for display text; 1.1 for headings, 1.5 for body text |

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

An installation sets its own look under `presentation.theme` in its profile's
`schema_config.json`: any of the colour tokens below, and its product name,
logotype and favicon. Configuration only; there is no settings screen.

```json
"presentation": {
  "title": "…",
  "theme": {
    "name": "Coastal Atlas",
    "logo": "coastal-atlas.svg",
    "favicon": "coastal-atlas-icon.png",
    "surface_app": "#0b2422",
    "accent": "#ff6d8b",
    "accent_contrast": "#2c0611",
    "light_surface_app": "#ffffff"
  }
}
```

### Colours

Each colour key names the token it sets: the token without `--co-`, with
underscores for dashes (`surface_app` sets `--co-surface-app`). Keys left out
keep their default from `tokens.css`, so a configuration without `theme` looks
exactly as before.

| Group | Keys |
|---|---|
| Surfaces | `surface_app`, `surface_raised`, `surface_menu`, `surface_floating`, `surface_floating_strong`, `surface_drawer`, `surface_drawer_strong`, `surface_popover`, `surface_popover_strong`, `surface_dropdown`, `surface_dropdown_soft`, `surface_control`, `surface_button`, `surface_button_hover`, `surface_hover`, `scrim`, `scrim_sheet` |
| Text | `text_strong`, `text_bright`, `text`, `text_soft`, `text_subtle`, `text_muted`, `text_dim`, `text_faint`, `text_disabled`, `text_base`, `text_on_color`, `text_on_bright`, `highlight` |
| Lines | `border`, `border_subtle`, `border_strong`, `handle`, `scrollbar` |
| Accent | `accent`, `accent_hover`, `accent_contrast` |
| Status | `danger`, `danger_hover`, `danger_soft`, `warning`, `success`, `success_hover` |
| Session layer | `staged`, `staged_surface`, `staged_text` |
| Light scheme | `light_surface_app`, `light_text` |

The status tints (`--co-danger-a10` and the like) mix their base token, so they
follow a configured status colour. The overlays (`--co-tint-NN`,
`--co-shade-NN`), the palette tokens, the waiting colours and the graph picture colours are not
configurable yet.

The three accent keys keep the meaning they had before the full set:

| Key | If left out |
|---|---|
| `accent` | The default accent, `#ff6d8b` |
| `accent_hover` | With `accent` set, a darker shade of it (`color-mix(in srgb, <accent> 85%, var(--co-shade-100))`); otherwise the default, `#ff8fa6` |
| `accent_contrast` | With `accent` set, white (`#fff`); otherwise the default, `#2c0611` |

Values must be plain CSS colours: hex (`#rgb`, `#rgba`, `#rrggbb`,
`#rrggbbaa`) or `rgb()`, `rgba()`, `hsl()` and `hsla()` with numeric
arguments. No other CSS is accepted. The web UI sets the kept colours on the
root element when the configuration loads; the graph canvas follows them, the
embeddable widget keeps its own palette.

### Name, logotype and favicon

| Key | Value | Shown in |
|---|---|---|
| `name` | Up to 60 printable characters | The browser tab, the header and mobile top bar when no session or graph name is shown, the alt text of the logotype, the assistant's welcome, the sign-in page, the web app manifest (`name`, `short_name`; its colours follow `surface_app`) and the names of exported files (`coastal-atlas-graph-export.zip`) |
| `logo` | A file name beside `schema_config.json`: `.svg`, `.png`, `.webp` or `.ico`, no directory | In place of the built-in icon in the header and menu, and on the sign-in page |
| `favicon` | As `logo` | The browser tab, also on the sign-in and logged-out pages |

The server serves the files at `/branding/logo` and `/branding/favicon`
without authentication, as the sign-in page needs them, under a sandboxing
`Content-Security-Policy`. `GET /api/presentation` returns the kept colours as
`theme` and the name and file URLs as `branding`; a file that is not there is
left out with a warning at start-up. Without these keys every place keeps its
built-in name and icon. Identifiers, package names and URLs never change with
the name.

### Validation and contrast

The backend skips an unknown key or an invalid value with a warning in the
log, and the rest of the configuration loads as usual. At start-up it measures
each text colour on the surfaces it is used on (the text tokens on
`surface_app`, `surface_raised` and `surface_control`, `text` and `text_soft`
on `surface_button`, `accent_contrast` on `accent`, `text_on_color` on the
status and session-layer colours, `staged_text` on `staged_surface`,
`light_text` on `light_surface_app`) with the defaults standing in for keys
left out, and warns for every pair below 4.5:1. The defaults pass every pair.
Pairs on a translucent surface are not measured.

## What is not themable yet

The UI offers only its dark appearance. Under a light system colour scheme,
`index.css` and the graph canvas package switch a few base colours (the page
background and base text, some canvas elements, set by `light_surface_app` and
`light_text`), but dialogs, panels and menus stay dark. The sign-in and
logged-out pages keep their own colours.
