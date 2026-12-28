# User Guide

Community Knowledge Sharing is a visual, AI-powered platform for building and exploring
shared knowledge graphs. This guide covers all user-facing features.

---

## Contents

1. [The main interface](#1-the-main-interface)
2. [Working with the graph](#2-working-with-the-graph)
   - [Creating nodes](#21-creating-nodes)
   - [Creating edges](#22-creating-edges)
   - [Editing and deleting](#23-editing-and-deleting)
   - [Right-click context menu](#24-right-click-context-menu)
   - [Groups and annotations](#25-groups-and-annotations)
   - [Saved views](#26-saved-views)
   - [Saving templates](#saving-templates)
   - [Helper agents](#27-helper-agents)
   - [Recent nodes (navigation trail)](#28-recent-nodes-navigation-trail)
3. [Search](#3-search)
4. [AI Chat](#4-ai-chat)
   - [Asking questions](#41-asking-questions)
   - [Adding nodes through chat](#42-adding-nodes-through-chat)
   - [Node proposals and duplicate detection](#43-node-proposals-and-duplicate-detection)
   - [Skills](#44-skills)
   - [Node marking](#45-node-marking)
   - [Document upload](#46-document-upload)
5. [Session menu and settings](#5-session-menu-and-settings)
   - [Collaborating in a session](#51-collaborating-in-a-session)
   - [Recent activity (audit log)](#52-recent-activity-audit-log)
   - [Session layer](#53-session-layer)
6. [Federation — searching across multiple graphs](#6-federation--searching-across-multiple-graphs)
7. [Interactive guides](#7-interactive-guides)
8. [Connecting external AI tools via MCP](#8-connecting-external-ai-tools-via-mcp)
   - [Available MCP tools](#81-available-mcp-tools)
   - [Connecting](#82-connecting)
   - [Live visualization control via session ID](#83-live-visualization-control-via-session-id)
   - [External pulse triggers](#84-external-pulse-triggers)
   - [Interactive graph inside the chat](#85-interactive-graph-inside-the-chat)
9. [On a phone](#9-on-a-phone)

---

## 1. The main interface

When self-hosted sign-in is enabled, the sign-in page shows an illustrative example graph if the illustration asset for the current theme is available and the viewport is wider than 700 px. The illustration does not show the installation’s graph.

![Main interface overview](images/ui-overview.png)
*The main interface: left toolbar (node types and tools), graph canvas (centre), search bar (top), chat panel (right). Skill nodes and Agent nodes are visible in the graph alongside domain content.*

The application is divided into four main areas:

| Area | Purpose |
|------|---------|
| **Left toolbar** | Create new nodes by clicking a node type icon; system tools (save view, minimap, etc.) at the bottom |
| **Graph canvas** | Visual graph — drag nodes, zoom, pan, right-click for the context menu |
| **Top bar** | Session name, collaborators, Share, session actions, and search |
| **Chat panel** | Conversational AI assistant (right side, collapsible via the → arrow) |

The interface is dark, with flat panels outlined against the canvas, and keeps a
16 px margin to the window edge. Text meets the WCAG 4.5:1 contrast level. An
installation can set its own accent colour (see [THEMING.md](THEMING.md)).

**Nodes and connections.** A node shows a block in its type's colour with the
type's shape (a circle for actors, a shield for legislation, a triangle for risks
and so on), then its name and one line of summary. The shape tells types apart
without colour, and a screen reader reads the type with the name. The shape comes
from the icon the profile sets for the type; with more types than shapes, two types
share a shape and differ in colour. A shape configured for a node type, or one
chosen under **Appearance**, replaces this look. Connections are drawn as quiet flat
lines; selecting or pointing at a node draws its own connections at full strength.

![Nodes and connections](images/nodes-and-connections.png)

**Empty canvas.** Search the graph from the centre of an empty canvas, or open
recent sessions. When your access permits creating nodes, you can also start
from a template, picked from a list where each one shows a small drawing of its
nodes, connections and annotations; an available assistant offers another way to begin. The
centre disappears as soon as a node is placed on the canvas. Returning visitors
can continue a recent session first.

**Getting started guide.** The first time you open the app on an empty canvas, a
short guide shows you around one thing at a time, in the same box as configured
guides (see [Interactive guides](#7-interactive-guides)): what the graph is, the
assistant, search, a node (it points at the first node on the canvas once there
is one), the toolbox and what a session is. Once you press **Next**, it stays
while you add your first nodes; nodes that appear before that (yours, or a shared
link or restored session loading) hide it. Without an assistant, the assistant
step is left out. **Skip** or
**Escape** closes it at any step; your browser remembers that. Reopen it any time
from **Getting started** in the session list. An installation can turn the
guide off (see [PROFILES.md](PROFILES.md), `presentation.first_run_guide`).

**Continue where you left off.** When you open the app without a session link and
this browser has used sessions before, it still starts a new, empty session, but a
small card lists your most recent sessions (by name, or by ID if unnamed) with when
each was last opened. Each session is listed once, and only sessions that still
hold content are offered. Click one to open it, or choose **Start new** (or press
**Esc**) to close the card and keep the new session. With the keyboard, the card
takes focus when it appears: **↓** / **↑** (or **Tab**) move between its entries
and **Start new**, and **Enter** picks one. Nothing opens by itself. The card disappears once
you open a session or put something on the canvas, and it replaces the Getting
started guide for returning visitors (the guide can still be opened from the menu).

**Powered by CommunityOverview.** The bottom of the session list links to the
open-source project the app is built on, with the app version, so you can run your
own instance. The link opens in a new tab. An installation can hide it
(`presentation.powered_by_link`).

---

## 2. Working with the graph

### 2.1 Creating nodes

Click a node type in the left toolbar (headed **Add to graph**) to open the
creation dialog. The name appears beside its shape; hovering or focusing also shows
the action, such as **Create Actor**. Annotation tools add notes, shapes and
drawings to your view only, not nodes to the graph.

![Toolbar with node type icons](images/toolbar.png)
*The left toolbar shows the configured node types and their shapes. Use the fold control to hide or show their names.*

Enter a name and create the node. Expand **Optional fields** to add subtypes, descriptions, tags and other fields. The node appears in the canvas immediately. The same optional fields can be expanded when editing a node.

**Subtypes** — most node types support an optional subtype tag (e.g. "Government agency"
for an Actor, or "Research project" for an Initiative). The field autocompletes based on
subtypes already in the graph, helping maintain consistent terminology across the team.

**Conventions hints** — above the form, the dialog first lists any rules the profile
defines for the type (preferred relationships, naming, quality, things to avoid), then
up to four short hints drawn
from how the graph you can see already uses the type: relationships most nodes of
the type have (with their share), the most used existing subtypes, and a common naming
pattern with an example (such as "ACRONYM - Name"); at most six lines in all. A
profile rule about naming or relationships replaces the matching hint. They are
suggestions only; a type with no rules and too little data shows none.

![Create node dialog](images/create-node.png)
*The node creation dialog. Fields shown depend on the node type and active profile.*

**Skill nodes** use a specialised form with fields for the SKILL.md instruction set
(name, description, when-to-use, content, allowed tools, version).

You can also drag a node type icon from the toolbar and drop it anywhere on the canvas
to create a node at that position.

**Node appearance:** Right-click a node and choose **Node appearance** to preview
its shape, scale, text fields and placement in the side panel. Changes preview on the canvas; reset restores the configured shape. From the keyboard, Tab to the node and
press Shift+F10 or the Menu key to open the same menu. Apply the draft to the selected node
or as the session default for its type; other nodes with their own overrides keep
them. Cancel discards the draft. If another appearance change is still pending or
the appearance changes while the editor is open, follow the notice in the panel
before applying again. The light and dark preview options do not change the page theme.

**Saved shapes:** signed-in users can keep a look in the shared shape library. On the
**Apply** tab of **Node appearance**, name the draft and choose **Save as named shape**,
then **Apply** to use it; saving and applying are separate steps, so a failed Apply keeps
both the saved shape and your draft for another try. Pick a saved shape on the **Shape**
tab to use it. Saved shapes are shared and live: after a warning with the number of
sessions and templates that use it, **Edit saved shape** changes it everywhere, while **Save copy**
makes an independent one. **Delete saved shape** returns every user of it to the
built-in card. If someone else changed or deleted the shape since your draft started from
it, the dialog says so and keeps your draft: choose **Review latest version** to continue
from the current shape, or **Save copy** to keep your version as a new one.

### 2.2 Creating edges

Hover over a node until the connection handle appears on its border, then drag to a target
node. A dialog lets you select the relationship type.

![Edge creation](images/create-edge.png)
*Hover over a node to reveal the connection handle (small circle), then drag to the target node to create an edge.*

**Edge labels:** Each edge shows its label along the line, or its relationship type when
it has no label. Labels are small and faded so nodes stay in front; hovering or selecting
the edge shows its label in full, and labels are hidden when you zoom far out. A label too
long for the gap between two close cards is hidden too, rather than showing a cut-off
fragment; hover or select the edge to read it.

**Editing an edge:** Double-click an edge, or right-click it → **Edit**, to open the
connection dialog. Changing the type or label there updates the same edge: it keeps its
id and its **History** tab. The type list shows the relationships allowed between the
source and target, using the configured language labels where available. An existing type
that is no longer available remains visible but cannot be selected again. In a staged
session the change is staged like any other edit.
Besides the relationship type and label, the **Appearance** section
lets you control how the edge is drawn on the canvas:

- **Direction** — draw an arrowhead toward the target, toward the source, at both ends,
  or none.
- **Arrowhead** — filled or open arrow style.
- **Thickness** — line width from 1 to 12 px.
- **Custom colour** — override the default grey with any colour (the arrowheads follow it).
- **Animate (pulse)** — animate the edge with a flowing, pulsing stroke instead of a
  static line.

Edges without any appearance settings keep the default look (thin grey line, no arrows).

### 2.3 Editing and deleting

**Edit:** Double-click a node to open its detail panel alongside the graph, then click **Edit**. All
fields are editable. The detail panel also has a **History** tab showing the
read-only change log for that node (see [5.2](#52-recent-activity-audit-log)).

**Attachments:** For node types the schema marks with `allows_attachments: true`
(see [PROFILES.md](PROFILES.md)), the **Details** tab of the detail panel has an
**Attachments** section. **Attach file** uploads one file; the hint next to the
button shows the server's limits (size per file, and how many files and bytes one
node may hold). A file over a limit is refused before it is sent, and a file the
server refuses — for example a type it does not accept — shows the reason below
the list. Each row shows the file's name, size and upload time; click the name to
download it. **Delete** asks for confirmation in the row before removing the file.
Files already attached stay listed (and downloadable and deletable) even if the
node type later stops accepting new ones. Nodes shown from another graph through
federation have no attachments section.

![Attachments section in the node detail dialog](images/node-attachments.png)

**Delete node:** Right-click → **Delete**, or select a node and press **Delete**.
Deletions require confirmation. A single operation can remove up to 10 nodes at once.

**Delete edge:** Select an edge and press **Delete**, or right-click the edge.

### 2.4 Right-click context menu

On a touch screen, a **long press** (about half a second, without dragging) is the
equivalent of a right-click and opens the same menu described below, on a node, an edge,
the canvas background, or a multi-node selection. A one-finger drag pans the canvas
instead of drawing a selection box; pinch to zoom; tap to select; double-tap a node to
open its detail dialog, same as a double-click.

Right-clicking a node opens the context menu. The four common actions sit as tiles on
top, quieter actions are rows below, **Select** and **Dim** each open a short submenu,
and delete stands on its own at the bottom. The menu fits a 720 px high window without
scrolling.

- **Edit** (tile) — open the edit dialog
- **Related** (tile) — load all nodes directly connected to this node into the canvas
- **Hide** (tile) — remove the node from the current view (does not delete it from the graph)
- **Copy link** (tile) — copy a link to the current session that also opens this node
  (see [section 5](#5-session-menu-and-settings)); the node's detail dialog has the same button
- **Node appearance** — change the node's shape, size and colour
- **History** — open the node's detail dialog straight to its **History** tab,
  showing the read-only change log for that node (see [5.2](#52-recent-activity-audit-log)).
  When the deployment retains no history for the node, the tab shows a "no history" message.
- **Save as template** — save the node as a reusable template
- **Open in source graph** — only on a node that belongs to a remote graph: open that
  node in the graph that owns it, in a new tab, so the session you are in stays as it is.
  See section 6 for what happens when the graph is unavailable or you lack access.
- **Custom actions** — schema-defined items per node type, e.g. "Open in SSPCloud" that
  substitutes a field value into a URL and opens it in a new tab
- **Select** → **Select all nodes of the same type** (every node of this node's type across
  the whole visualization, including ones outside the current viewport) or **Select related
  nodes** (this node together with every node it is directly connected to)
- **Dim** → **Dim node / Restore node** (fade the node instead of hiding it, so you keep its
  position as context) or **Dim incident edges / Restore incident edges** (fade every
  connection touching this node; only offered when it has any)
- **Delete from graph** — remove the node permanently (shown in red, asks first: the
  dialog says the node and its connections are removed for everyone, and its button
  repeats the verb)

The menus use outline icons, the same set as the rest of the app, rather than emoji.

Newly added nodes are placed in rings around where they belong, in free space and never on
top of another node, and nodes already on the canvas stay where they are:

- **Expand (+)** — around the node you expanded, growing toward its open side.
- **The assistant** — around the selected node, if any; otherwise around the nodes the new
  ones connect to; otherwise in the middle of the visible canvas. When the assistant lays the
  new nodes out itself, they keep its arrangement, shifted together (and then one by one) just
  far enough that none covers another node.
- **Search** — in the middle of the visible canvas.

The view then moves as little as it can so the new nodes and the node they were placed
around are visible beside the toolbar and chat panel: it keeps your zoom when they fit,
otherwise pans first and zooms out only as far as needed — never so far that card text
becomes unreadable. If not all of them fit at that zoom, it shows the node you expanded
and the new nodes nearest to it, and a small **N more off-screen — Fit** hint at the
bottom of the canvas; **Fit** zooms out to show all of them. The new nodes pulse briefly
so even a single one is easy to spot. The same holds for the first nodes added to an empty canvas, for
example by the assistant: only opening a session frames all of its content.

A card's name shows at most three lines; rest the pointer on the card for its full name
and details. That tooltip opens after a short pause, never while new nodes are being
shown, and on the side of the card with free space so it does not cover its neighbours.

When **Expand** (or a card's **+** button) would add more than 15 new cards, a small
dialog asks first: **Add all**, **Add the first 15** (in the order the graph returns
them), or tick one or more relationship types — each listed with how many cards it
reaches — and add only those. Cancel adds nothing. An installation can change the
number with `presentation.expand_neighbour_threshold` ([PROFILES.md](PROFILES.md)).

**Fit view** (the frame button among the zoom controls), opening the canvas and
switching or reopening a session all frame the cards in the part of the canvas the
toolbar and the chat panel leave visible (the chat panel counts only while it is open),
and never zoom in past natural size, so a session with a single card shows it at
normal size rather than filling the screen.

![Context menu](images/context-menu.png)
*Context menu on a ProductionSolution node. "Open in SSPCloud" is a custom action defined in the schema's `context_menu` configuration.*

Right-clicking on the **canvas background** offers **Add note** and **Add arrow**, which
place an annotation where you clicked (see [2.5](#25-groups-and-annotations)).

Right-clicking an **edge** opens: **Change type** (a submenu listing every relationship
type defined in the schema; the edge's current type is shown checked and cannot be
re-selected), **Edit**, **Hide**, **Dim connection / Restore connection**, and **Delete**.
If the edge is part of a larger multi-edge selection, dim/restore applies to the whole
selection rather than just the one you right-clicked.

Right-clicking a **selection of multiple nodes** shows bulk actions: Show only these,
Select all nodes of the same type, an **Organize** submenu, Hide all, **Dim selected /
Restore selected**, **Dim incident edges / Restore incident edges** (every connection
touching any of the selected nodes, de-duplicated), Delete all. "Select
all nodes of the same type" extends the selection to every node whose type matches any
type already in the selection. **Organize** opens a submenu of arrangements — Auto-tidy,
Cluster, List horizontally, List vertically, Arrange as tree, or **Sort by date**
(horizontal or vertical) — keeping the nodes centred where they already sit. **Sort by
date** places the nodes earliest first, left to right or top to bottom; any field whose
value is an ISO-8601 date (`2026-10-21` or `2026-10-21T08:30`) counts, and when the
selection shares more than one such field each gets its own pair of entries. Nodes
without a usable date follow the dated ones, ties keep name order, and the entries are
disabled until two selected nodes carry a date. **Auto-tidy** is the one-click option: it picks a sensible
structure for you — a tree when the selected nodes are connected in a hierarchy,
otherwise a per-type grouping — and always lays them out overlap-free. The same
arrangements are available from the keyboard: press **Ctrl/Cmd+O** with a
multi-selection, then **A** (auto-tidy), **C** (cluster), **H** (horizontal), **V**
(vertical) or **T** (tree).

The same right-click menu also offers **Align** and **Distribute**, and — unlike
Organize — both work across a selection mixing graph nodes with annotations (notes,
labels, shapes, text, icons and the rest), not graph nodes alone. **Align** opens a
submenu of six edge/centre choices: Align left, Align horizontal centers, Align right,
Align top, Align vertical middles, Align bottom, each computed from the selection's
actual on-canvas boxes. **Distribute** offers Distribute horizontally and Distribute
vertically, spacing the selection with equal gaps between neighbouring boxes while the
two outermost members stay put; it only appears once 3 or more members are eligible; a
2-member selection can only be aligned. A locked annotation, one someone else is
currently editing, and one already attached to another node or annotation (dragged
close enough to snap onto it) are left out of either action — attached items keep
following whatever they're attached to instead of being moved independently, which
would otherwise fight the very effect that keeps them glued in place. When any of the
selection was left out this way, a brief notice says why.

Every context menu supports keyboard use: opening one moves focus to its first item,
**↑/↓** move between items and wrap at the ends, **Home/End** jump to the first/last
item, and **Escape** closes the menu and returns focus to wherever it was before the
menu opened. A submenu trigger (**Change type**, **Organize**, **Align**, **Distribute**)
also opens with **→** or **Enter**, and closes with **←** or **Escape** without closing
the menu it belongs to.

**Ctrl/Cmd+Z** undoes your latest eligible session canvas action, including a node
move (drag, Organize, or Align/Distribute) or an annotation create, edit or delete.
This includes pen strokes. **Ctrl/Cmd+Shift+Z** (or **Ctrl/Cmd+Y**) reapplies the
most recently undone action. A new action of yours clears your redo history.
The shortcuts use the same actor-scoped history as **Undo my last action** in the
activity panel: other people's actions are never undone, and changes are synced to
every viewer. If the affected content has changed since, undo or redo reports a
conflict instead of overwriting it. While typing in an input or text editor, the
shortcuts keep their normal text-editing behavior.

### 2.5 Groups and annotations

Nodes can be visually grouped by dragging them into a Group container (create one from
the toolbar or via the group icon). Groups help organise large graphs without affecting
the underlying data model.

A group's right-click menu offers a colour, a **Text colour** for its label, a **Group
order** row, **Duplicate**, and **Delete Group**. The label's text colour defaults to **Automatic**
(the "A" swatch), which picks dark or white text, whichever reads better on the group's
colour.
Deleting a group removes the box only — the nodes inside it stay on the canvas, exactly
where they appear, and are simply no longer grouped. The deletion is recorded in the
session panel (see [Recent activity](#52-recent-activity-audit-log)) and can be undone
from there or with **Ctrl/Cmd+Z** while it is still your most recent undoable action.

**Duplicate** copies the group box only: the copy appears slightly offset on top of the
original, with the same label, description, colours and size, but empty. The nodes inside
the original stay there and are not copied. Where two group boxes overlap, a node you move
stays in its own group until you drag it outside that box.

**Group order** moves a group's background forward or backward *among your other group
boxes only* — it never changes where a group sits relative to your graph nodes or to any
other annotation, which stays fixed: a group background is always behind everything else
on the canvas, whatever you do here. With only one group on the board the two buttons have
nothing to do and do nothing; add a second overlapping group and they let you pick which
one shows through where the two boxes overlap. Reordering groups this way never moves,
resizes or re-groups anything inside either box — only the boxes themselves change places.

If you used to reach for **Hide Group**, it is gone. It never hid anything: it did exactly
what **Delete Group** does, under a label that suggested otherwise. Use **Delete Group** —
it is the same action you were already getting, named for what it does.

A group box can also be locked, the same way an annotation can. A locked group stays where
it is: you cannot drag it, resize it, rename it by double-clicking, recolour it, reorder it
against your other groups, or delete it. Its right-click menu offers **Unlock**, which gives
the full menu back, **Duplicate**, whose copy is not locked, and **Save as template**. Locking is done by an assistant or
an agent on your behalf, so a group you did not lock yourself may already be locked when
you open a shared board.

Locking protects the group box, not what is inside it. Dragging a node into or out of a
locked group still works, so the group's membership can change even while the box cannot.

On wide screens the annotation toolbar appears at the bottom and can be hidden with its toggle. On narrower screens use the **Mark up** tab in the left toolbar; mobile devices use the annotation sheet. Embedded canvases without a mobile sheet use a bottom strip that can be scrolled sideways. The same tools are available in each place. The selected tool is marked, and drawing colour and thickness can be chosen before drawing. The icon
picker starts with Check and shows names on hover; icon tiles and voting-dot
colour swatches have accessible names without visible captions. Label creation
is no longer offered in the toolbar or canvas menu.

Existing **labels** remain editable — a short free-floating text label. Double-click to edit, right-click to
  recolour, change its text size, rotate it, or delete. Drag a label close to a node or
  another annotation and it snaps onto it (magnetic), staying attached as that target
  moves; drag it away again to detach it, keeping wherever you dropped it.

Alongside groups, you can add free-floating **annotations** to a session by right-clicking
an empty area of the canvas and choosing one of:

- **Note** — a resizable sticky note for longer comments. Double-click to edit its text;
  right-click for a colour, to change the text size, to rotate it, or to delete it.
- **Arrow / line** — a connector you can position anywhere on the canvas. Right-click to
  recolour, toggle an arrowhead on either end (so it can be a plain line, a single arrow,
  or a double arrow), or delete. When selected, drag either endpoint; bring an endpoint
  close to a node or another annotation and it snaps onto it (magnetic), staying attached
  as that target moves. Arrows do not attach to other arrows.

**Reference tiles — links to sessions, web pages and supporting material.** A reference
tile is a small card you put on the canvas that points at something a reader should be
able to get to from here: another session, an external web page, or a piece of supporting
material already in the graph. It is how an overview board leads into the focused boards
that sit under it.

A tile is deliberately not shaped like a graph node. It is a squared-off card with a
coloured edge down its left side, a square badge showing what kind of thing it points at
(a board symbol for a session, a link symbol for a web page, a document symbol for
supporting material), and one or two lines of text — so you can tell at a glance that it
is a signpost rather than part of the graph.

**To add one, paste a web address onto the canvas.** Copy an `http` or `https` address,
click an empty part of the canvas and press Ctrl+V (Cmd+V on a Mac). A tile appears in
the middle of the view, showing the address. Rename it to something readable from its
right-click menu's **Target** section (**Rename**). Pasting anything that is not, on its
own, a web address — a sentence, a note to yourself, an address with an unusual prefix —
does nothing at all, so copying ordinary text will not litter your board.

Tiles pointing at a **session** or at **supporting material** are added for you by an
assistant or an agent rather than by hand, because each needs an exact identifier. Ask
for one in chat ("put a link to the programme overview board on this canvas") and it will
search for the right session and place the tile.

**To follow a tile, double-click it.** A session tile switches you to that board; a web
page opens in a new browser tab; supporting material is fetched, added to the canvas and
brought into focus. If you would rather not double-click, select the tile and use the
small round **↗** button that appears in its corner, or pick **Open target** from its
right-click menu — both do exactly the same thing, and both work from the keyboard.

**A tile that cannot be followed says so** — though *when* it says so depends on what is
wrong with it.

Some problems are visible without going anywhere: an address the app will not open, or a
session link that is not a valid session id. Those tiles turn dashed and grey straight
away, their second line tells you why ("Unsafe link — not opened", "Target not
available"), the **↗** button disappears, and double-clicking does nothing. A screen
reader says such a tile is broken, so this is never carried by the colour alone.

A session or a piece of supporting material that *has since been deleted* is different:
nothing on the canvas can tell until it is actually looked up, so the tile stays live and
the problem is reported when you follow it. You get an error message rather than a dead
tile. For supporting material you stay where you are; for a session you are taken to that
board, which opens empty, and told that the link could not be found.
For a web page, the new browser tab handles an unavailable page; the app does not check
whether the website exists before opening it.

Either way the tile stays put, so you can rename or delete it rather than wondering where
it went — and if it is pointing at the wrong place rather than a missing one, ask an
assistant to repoint it, the same way session and supporting-material tiles are created.

The app only ever opens ordinary `http` and `https` web addresses from a tile. Anything
else is refused when the tile is created, refused again when storing it, and refused a
third time if it somehow reaches the canvas — which is why a tile with an unusual address
shows as broken instead of opening.

Everything else works the way the other annotations do: drag to move, drag a corner
handle (or use the Width/Height fields) to resize, and the same **Layer**, **Opacity**,
**Duplicate** and **Delete** controls in the right-click menu.

Annotations are part of the session, not the knowledge graph: they are stored with the
session (so everyone sharing the session sees them) and never change the underlying node
and edge data. Select an annotation and press **Delete** to remove it.

**Editing an existing annotation.** Right-click (or, with a stylus, press and hold on the
annotation itself) still opens the property menu described below, but selecting any annotation — a group box included — also shows a small round
**✎ Edit** button in its corner — a visible way in that works by click or tap alone, and by
keyboard: Tab to the button and press Enter or Space, or press **Shift+F10** (or the
keyboard's Menu key) while the annotation itself is focused. It opens the exact same menu
right-click does, positioned next to the button instead of at a pointer position, and moves
keyboard focus into the menu — closing it (Escape, an outside click, or picking an action)
returns focus to wherever it was before. Inside an open menu, **arrow keys** move between
its options and **Tab** cycles within it rather than leaving it. On a phone (or any narrow,
touch screen), tapping it opens the annotation's editor in the same bottom sheet the
**Annotate** slot uses for creating one (see [9. On a phone](#9-on-a-phone)) — no need to
long-press, which has always been unreliable across browsers and is never the *only* way in.

A freshly created annotation (from the toolbox, the right-click "add" menu, or a
drag-and-drop) is selected and focused immediately, so its Edit button is one Tab away
without having to click or tap to find it first.

For **Text**, **Shape**, **Icon**, **Vote dot**, **Heat map**, **Image** and **Reference**
annotations the property
menu is a compact row of small icons rather than a tall list of labelled sections. Each
icon is one property — colour, fill, border, text alignment, text size, font, shape,
rotation, opacity, size, layer order — and shows what that property is currently set to,
so a fill button carries the current fill colour. Click one to open just that property's
controls; click another to switch. **Delete** sits directly in the row, and the remaining
one-off commands (Duplicate, Attach to…) are behind the **⋯** button. The row
is deliberately small: the old stacked menu was taller than a phone screen and covered the
object you were editing.

The nine-position **text alignment** grid mirrors where the text will sit: the top-middle
button puts the text at the top centre, the bottom-left button at the bottom left, and so
on.

Some kinds' menus offer a few more non-drag controls, useful with a keyboard or on a
device with no fine pointer:

- **Width/Height fields** — Note, Group, Shape, Image, Heat map and Reference boxes (the
  kinds with a resize
  handle) also get a numeric width and height in their menu, with an **Apply** button, so
  resizing doesn't require dragging a corner handle precisely.
- **Attach to…** — Label, Text and Icon annotations (the kinds that can snap onto a node
  or another annotation) get an **Attach to…** button. Choosing it puts the canvas into a
  "pick a target" mode (a banner names it, with its own Cancel button, and Escape also
  backs out); tapping or clicking any eligible node or annotation next attaches the one you
  started from to it, keeping it exactly where it currently sits relative to the target —
  the same result dragging it there would have given. Once attached, the same menu offers
  **Detach**.
- **Multiple objects here** — if you tap or click a point where more than one annotation
  overlaps, a small list appears naming each one so you can pick which you meant, instead of
  only ever getting whichever one happens to be drawn on top. Only annotations on the same
  rendered layer count; node cards are never offered as alternatives. A click on a node card, or on an annotation drawn above shapes sent to the
  back, simply selects what you clicked.
- **Select multiple** — on a phone or touch screen, a button next to the zoom/fit controls
  toggles a mode where tapping adds each node to the selection instead of replacing it — the
  touch equivalent of holding Shift or Ctrl while clicking. Tap empty canvas to clear the
  selection.

A collapsible toolbox is also anchored to the bottom of the canvas. Click **Add
annotation** to expand it, then pick a tool: **Select**, **Note**, **Text**, **Label**, a
**Shape**, **Icon**, **Vote dot**, **Heat map**, **Image**, **Freehand**, or **Eraser**. Each is a
single icon with no caption — hover one (or read its name with a screen reader) to see
what it does. The toolbox is hidden while a focus view is active, since annotations are
set aside during focus (see [9. On a phone](#9-on-a-phone) for how focus view works).

**Picking a tool arms it; the canvas decides where the object goes.** After choosing, say,
**Vote dot**, every press on empty canvas places one more vote dot at that exact point, and
the tool stays armed until you pick a different one — so placing a row of dots is a row of
taps, not a trip back to the toolbox for each. **Select** (the arrow, first in the row) is
the way back to ordinary clicking, dragging and marquee-selection (configured shapes are selected when the selection touches their body or outside label); pressing Escape does the
same. You can still drag a tool straight from the toolbox onto the canvas to place a single
object without arming anything.

**Notes, shapes and heat-map circles can be drawn to size.** Instead of pressing and releasing in one spot,
press and drag: an outline follows the pointer showing the box you are about to get, and
releasing creates it at that size. Dragging left from where you started mirrors the shape,
and dragging upwards flips it — which is how a triangle or a process arrow is aimed without
rotating it afterwards. The other kinds have a fixed or content-driven size, so a drag
places them exactly like a press does.

The **Heat map** tool places a soft red circle for marking where something is
concentrated — activity, risk, attention. Each circle has an **intensity** from 0 to 10:
0 is invisible and 10 is the strongest red. New circles start at 5, behind the graph's
nodes, so the nodes stay readable and clickable on top of the heat. Circles fade out
towards their edge, so where several overlap or sit close together they merge into one
continuous heat field that gets redder the more of them cover a spot. The result is the
same whichever circle is on top. To change the level, open the circle's Edit menu, choose
**Intensity** (🔥) and pick a number from 0 to 10. While a circle is selected it shows
its level as a number in the middle. A screen reader reads it as, for example, "Heat-map
circle, intensity 7 of 10". A circle at intensity 0 draws nothing, but shows a faint
dashed outline while you hover over it or have it selected, so you can still find and
move it. Circles resize from their corner handles and stay round. When you draw one by
dragging, it grows from where you pressed in the direction you drag. Circles have no
colour, opacity or rotation settings: the intensity alone decides how they look.

![A heat map built from overlapping circles](images/annotation-heatmap.png)

The **Vote dot** entry is a slot like Shape and Icon, except the choice is the colour: the
button shows the colour it will place, and its fold-out picker offers the full palette.
Pick one and every dot you place is that colour.

The **Shape** entry is a single slot rather than one icon per variant: it shows whichever
shape (rectangle, circle, triangle, rhombus, hexagon, or process arrow) you last used —
rectangle to start — and clicking or dragging from it uses that shape, remembering your
choice for next time. A small button in the slot's bottom-right corner opens a picker
listing every shape; right-clicking the slot does the same. Picking one both sets the
slot's default and arms the shape tool, so you can choose a circle and draw it straight
away. The **Icon** slot works the same way.

The **Eraser** removes things by dragging over them: an annotation you drag across is
deleted, while a graph node or edge is only **hidden** — the eraser never deletes graph
data. If your stylus has an eraser on the far end, flipping the pen over erases without
arming anything.

**Freehand** arms a drawing mode (the button stays highlighted and a banner reminds you
Escape cancels) and, like every other tool, stays armed: lift the pen and press again to
draw the next stroke. Escape or picking another tool is how you leave it. On a
pressure-sensitive stylus the stroke's width follows how hard you press, and the width is
visible as you draw rather than only after you lift. Draw one stroke with your mouse, finger or
stylus and the mode turns itself off again once you lift the pointer — click **Freehand**
again for another stroke. Panning and marquee-selection are disabled while a stroke is
being drawn, and a second finger touching down mid-stroke is ignored (with a brief notice)
rather than starting a second line. Without pressure data (a mouse, a finger, or a
pressure-less pen) the stroke draws at a constant width instead. Right-click a finished
stroke for its own colour, stroke-width, smoothing and opacity controls.

To choose those options *before* drawing, click the small arrow on the **Freehand** button
(or right-click the button) and pick a colour, stroke width, smoothing level and opacity;
the choice applies to the strokes you draw next and is remembered in your browser. Higher
smoothing averages out hand tremor, so 100% draws a clearly smoother line than 0%, which
keeps every sampled point as drawn. On a pressure-sensitive stylus a light touch draws a
fine line and a hard press a much thicker one (about twenty-three times thicker at every offered width); a medium
press draws at the chosen width, which is also what a mouse produces.

**Image** annotations can be added three ways: pick **Image** in the toolbox to choose a
file (PNG, JPEG or WebP); paste an image from your clipboard anywhere on the canvas
(Ctrl/Cmd+V); or drag an image file in from your desktop and drop it. Either way the image
is uploaded to the server, which validates it, optimises it, and embeds the result — so it
keeps rendering even if the original file or URL later disappears. It appears on the
canvas a moment after you paste or drop it, once the server has finished processing.

Like Note and Label, a **Text** annotation and any **Shape** — including a process
arrow — can be double-clicked to type into it: click away, press Escape, or just click
elsewhere on the canvas to finish. A Shape's caption stays inside its outline no matter
the variant — a triangle or hexagon's text sits within the part of the figure it's
guaranteed to fit rather than spilling past a corner.

A Text annotation's or Shape's caption's right-click menu also has a nine-position
alignment grid (each button doubles as a small live preview of that position), a text-size
picker, and a font picker: **Default** plus a short curated list — **Serif**,
**Monospace**, **Cursive** — chosen so text renders the same way for everyone rather than
depending on a font file the viewer might not have. For a Shape, note that the alignment
grid's top/middle/bottom choices only matter once the shape is tall enough to show the
difference; for a Text annotation, which always sizes itself to its own content, only
left/center/right currently make a visible difference, and only once the text spans more
than one line.

Right-click any Text, Shape, Icon or Image annotation for the same rotate control
the note and label menus offer, plus a colour picker for the kinds that paint one
(an image keeps its own pixels, so it gets no swatches). A Shape's menu instead has
independent **Fill** and **Border** swatch sections — each including a **Transparent**
option — so you can give a shape a solid fill and no border (the classic look), a
transparent fill with a coloured outline (a plain framing box, drawn around whatever
it sits over — the "add a frame" toolbox button used to make exactly this, before it
was folded into Shape), or any combination of the two. A Shape's menu also has a subtype
picker to swap its variant (circle, triangle, and so on) after it's been placed. An
**Icon** annotation starts with a generic default glyph — right-click it to open a picker
grid covering the full icon vocabulary and choose the one you actually want. A **voting
dot** is a plain coloured dot — right-click it for the same colour picker as the other
kinds; it has no value to set and does not attach to a node or another annotation the
way Icon does. Icon annotations do support that same attach behaviour as labels once
placed: drag one near a node or another annotation to attach it.

Notes, labels, arrows, freehand strokes, text, shapes, icons, voting dots and
images all also have an **Opacity** row in their menu, offering four levels (30%, 50%,
75%, 100%) — useful for fading a shape or note behind the nodes it's framing without
hiding it entirely. Freehand strokes have had this since drawing shipped; every other
kind gets it from the same row now too.

Notes, labels, arrows, freehand strokes, text, shapes, icons, voting dots,
heat-map circles, images and reference tiles all have a **Layer** row in their right-click
menu, just
above Delete. **Bring to
front** puts the annotation on top of the other annotations and **Send to back** puts it
underneath, so you can pull a sticky note out from under a transparent-fill shape or tuck
a shape behind a label. The buttons do nothing once an annotation is already alone at the
front or the back, and a locked annotation has no Layer row at all — right-click it and
choose **Unlock** first. Pressing **Delete** will not remove a locked annotation either;
it stays put and tells you to unlock it first.

Send to back normally goes all the way back, behind your graph's own nodes and edges —
which is what you want for a shape you're using to frame a group of nodes visually. Bring
it forward again with **Bring to front**.

A group box does not have this Layer row — it is not a member of this set — because a
group background is *always* behind your graph's own nodes and every other annotation,
unconditionally; there is nothing to bring to front or send to back it against. What a
group box has instead is its own **Group order** row, described above, which only reorders
group boxes against each other. See [2.5 Groups and annotations](#25-groups-and-annotations).

The same set of annotations — notes, labels, arrows, freehand strokes, text,
shapes, icons, voting dots and images — also has a **Duplicate** action in their
right-click menu, just below Layer. It places a copy right next to the original, carrying
over its colour, size, rotation and any attachment to a node or another annotation.
Unlike Layer or Delete, Duplicate still works on a **locked** annotation — locking
protects an object from being changed, and duplicating it doesn't change it, so a locked
annotation's right-click menu offers **Unlock** and **Duplicate** rather than Unlock
alone. The copy itself is never locked, even when the original is: it's a new,
independent annotation you're free to edit right away. A group box has Duplicate too; it
copies the box but not the nodes inside it (see [2.5](#25-groups-and-annotations)).

Right-click a node, or any annotation except a group box, and its menu provides the usual
controls.

The header shows the session's name once it has one (otherwise the graph name), the
session ID and session controls; a long name is shortened, and hovering shows it in
full. Click the name (its tooltip adds "click to rename") to rename the session; the header updates straight
away. The **Share** button beside the session ID copies a link to the session that you can
share; "Link copied" confirms it. When the header is narrow, Share shows only its link icon. Recent nodes appear under the
clock button when there is navigation history; choose a node to return to it. A session layer has a mark and a change count in the header: select it to add
changes to the shared graph. Where staged sessions are available, the pencil button in a direct session
opens the option to switch. On a narrow desktop window, search may appear as an icon;
select it to open the search field. With the desktop session drawer open, search stays
expanded and the write-mode indicator stays fully visible; a graph name that does not
fit is immediately truncated with an ellipsis. Hover over the name for its full text,
or read the full name in the drawer.

### 2.6 Saved views

Click **Save view** in the toolbar or ask the AI assistant to save the current layout,
then confirm the name in the browser. The view is saved as an independently editable
session. Open the link in the confirmation to return to it. When the server has no
public address configured, no link is shown; the saved session is listed by its name
under **Recent sessions** in the session menu. If the session has staged
changes, merge or discard them first. A failed or interrupted request may require
checking the session list before trying again.

The session menu opens recent sessions by ID and copies the server-provided link.
The assistant and MCP session list also offer server-provided links; names can
match more than one session, so choose by ID. Collection assistants can use the
session list when that tool is allowed. API clients can use `session_url` from
session responses. If the public address is not configured, a link is unavailable.

SavedView and VisualizationView nodes remain in the graph as data, but cannot be
opened as views and `?view=` links no longer open them. They are not converted
to sessions. See the [removal note](SESSION_SAVEDVIEW_COMPAT_CONTRACT.md#release-note-savedview-removal) for backup and recovery.

### Saving templates

Select nodes and annotations, then right-click the selection and choose **Save as
Template…**. You can also choose **Save as Template…** from the command box; if
nothing is selected, it saves the whole session. Enter a name, an optional
description and comma-separated tags. The dialog summarizes the included nodes,
connections between them and annotations before saving. The counts are a preview;
graph changes can occur independently, so the confirmation shows the counts
actually saved. System nodes are excluded, and resource references whose target is
outside the selection are omitted. Resolve any staged changes before saving. If the session changes while the dialog is open,
close and reopen it to review the latest contents.

Templates supplied by the active profile are available alongside saved templates. Profile templates are read-only.

### 2.7 Helper agents

Helper agents work in the background: they listen to graph change events and react
using LLM-powered reasoning and MCP tools, and leave their suggestions for you to review.

Create a helper agent by running **/Create helper agent** from the chat input (see
[4.1](#41-asking-questions)), or by dragging the Agent icon from the toolbar.

![New helper agent dialog](images/create-agent.png)
*The New helper agent dialog. Screenshot note: this image predates the three-step layout.*

The dialog names the helper agent and then asks three things, in order:

1. **Wake it when** — which node types and which changes (create, update, delete) wake
   it, optionally narrowed by keywords. Leave the types empty to react to every type.
2. **Ask it to** — what it should do when it wakes, and how closely it should follow the
   metamodel (manual mode only; a built-in agent has the level under its definition).
3. **Let it** — which tool sets it may use (manual mode only), and **Add without asking**,
   which is off from the start: every change a helper agent wants to make waits for
   your review as a proposal. The switch cannot be turned on here.

**Helper agent configuration:**

| Field | Purpose |
|-------|---------|
| **Enabled** | When checked, the agent begins listening to events immediately |
| **Name / Description** | Identification — the agent appears as a node in the graph |
| **What should it do?** | Instructions added to the agent's base system prompt to define its behaviour |
| **How closely should it follow the metamodel?** | *Free*: conventions are suggestions. *Follow conventions* (the default): it checks how a type is used and deviates only when it says why. *Strict*: it leaves out changes that break a convention and describes them instead |

The level is guidance in the agent's instructions. It does not change which tools the
agent may use or what waits for your review. An agent saved before the setting existed
shows **Not set** and works as before until you choose a level. When the assistant is
available, **Suggest a level** proposes a level and an addition to your instructions; it
changes the form only if you choose **Use suggestion**, and nothing is saved until you save.

Choose a **Helper agent mode** when creating or editing a helper agent. **Manual** uses the
instructions under **What should it do?** and MCP integrations entered in the dialog. **Built-in** uses an enabled
agent definition configured by the operator. **External** runs outside the core
and requires a configured connector ID and a secret reference, not a credential.
Use `secret://<connector-id>/<name>`: each segment has one to six hyphen-separated
words, each word containing 1–12 lowercase letters followed by up to two digits.
The connector segment must match the connector ID, and the name may not start
with a reserved credential-format prefix. The dialog accepts exactly the
references the server accepts and shows its validation errors. An agent's
availability, and the reason when it is unavailable, appears in the agent's
node details and in the edit dialog. An existing agent can become unavailable if its definition or connector is removed
or disabled; choose an available configuration or ask the operator to restore it.

**MCP Integrations** — which tool sets the agent may use:

| Integration | Capability |
|-------------|-----------|
| **GRAPH** | Read and write to the knowledge graph |
| **WEB** | Fetch and convert web content |
| **FS** | Read and write files |

Agents appear as Agent nodes in the graph. Double-clicking opens the detail dialog
where you can click **Edit**; right-click gives the same options via the context menu.

### 2.8 Recent nodes (navigation trail)

As you work, a clock button appears in the header once there is navigation history. It keeps a short, session-scoped trail of the nodes you
have **added** to the visualization (for example through search or *find related*)
and the ones you have **visited** — navigated to from search or opened via
double-click.

Click the button to expand the trail (newest first). Each entry shows the node's
name, whether it was added or visited, and how long ago. **Click an entry to jump
back to that node** — the canvas re-centres on it. Use the trash icon to clear the
trail, or **Esc** to close the panel.

Each node appears at most once: returning to a node you have already seen moves its
entry back to the top with a fresh time rather than adding a second row, so jumping
between two nodes does not push the rest of the session out of the trail. A node you
added keeps its **Added** label even after you return to it later.

This trail is per-session and lives only in your browser. It is separate from
**Recent activity** ([5.2](#52-recent-activity-audit-log)), whose Graph tab is a
persisted audit log of who changed what in the graph data (its Session tab is a
different, session-scoped record: this session's own annotation/canvas activity).

---

## 3. Search

The search bar at the top of the page searches across all node names, aliases,
descriptions, summaries, and tags in the graph (including federated graphs if
federation is enabled).

![Search bar and results](images/search.png)
*Search results shown as a dropdown. Click a result to centre the canvas on that node and highlight it.*

**Tips:**
- Searches are fuzzy — partial words and approximate spellings are matched.
- Results show the node type alongside the name, grouped by nodes on the canvas and in the graph. The last rows offer creating a node and, when available, asking the assistant. Use the arrow keys and Enter to choose an action or a node type; Esc closes the list.
- Press **Enter** to add the highlighted result (the first one by default) to the
  canvas; pressed while you are still typing, it searches at once and takes the
  first result.
- When nothing matches, or no result has every word of your term in its name,
  aliases or type (for example only a description mentions it, or the results are
  only related in meaning), the list says *No close matches* above any results.
  Case and accents do not matter, so *skane* matches *Skåne*. No result is
  highlighted then, so Enter does not pick one for you: use the arrow keys or
  click to choose one, try a broader term, or ask the assistant. If the search
  itself fails, the list says so instead.
- Any node can carry **aliases / synonyms** (set them in the node editor). A node
  is found by its aliases too, so an abbreviation or alternate spelling still
  surfaces it — an alias match ranks just below a match on the node's real name.
- When multiple graphs are federated, results show a `<GraphName>: <NodeName>` prefix
  so you can tell which graph the result comes from.

---

## 4. AI Chat

Click the **→** arrow or the chat icon in the top bar to open the chat panel.

### 4.1 Asking questions

![Chat panel with conversation](images/chat-panel.png)
*The chat panel during a multi-turn conversation. The assistant can answer follow-up questions and load results directly into the canvas on request.*

Type any question in natural language. The Ask and Command controls add or remove a leading `/`; only text starting with `/` can run a command. An unrecognized command offers a switch back to asking. The assistant has full access to the graph:

> *"Which datasets are connected to the Labour Force Survey?"*
> *"Show me the production solutions for economic statistics."*
> *"What is the data structure for the employment dataset?"*

While a request runs, an animation and progress list show each LLM round and
each tool starting and finishing, including its name. The final answer appears
when the chat finishes, and the list folds into a collapsed **Steps (n)** line
under it; click it to see the steps again. If the provider supplies separate reasoning, a collapsed
**Reasoning** dropdown appears for that round; click it to read the text. Each
round is limited to 12,000 characters. Reasoning stays in memory for the open
chat and is never included in later prompts or saved to graph/session history.
Models without separate reasoning show only the usual progress and answer.

For questions such as “Is there an AI policy, and what does it say about
human-in-the-loop?”, the assistant first finds relevant graph nodes using English
and Swedish search terms, then searches their attached files when access is
enabled. Answers cite the node, file and page (or a paragraph/table for DOCX).
Unreadable files are reported explicitly: a file that could not be read does not
mean the topic is absent. Scanned images have no OCR.

When the assistant reads text from node attachments, that text is treated as
untrusted data. For the rest of that conversation, it can continue reading and
adjusting your view, but actions that write data require your confirmation. The
answer then says that it used text from attached files, and each write the
assistant asked for appears as a card showing the exact tool and arguments with a
**Confirm and run** button; only that button runs it, never chat text.
**Dismiss** runs nothing and marks the card as dismissed, also after you close and reopen the chat. If the
action fails, the card says so with the reason. If the
card says the confirmation is no longer valid, send the request again. The
**New conversation** button below the chat input starts a new conversation
without this restriction; earlier messages and file text are no longer sent. The same applies in
collection kiosks, where a new conversation starts each time the kiosk is opened.

The conversation survives reloading the page in the same browser tab: the last
50 messages (fewer if they are very long) come back for the session you are in,
and you can carry on where you left off. It is kept only for that tab and is
gone when the tab is closed, so other people using the same browser never see
it. A confirmation card whose time ran out while the page reloaded, or that
the server no longer holds (for example after a restart), shows as expired
instead of offering **Confirm and run**; ask the assistant again.
**New conversation** also forgets the kept conversation.

![Pending action card in the chat](images/chat-pending-action.png)

#### How the assistant changes your view

Answering a question does not by itself change what you see: the assistant
puts nodes in the view when you ask to see, show or add them, or agree when it
offers. It adds a focused selection of the most relevant nodes, says what it
left out and offers to add more; ask for "all" to get everything.

Clearing or replacing everything in a view that has content never happens
directly. The assistant's request appears as a card titled **Replace everything
in the view?**; only **Confirm and run** on that card changes the view, and
**Dismiss** leaves it as it is. This applies with and without sign-in.

The assistant responds in whatever language you write in — switch mid-conversation freely.

Responses support **Markdown**: bold text, bullet lists, tables, and inline code are
rendered properly.

#### Suggestions and commands in the chat input

The chat input also suggests things as you type. Type **@** to mention something: after **@** and two more characters it lists
matching nodes, node types and templates above the input, and the name may contain spaces (`@labour force`). An
**@** inside a word, as in an e-mail address, does not trigger suggestions.
Start with **/** to list commands instead, such as creating a node, saving a view or the session actions.
**/** alone lists them all, grouped (Find, Create, Session, View and settings,
Annotate, …) with a one-line description each; a command name that matches
nothing shows **No matching command**. Commands are only offered after **/**, so ordinary
text never runs one. Type **/find** and a name (in Swedish also **/hitta**) to
find a node and put it on the canvas without the search bar; **/find type:Actor**
and optional text lists nodes of that type only.

**Ctrl+K** (**⌘K** on a Mac) moves the cursor to the chat input from
anywhere. With **Command box only** on, **/** when you are not typing in a
field does the same (otherwise it opens the search bar), and the input has the
cursor when the app opens.

The list highlights its first suggestion, as the search bar does (and, like it,
highlights nothing when **/find** has only weak matches), and the keys work the
same way:

- **↓** / **↑** move the highlight, stopping at the ends. **Enter** (or **Send**)
  takes the highlighted suggestion; **Tab** writes it into the input without
  running it, so you can check or edit it and then press **Enter**. **Esc**
  closes the list and keeps your text; with no list open, **Esc** clears the
  text, and pressing it again leaves the input. The keys for the highlighted
  suggestion are shown at the bottom of the list, and each node row shows the
  node's type (Actor, Initiative, …).
- A command opens the same dialog or action as its button elsewhere, including
  any confirmation. If it cannot run, your text is kept. When a dialog opened
  this way closes (Settings, Create node and the other create dialogs), the
  cursor returns to the input.
- A node found with **@** is inserted with **Enter** (or a tap) as a mention: the
  input shows it as a highlighted **@Labour Force Survey** in place of the **@**
  and what you typed after it, and the assistant receives a reference it can
  look up. **Ctrl+Enter** (**⌘+Enter** on a Mac) instead adds the node to the
  canvas and removes what you typed to find it.
- A node found with **/find** is added to the canvas with **Enter**, as from the
  search bar; **Shift+Enter** inserts it as a mention instead.
- **Enter** on a node type (for example **@act** → **Actor**) lists the nodes of
  that type in place (`@Actor:`); type more to narrow the list, then pick one.
  **Tab** on a node type inserts its name, and a template is inserted as a
  mention. These selections do not send the message or create anything.
- With no suggestion list open, **Enter** and **Send** send your text as a chat
  message exactly as typed, even when it starts with **/**; press **Esc** first
  to send text that has suggestions open. **/find** text is never sent as a
  message. **Shift+Enter** adds a new line.

Collection kiosks have no suggestions or commands.

With **Settings → Command box only** switched on (see [Settings dialog](#settings-dialog)),
the chat input is the one place to search and create: a short hint above it
explains **@** and **/** the first time. Once you close it, it shrinks to a
**Command box tips** link that shows it again. To switch the mode off by
keyboard, run **/Toggle command box only**; in Settings the switch also toggles
with **Space**.

![Command suggestions above the chat input](images/chat-command-box.png)

### 4.2 Adding nodes through chat

Ask the assistant to add content:

> *"Add a new initiative called 'Digital Identity Pilot' run by Skatteverket."*
> *"Create a connection between the LFS dataset and the NSI node for Sweden."*

Write operations go through the same validation as the UI — the node type must exist
in the current profile's schema.

You can also ask the assistant to create an Agent, EventSubscription, Skill,
ActiveKnowledgeCollection, or CollectionResponse. Dedicated tools
validate their configuration and create the required links. An Agent is enabled
by default and comes with its own subscription. A collection response names its
collection by ID. These tools are available in ordinary graph chat; collection
visitors use the collection's restricted tools and bound response-saving tool.

Agent chains stop at eight agent hops. An agent also pauses after receiving more
than 30 events in 60 seconds. The reason appears as a failed run in agent history;
edit the agent configuration or disable and enable it to resume.

### 4.3 Node proposals and duplicate detection

When the assistant extracts entities (from text or a document), it checks the graph
for similar existing nodes before proposing new ones.

You choose which proposals to **Approve** (adds to graph), **Link** (connects to an
existing match instead), or **Reject** (discard).

No nodes are added until you explicitly confirm them.

### 4.4 Skills

Skills are **Skill nodes** stored in the graph that contain domain-specific instructions.
Activating a skill in the chat adds those instructions to the AI assistant's context,
giving it specialised knowledge for a particular domain or task.

![Skills active in the chat panel](images/skills.png)
*Bottom of the chat panel showing an active skill ("Economic domain expert") and the currently selected nodes. Both are sent as context with every message.*

**Activating skills:**
Available skills appear as tags at the bottom of the chat input area. Click a tag to
activate or deactivate it. The active skill name is highlighted in the
**"Skills active:"** indicator.

**Selected nodes as context:**
When you select one or more nodes on the canvas, they appear as coloured pills in the
chat input (showing type and count). The assistant can then answer questions specifically
about those nodes without you having to name them.

> *Example: Select a ProductionSolution node, then ask "which datasets does this
> production system produce?" — the assistant already knows which node you mean.*

**Skills in context** — active skills and selected nodes are sent with every message.
You can switch skills or change the selection mid-conversation without starting over.

Skill nodes are created from the left toolbar (Skill node type) and edited like any
other node. Set the metadata field `locked` to `true` to keep agents from
changing, deleting or archiving a skill you curate, or its attachments; you can
still edit it yourself, and only a person can remove the lock. The chat
assistant counts as an agent here, so edit a locked skill directly rather than
asking the assistant. A locked skill is
also served in place of any unlocked skill with the same name.

### 4.5 Node marking

The assistant can **visually annotate** nodes on the canvas with a colour dot and an
optional label. This is useful for highlighting a set of nodes by status, priority,
or any other temporary attribute.

> *"Mark all Actor nodes in red."*
> *"Mark Initiative nodes that relate to AI in green with the label 'AI-related'."*
> *"Remove all marks."*

A legend panel appears in the bottom-left corner of the canvas (top-right on narrow
screens) showing which colour maps to which label. Drag it by its title to move it
anywhere on the canvas clear of the header, toolbar and chat panel (or focus the
title and use the arrow keys), and use the arrow button to collapse it. Its position and collapsed state are remembered per session in
this browser.

**Important:** Marks are session-only — they are never persisted to the graph and
disappear when you refresh the page.

The assistant can also **organise the view** for you:

> *"Add the initiatives about open data and organise the view into a clear overview."*

It puts the relevant nodes in the view and groups them by how they connect, so each node
sits next to the nodes it relates to. It groups nodes by type, status or theme, and draws group
boxes or notes, only when you ask for that. When it adds nodes that have no connection to
the ones in the view, it says so. Everyone with the session open sees the nodes move. The assistant moves nodes that were already in the view only when you ask it to
organise or rearrange the view; when it just adds nodes, the existing ones stay where they
are. Positions, group boxes and notes are part of the session, not the graph,
and you can move or remove them afterwards like any you made yourself. Unlike marks,
they stay when you refresh the page.

A reply that moved nodes or created, changed or deleted a group box or note has
a small **Undo** link under it. It reverts that reply's changes, and only
those, through the same session undo as the activity panel: everyone with the
session open sees them reverted. If you or someone else has changed the same
item since, the link is disabled with the reason instead of overwriting that
later change. Nodes the assistant added stay in the view; any it placed that
had no position before go back to the view's origin.

### 4.6 Document upload

Click the **Upload** button (paperclip icon) in the chat input area to upload a
PDF, Word (.docx), or plain text file.

![Document upload with entity extraction](images/document-upload.png)
*After uploading a document, the assistant extracts entities and proposes them as new graph nodes, including suggested connections to existing content.*

Example workflow:
1. Upload a project description PDF.
2. The assistant extracts organisations, initiatives, and themes mentioned in the document.
3. It presents them as proposals with similarity scores against existing graph content.
4. You confirm which to add.

You can also ask questions about the uploaded document without extracting entities:

> *"What is the main goal of this document?"*
> *"List the organisations mentioned."*

### 4.7 Creating a collection

A collection gathers knowledge — nodes and the connections between them — from
what people tell in their own words. It is not a form: one story can give several
nodes, or only a connection between two that were there already. What people tell
goes straight into the graph; there is no review step.

![Creating a collection](images/collection-create.png)
*Settings on the left, the guide on the right.*

The create view has the settings on the left:

- **Name** — the collection's link is made from it.
- **What should it gather?** — the node types the assistant may add. A new
  collection starts with none chosen and needs at least one before it can be
  created.
- **Instructions to the assistant** — free text, prefilled for a new collection
  with a starting text to change. **Tag what is gathered**, **Connect to a node**
  and **Ask more about** each add a sentence for you to complete; they only write
  text. Tags named in the instructions (for example "Tag everything new with
  storm-2026") are put on the new nodes by the assistant, which makes everything
  from one collection easy to find.
- **Start page and link** (folded) — the introduction text, which can take a
  suggested sentence telling visitors that what they tell goes straight into the
  graph; the short name; and both links with copy buttons.
- **More settings** (folded) — description, aliases, which types the assistant
  may add, change or delete (changing and deleting are off for a new
  collection), linking the response to what was gathered, and which tools the
  assistant may use.

The guide on the right explains the idea, shows how to turn questions you
already have into things to gather, and previews the start page as you type. On
a narrow screen it comes first and can be folded. Opening an existing collection
for editing shows exactly what is saved.

The start page that the collection link opens is light, shows the installation's
name as the sender, the collection's name and introduction, and a **Start**
button; the conversation begins when the visitor presses it.

![The collection start page](images/collection-start.png)
*The start page a visitor sees before the conversation starts.*

### 4.8 Structured inputs in collection sessions

In an Active Knowledge Collection — the focused data-gathering assistant reached
through a collection link — the assistant can present interactive input controls
instead of asking for free text. When a question has a fixed set of choices or a
bounded numeric range, it renders **radio buttons**, **checkboxes**, **dropdowns**,
or a **slider** directly in the chat. This makes answering faster and keeps the
collected data consistent.

![Structured input form in a collection session](images/collection-form.png)
*The collection assistant presents a form with radio buttons, checkboxes, and a slider. The respondent answers with the controls and clicks Submit.*

When you submit a form, the assistant stores your answers as a structured
**CollectionResponse** — one record per submission, linked to the collection, with
a consistent field-by-field shape. Because every submission uses the same fields,
the responses for a collection can be compiled into simple aggregations or
statistics later (for example, counts per option). Ask the collection owner's
assistant to summarise the responses to see this in action.

By default, each CollectionResponse is also linked to every node the assistant
created or updated while handling that submission — so a submission that adds five
new organisations and updates three existing ones links the response to all eight.
This makes it easy to review the outcome of a single submission from its response
node. The collection owner can turn this off with the **Link created and updated
nodes to the response** option when creating or editing the collection.

Free-text answers still work at any time; the structured controls are offered only
where they make a question easier to answer.

---

## 5. Session menu and settings

Templates can also be inserted through the session API or MCP. By default,
insertion creates new graph nodes from the saved snapshot; pass `mode=reference`
to place the original nodes instead. Both require explicit canvas coordinates.
Copy insertion into a staged session is not yet supported: it returns
`staged_target_not_supported` (HTTP 409) without making changes. Reference
insertion remains available in staged sessions.

**Presentation mode** shows the current view cleanly in a meeting. Start it from
the header’s three-dot menu or from **Presentation mode** in the session list,
or with Ctrl+Shift+F on Windows/Linux and Cmd+Shift+F on macOS. It hides the
assistant, toolbar, search, header and annotation tools, shows the session name
(or the graph name for an unnamed session) small in the lower-left corner, and
fits the view to the screen. The only control is a close button in the
lower-right corner; it fades after three seconds without movement and comes back
when you move the pointer, touch the screen, press a key or move focus to it. The canvas is read-only while presenting: you can pan, zoom, select and
use a node's **+** button to show related nodes, but nodes cannot be moved,
connected, edited or deleted, annotations cannot be changed, and right-click
menus (including touch and pen long-press menus) are off. Leave with the close
button or Escape; pressing Escape twice to leave does not clear the
board. Leaving returns the canvas to the pan and zoom you had before presenting,
and the selection, assistant and drawer are as you left them. If browser fullscreen is unavailable or denied,
presentation mode runs inside the browser window instead.

**Frames** prepare a walk through the graph. Open the frames panel with the
frame button in the header, choose **Draw frame** and drag a rectangle around
the part of the canvas you want to show; each frame gets a name you can change,
and the arrows in the panel set the order. The eye button shows a frame, and the
bin deletes it. Frames are saved with the session, so everyone in it sees the
same frames, and they are still there after a reload. In presentation mode with
frames, the canvas starts at the first frame and the control row next to the
close button shows the frame's number and name with back and forward buttons;
the arrow keys and Page Up/Page Down step between frames too. Each step glides
to the frame, or jumps when your system asks for reduced motion. Turn on **Bring
everyone along** in the control row to move everyone else in the session with
you to each frame, the same way **Bring everyone here** does; it turns off when
you leave presentation mode. Frames are drawn on desktop; on a phone they can
still be presented.

![Frames](images/frames.png)

Use **Create a copy** in a session's context menu to open a separate copy of
the whole session, named “Copy of <name>” (“Kopia av <name>” in Swedish). The
copy carries the description, positions, groups, all annotation kinds (including
images), hidden and dimmed objects, node shapes and appearance choices (per node
and per type), frames and visual settings. Graph nodes and connections remain shared and
are never duplicated. The copy keeps the source's write mode: copying a staged
session copies its unmerged staged changes into the copy as staged changes of its
own, credited to you as the one who made the copy, so they can be reviewed,
merged or discarded there independently of the source; making a copy never
changes the graph. Merging them is checked like any other merge. Participants,
presence, activity, undo history and edit leases are not copied.

Copying requires permission to create a session and to read the source; copying
a session with staged changes also requires permission to stage changes. If you
may copy a session, you copy all of it: its staged changes are not checked one
by one when copied. You own the copy. Where sessions have their own roles and
permissions, the copy gets the source's, each limited to what you may do
yourself, so a copy never gives anyone more access than you have. Sessions
exceeding the document size limit are refused with a size-limit error message. A
session holding an older image that links to a web address instead of carrying
its own picture cannot be copied; re-add that image first.

Click the session name in the header to open the session list beneath it. The
header stays visible and the toolbar is covered until the list closes. Click the
name again, press Escape, or click the canvas to close it. On a phone, use the
Menu button to open the session list.

![Session menu open](images/hamburger-menu.png)
*The session menu with session navigation at the top, recent sessions in the middle,
and Settings at the bottom.*

Your work happens inside a **session**. Use **Share** in the header to see the
session ID and copy its link. The session list lets you navigate between sessions:

| Item | Effect |
|------|--------|
| **Start new session** | Saves the current session automatically and opens a fresh, empty one |
| **Search previous sessions** | Filters the recent-session list by name or ID |
| **Getting started** | Reopens the first-run guide (shown only when the installation has it on) |
| **Connect to session (via ID)** | Joins an existing session by entering its ID (format `1234-5678-9012-3456`) |
| **Recent sessions** | The most recently used sessions that have content — shown by name if you have named them, otherwise by ID. A new session appears here once something is put on its canvas. Click one to load it; the current session is saved automatically first. Hover a row and open the **⋮** menu for per-session actions: **Name session**, **Create a copy** (opens a separate copy of the session), **Copy link** (copies the shareable `?session=…` URL to the clipboard — the installation's public address when one is configured, otherwise the address you opened the app at), **Copy pulse-trigger URL** (on the session you are currently in — see [8.4](#84-external-pulse-triggers)), and **Delete session**. |
| **Recent activity** | Opens the activity panel — this session's annotation/canvas activity with undo, plus a read-only audit log of graph changes (see [5.2](#52-recent-activity-audit-log)) |
| **Lock / Unlock visualization** | Guards the current board against accidental clearing. While locked, **Esc × 2** does nothing at all, and the header menu’s **clear** action asks for an emphatic confirmation warning that everything on the board will be removed. The setting is remembered in your browser. |
| **Settings** | Opens the Settings dialog (see below) |

Session content (node membership, positions, groups, and hidden nodes) is stored
**on the server**, so a session can be shared with others: the active session ID
is kept in the page URL (`?session=1234-5678-9012-3456`), and anyone who opens that URL —
or enters the ID via **Connect to session** — joins the same session. Your list
of recently visited sessions stays local to your browser; only the session
*content* lives on the server. The canvas is saved automatically while you work
and restored when you return to a session.

To point someone at one card, use **Copy link to this card** in the node's context
menu or detail dialog. The link is the session link plus the card
(`?session=1234-5678-9012-3456&node=<id>`). Opening it loads the session, adds the
card to the view if it is not already there, selects and centres it, and opens its
detail dialog. A link with only `?node=<id>` does the same in a fresh session. If the
card does not exist, or you do not have access to it, a short "Card not found" notice
appears instead and the canvas is left as it was.

Switching sessions leaves the previous session's graph-assistant conversation
behind: the chat shows the new session's own conversation from earlier in this
tab, or a fresh one, any active skills or experts from the previous session are
cleared, and any selected or opened node is reset, so nothing from one session
carries over into another.

Deleting a session removes its content for everyone. If you delete the session
you are currently in, a fresh empty session is created and you are switched into
it automatically, with a notice; the same happens if someone else deletes the
session you are in. Either way the new session starts clean in exactly the way
described above — no chat history, experts, or open node from the deleted session
follow you into it. When other people are connected to a session you delete, the
confirmation warns you how many are currently in it.

Every new session is saved on the server as soon as it is created, so its link
works and the assistant can arrange, group, title and remove cards in it from the
first message. A session that never held anything (no cards, annotations or
staged changes) is deleted automatically once nobody has opened it for 24 hours;
opening it through its link or from the session list restarts that clock. A
session that has ever held content is never deleted automatically, even after
you empty it. The installation can change the 24 hours
(`SESSION_EMPTY_RETENTION_HOURS`).

### 5.1 Collaborating in a session

Several people can work in the same session at the same time — just share the
session URL (or the session ID via **Connect to session**). Everyone sees the
same nodes, positions, groups and annotations, and changes appear for the others
within a fraction of a second. Each person still pans and zooms their own view;
only the content is shared, not the camera.

**Who else is here.** When at least one other person joins, a row of coloured
dots appears in the top bar next to the session ID — one dot per connected
person, each in that person's colour with the initial of their name. Hover a dot
to see the full name; your own dot is outlined in white.

![Presence roster in the top bar](images/presence-roster.png)
*Coloured presence dots show who else is currently in the session.*

**Who is working on what.** When someone selects one or more nodes, those nodes
get a coloured outline and a small name badge in that person's colour on every
other participant's screen. This lets you see at a glance what a collaborator is
holding, so you can avoid grabbing the same node. These markers are advisory —
they never lock anything — and they disappear automatically when the person
deselects, leaves, or a short time passes without activity.

**Your name.** By default you appear as *Guest-1*, *Guest-2*, and so on. Set a
recognisable name under **Settings → Your presence → Display name**; it is shown
to everyone in the roster and on your selection badges. The name is stored in
your browser and takes effect the next time you open or switch session.

**Bring everyone here.** When others are in the session, a broadcast button
appears in the top bar next to the presence dots (on a computer; the phone
layout has no presence dots, so the button is not offered there, but a phone
is moved and gets the notice like everyone else). Click **Bring everyone here**
to move everyone's view to exactly what you are looking at — on any screen size,
they see the same region of the canvas. Their camera glides there (or jumps, if
their system is set to reduce motion) and a notice tells them who brought them;
**Return** in that notice takes them back to where they were. Only people
connected right now are moved: someone who joins afterwards keeps their own
view, and nothing about the summon is saved in the session. People in other
sessions are never affected.

![Summon notice with Return](images/session-summon-notice.png)
*A summoned collaborator sees who brought them here, with a Return action.*

**Reconnecting after a dropped connection.** If your connection drops — a
network blip, closing your laptop, a poor signal — any edits you made while
offline are kept locally and delivered once you reconnect; they are not lost.
When the app reconnects and recovers edits made while you were offline, it
shows a brief "Reconnected — restored N change(s) made while offline"
notification.

### 5.2 Recent activity (audit log)

Agents can read a session’s retained annotation/canvas activity with the MCP
`get_session_activity` tool. It supports paging (`limit`, `offset`) and filtering
by action (`action`, for example `annotation_deleted`), including prior annotation
data and inverse operations when recorded. Reading the log does not undo actions.
Node additions and removals are recorded, without undo, whenever the server
applies them: MCP add/remove tools and every visualization push to a stored
shared session — additive results, clears, and session auto-add agent additions.
The server
applies the push's membership change itself and every browser only renders it,
so each actual change produces one record however many browsers are open; a
clear is one record. Every open browser shows the resulting state. Repeated
additions or removals that change nothing produce no record. Nodes you add,
remove or clear on your own canvas are sent to the server as the same kind of
change and recorded as yours; your canvas shows the change once the server has
applied it, at the same moment as everyone else's.

Membership records retain a total count and at most 100 IDs
(`MAX_ACTIVITY_NODE_IDS`), stored once, with no snapshots or replay operation.
They have their own 500-record cap (`DEFAULT_MAX_MEMBERSHIP_RECORDS`) and the
same seven-day age limit, so they never evict undoable activity from its separate
500-record budget. User actions use the user's presence identity; MCP writes
display **via MCP** and auto-add agent additions display **via auto-add helper agent**
(the record's actor carries the agent id). The shared MCP client ID does not
identify individual agents or users; records are per change, not per viewer.

A session can also carry a **description** — what it
is for and what the next participant should pick up — set with the MCP
`describe_visualization_session` tool and returned with the session; clearing the
canvas keeps it.


Open **Recent activity** from the bottom of the session menu to see the activity
panel. It slides in from the right edge of the screen and has two tabs:
**Session** (this session's annotation and canvas activity — sticky notes, shapes,
node moves, layout changes, dimming/restoring nodes or connections, edge-intensity
changes — with undo) and **Graph** (a read-only log of
everything that has changed in the graph itself, newest first). They are
deliberately separate: session activity lives with the session and disappears
with it; graph history is the permanent audit trail. Both tabs, and a node's
**History** tab, show the same timeline: who did what, and when. In graph
history the author is the signed-in user's name as the server knows it from
sign-in, never a name typed into the app; a change added from a session names
who made it and, when someone else added it to the graph, who did that. Your latest
change in the session carries an **Undo** button. Clicking a row about a node that
is on the canvas marks that node.

**Operator maintenance: replacing actor attribution.**
`ActorErasureService.erase_actor(actor_id, replacement_token)` in
`backend/service/actor_erasure.py` replaces matching structured actor identifiers
in mutation history, nested run-history attribution, proposal `decided_by` and
the attribution in applied proposal results, session activity (including sessions not currently loaded), the `staged_by` (and its display name) of pending entries in
staged sessions' layers (file sidecar and PostgreSQL `graph_layer_entries`) and
the merging `actor` of staged-merge records (file merge log and PostgreSQL
`graph_merge_records`), and the actor of user-function
control events (`--function-controls-db`). From the user-function delivery ledger
(`--schedule-ledger-db`) it removes the captured graph content of every
graph-change delivery in which some value equals the actor identifier; such a
delivery is skipped if still due and can no longer be dry-run or replayed.
Supply the optional
stores to its constructor. An absent store returns zero; PostgreSQL graph storage
keeps mutation history in its `graph_history` table rather than a sidecar (the
`postgres_mutation_history` store below). Graph nodes and edges are
never written. Record IDs, timestamps, decision status and unrelated actors are
preserved. This replaces attribution, including actor/delegation objects,
`staged_by` and `staged_by_name` in event origins and activity records,
display names beside an erased actor id, client IDs and matching
`agent:<id>` origins; apart from the delivery ledger, it does not search free
text or erase graph content.
The CLI reaches the layers of the file graph backend (`<graph>.layers.json`
next to `graph.json`) and the merge log beside them (`<graph>.merges.ndjson`).
With `--postgres-schema` it also replaces, in that schema of the PostgreSQL graph
store, the merging `actor` of the staged-merge records (`merge_records`), the
attribution in mutation history (`postgres_mutation_history`) and the
`staged_by` and `staged_by_name` of pending staged entries (`layer_entries`), so
open staged sessions there need not be merged or discarded first. It connects
with `GRAPH_POSTGRES_DSN` and `GRAPH_POSTGRES_SCOPE` from the environment; a DSN
is never taken from the command line. It changes only the rows of that scope
(unscoped rows when `GRAPH_POSTGRES_SCOPE` is unset), so run it once per scope.
In code, `PostgresMergeRecords.erase_actor(..., dry_run=True)` and
`PostgresLayerEntries.erase_actor(..., dry_run=True)` return the number of rows
that would change without changing any.

Stop application processes, workers and other writers before maintenance, and
use a non-personal replacement token that does not contain the original actor
identifier. The CLI operates on explicitly selected local stores:

```bash
python -m backend.service.actor_erasure \
  --actor-id "$ACTOR_ID" --replacement-token erased \
  --history-path /path/to/graph.history.ndjson \
  --run-history-db /path/to/runs.db \
  --governance-db /path/to/proposals.db \
  --function-controls-db /path/to/webhook_tokens.function_controls.db \
  --schedule-ledger-db /path/to/webhook_tokens.schedule_slots.db \
  --sessions-dir /path/to/sessions \
  --layers-path /path/to/graph.layers.json \
  --postgres-schema public
```

The database flags default to `AGENTS_RUN_HISTORY_DB` and
`AGENTS_GOVERNANCE_DB`. Omitted or nonexistent stores are clean no-ops and are
not created. Output contains only per-store changed-record `counts` and
`failed_stores`, never actor identifiers, replacement tokens or source data.
Exit status is 0 on success, 1 for store failures and 2 for invocation errors.
Before any store is opened, each selected store checks everything its erasure
would open: the files it reads or rewrites (including a session directory's
`.sessions.lock`, every session file and SQLite `-wal`/`-shm` sidecars), write
access to the directories its replacements are written to, and that a database
is a current-schema store of that flag's kind. A path of the wrong kind (a file
given as `--sessions-dir`, a directory or FIFO where a file belongs) or one that
cannot be read or written is an invocation error, as is a PostgreSQL store that
cannot be reached or whose merge records or staged entries this connection may
not update (a
missing privilege, a read-only server or a replica): no store is opened, changed
or migrated. Start the application once to migrate an older
database before running maintenance.
A failed store has a `null` count because partial changes may have happened;
other stores are still processed. Repair any reported store failure and rerun
with the same inputs: already replaced records count as zero. Damaged history,
session or layer records are reported as failures. The operation does not coordinate
backups, external copies or future writes.

![Recent activity panel](images/recent-activity.png)
*The activity panel's Session tab, with a readable description per action and an
**Undo** button on your own latest undoable action.*

#### Session tab

Every annotation or canvas change you or a collaborator makes in the current
session appears here as a plain-language entry — "Created a sticky note",
"Moved \"Acme Corp\"", "Rotated a shape", "Raised the layer of a shape" — with
who did it (your own actions are marked *(You)*) and when. The entry names what
actually changed: moving an annotation reads as a move and changing its layer as
a layer change, distinct from locking or unlocking it.

- **Undo** appears only on *your own* most recent undoable action — you can
  never undo someone else's change. The same action is also available as
  **Undo my last action** above the list. The one exception is the AI
  assistant's changes (marked *via MCP*): the **Undo** link on the assistant's
  chat reply reverts them.
- If the item you are trying to undo has changed since (someone else edited it,
  or you did something else to it first), undo fails with a clear conflict
  message instead of silently overwriting that later change.
- If someone else currently has that item selected, undo waits rather than
  reaching through them: you are told to try again in a moment, and it works
  once they click away. This one is temporary — unlike the conflict above, the
  action stays undoable.
- Session activity is kept for 7 days with separate 500-record budgets for node membership and other actions per session,
  whichever comes first — it is not a permanent record.

#### Graph tab

The graph tab lists graph changes newest-first, with an **AI** badge on changes
made by an agent. Each entry shows:

- **What happened** — node or connection created, updated, or deleted.
- **When** — a relative time (e.g. "5 min ago") with the exact date and time
  underneath.
- **Which item** — the entity's type and name (or ID).
- **Where it came from** — the origin of the change (for example `web-ui` or
  `mcp`), shown as *via …*.
- An **AI** badge when the change was made by an AI agent rather than a person.

For an update, a compact **before → after** diff lists the fields that changed.
Use **Load more** at the bottom to page further back through the history, and the
refresh icon in the header to reload from the top (it reloads whichever tab is
open). This view never changes the graph — it is purely for looking back at what
happened.

History is also available per item: double-click a node (or open a connection's
editor) and switch to the **History** tab to see only that item's changes. When a
standalone graph has no recorded history yet, the panel simply shows that there is
no activity.

### Settings dialog

The settings that previously lived directly in the app menu are now in the
**Settings** dialog, opened from the bottom of the session menu.

#### Color scheme

Choose **Dark**, **Light**, or **As device** under Appearance. Dark is the default;
the choice is saved in this browser. As device follows changes to the device setting.

#### Version

The bottom of the dialog shows the running application version, followed by the
short build commit in parentheses when the image was built with one; it reads
"unknown" if the build carries no version.

#### Graph statistics

Below the appearance settings, your display name and language, the dialog says how many
nodes and connections the graph has, with a bar of node-type colours sized by count and
the three largest types. If there are more types, **and N more** opens a full node-type
statistics dialog.

#### Node types and connections

**Node types and connections** opens an interactive, read-only view of the graph's active
schema — the node types and relationship types this deployment is configured with,
rendered as a map you can pan and zoom. Pick a node type to read in plain words what it
can connect to (for example "aim for · Goal"), which types can connect to it, and what any
node may do; its description, fields and current node count are shown too. With many node
types (it is laid out for 30 and more) the map places them on several rings and shows
connection names only for the picked type. Relationship types with no configured
source/target rule are listed separately rather than drawn to every node type. A **Table**
tab presents the same information as two accessible data tables, for keyboard and screen
reader use or a quick text scan.

The **Warnings** tab checks the graph's content against the metamodel each time you open
it, within what you are allowed to see. **Should be fixed** lists connections between types
the metamodel does not allow, and nodes and connections whose type is not in the metamodel. **Worth a look** lists nodes of the same type
that share a name or alias, nodes without a description and nodes without connections; these
can be intentional. A deployment can switch single checks off.

When the assistant is available you can select up to 20 warnings and choose **Get suggested
fixes**. The assistant looks them up and suggests the smallest change for each. Where staged
sessions are available it makes the changes in a staged session, a new one if you are not
already in one, where you review and merge them as usual. Otherwise it only describes the
changes, and makes them after you say yes. It never deletes a node while suggesting: for nodes
that share a name it tells you which one it would keep.

This view never lets you change the schema — editing the
metamodel is not part of the open-source core.

#### Appearance

The dialog starts with appearance. Every choice applies and is saved at once.

| Option | Effect |
|--------|--------|
| **Show node preview popup** | Toggle the hover info popup that previews a node's details. Turn it off if the popup gets in the way. |
| **Show minimap** | Toggle the minimap overlay in the bottom-right corner of the canvas |
| **Edge intensity** | A slider setting the baseline visibility for every connection in this session. A new session starts at 40 %; a session saved before this setting existed keeps full strength. The connections of a selected or hovered node are always drawn at full strength, even dimmed ones. Otherwise, dimmed connections (see [2.4](#24-right-click-context-menu)) render below this baseline — lowering it fades the whole graph's connections together, while dimming still singles out specific ones underneath that. |
| **Assistant panel open** | Toggle the chat panel between expanded and collapsed. Your choice is remembered in the browser and used every time you return, overriding this deployment's configured startup default. Click **Reset to default** underneath to forget your choice and go back to that default. |
| **Command box only** | Off by default. When on, the separate search bar, the search box on an empty canvas and the add-node and view buttons are hidden (on a phone, the **Search** and **Create** slots), and you search, create and run actions from the chat input with **@** and **/** (see [4.1](#41-asking-questions)). The session menu, Settings and the annotation tools stay where they are. The choice is saved for your account, so it follows you when you sign in and never applies to another user of the same browser; it needs you to be signed in, and is shown only when the assistant is available. Where the installation has a sign-in page, a **Sign in** link under the option takes you there and back; where sign-in is handled outside the app by your deployment (for example a single sign-on gateway), the option says so instead of offering a link; where it has no sign-in, the option explains that the setting is saved per signed-in user and that an administrator can enable sign-in, and stays off. If saving fails, your previous choice stays in effect and the dialog says so. Turning it off brings the hidden controls back at once. |

#### Your presence

| Option | Effect |
|--------|--------|
| **Display name** | The name shown to other people collaborating in the same session (see [Collaborating in a session](#51-collaborating-in-a-session)). Leave it empty to appear as a numbered guest. |

#### Language

The UI is temporarily English-only; the language switcher is not shown in
Settings while this is in effect.

The AI assistant always responds in the language you write in, regardless of the
UI language.

#### Export graph

**Export graph** downloads the graph you can see as a JSON file. By default
everyone who can read the graph may export it, and the action sits above
**View**. An installation can restrict export to administrators; the action then
moves into an **Admin** section, shown only to users the installation grants the
admin role.

#### Log out

**Log out** at the bottom of the dialog signs you out. It is shown only when the
installation uses sign-in.

---

<a id="53-staged-sessions-review-before-it-reaches-the-graph"></a>

### 5.3 Session layer

A session layer holds changes in the session, visible to its participants and
saved until someone adds them to the shared graph or discards them. It can stay
in the session as long as needed. Availability and access depend on the installation.

**Starting a session.** Choose **Shared graph** to write directly, or **Session
layer** to keep changes in the session. A direct session can also switch to a
session layer through the header. Once a session has a layer, it cannot switch
back; start a new session to write directly again. Opening a session link keeps
that session's existing mode.

**Seeing the layer.** The header marks the session layer and shows a count.
Layer nodes and connections have a second sheet and a label identifying their
state. Recent sessions also show a layer badge when changes are present. On
opening such a session, a notice explains that the changes are saved here.

![Session layer bar and markers](images/staged-session.png)
*The session layer mark and a node changed in the session.*

![Session layer badge in recent sessions](images/staged-session-recents.png)
*A recent session with changes in its layer.*

**Adding to the shared graph.** Select the header mark to open the panel. Pick
what is ready; unselected changes stay in the session. Conflicts appear first
and need a decision. A connection is described by its endpoint names; an
unknown name is shown as a question mark. The panel shows changed values and
can show further details, including who made each change: the signed-in name of
whoever last changed it in the session, or their user id when no name is
known. **Keep all here** closes it without discarding changes.

![Add changes to the shared graph](images/staged-review.png)
*The add-to-graph panel, including a conflict with the graph's newer value.*

Selecting a connection also selects the new nodes it needs; deselecting a node
also deselects dependent changes. A function run's checkbox selects its changes
together. Adding applies the selected changes as one step. If an entry changed
since selection, it must be selected again. Retrying after a lost response does
not apply the same addition twice. To discard selected changes, open **More
actions** and confirm; the shared graph is not changed. If the response is lost,
the panel checks whether the changes remain in the session.

While a session's mode loads, edits wait; **Retry** checks again if loading
fails. Attachments are stored immediately. Deleting a session also discards its
layer changes, as the confirmation explains. A replacement session retains a
layer when one is available and permitted.

## 6. Federation — searching across multiple graphs

When the application is connected to one or more remote graphs, a **depth selector**
appears next to the minimap in the lower-right corner of the canvas.

| Depth | What is searched |
|-------|-----------------|
| 0 | Local graph only |
| 1 | Local + directly configured remote graphs |
| 2+ | Local + graphs reachable via configured remotes |

**Federated results** are visually distinguished in search results and the graph:
- Node labels show `<GraphName>: <NodeName>` when results come from a remote graph.
- Federated nodes have a provenance badge indicating their source graph and distance.

Changing the depth only affects your current search and view — it does not change
what is permanently stored in the local graph.

**Opening a result in the graph that owns it:** a search result from a remote graph
carries a small "open in source graph" button at the right-hand end of its row, and the
same action appears as **Open in source graph** when you right-click such a node on the
canvas. Both open the node in its own graph in a new tab, so the session you were in
stays open behind it. Going from a search result also carries your current search text
across; going from the canvas does not, because there is no search in progress there.

Clicking the result itself is unchanged — it still brings the node onto your current
canvas. Double-clicking a node still opens its detail dialog. Teleport is always an
explicit, separate action.

Four cases are handled explicitly:

| What you see | What it means |
|---|---|
| A confirmation before the tab opens | The source graph runs on a separate installation, so you are leaving this one |
| "You do not have access to this node's source graph" | Your access does not include that graph. Nothing about it is revealed |
| "&lt;Graph&gt; cannot be reached right now" | The graph is unknown, offline, disabled, or has no usable address for its interface |
| "This node is already in the current graph" | The node is local, so there is nowhere to travel to |

Arriving from a teleport, the app opens the node named in the link as a card link does (see [section 5](#5-session-menu-and-settings)), tells you which
graph you came from, and — when the link carries search text — puts it back in the search
box.

**Node adoption:** If you want to permanently link a local node to an entity
from a remote graph, right-click the federated node and choose **Adopt** (if available).
This creates a local copy with an `ADOPTED_FROM` reference to the original.

---

## 7. Interactive guides

The app includes step-by-step guided tours triggered via URL parameter or by the
AI assistant.

**Start a guide via URL:**
```
https://your-app/web/?guide=first_intro
```

**Start a guide via the assistant:**
> *"Start the introduction guide."*

Guides show one step at a time in a box beside what the step points at, with a
heading, the text, **Next**, **Stop** and how far along you are ("3 of 8"). A
guide can have any number of steps. Use **Next** / **Enter** to advance,
**Stop** / **Escape** to leave.

Available built-in guides are configured in `schema_config.json` under
`presentation.guides`. Administrators can add custom guides without code changes.
Each step has a `type` (`tooltip`, `input` or an action such as `search_nodes`,
`focus_node` or `fill_chat_input`), `text`/`text_sv`, an optional
`title`/`title_sv` heading, and a `target`:

| `target` | Points at |
|---|---|
| `center` (default) | Nothing; the box sits in the middle |
| `header`, `search`, `toolbar`, `chat`, `canvas` | That part of the app |
| `node:<id>` | The node with that id, ringed, panned into view if needed |
| `type:<NodeType>` | The first node of that type on the canvas (`type:*`: of any type) |

A node target only finds nodes on the canvas, so put a `search_nodes` step
before it when the node may not be shown yet. A node that is not there, or any
target the app does not know, leaves the box in the centre. Without an assistant,
steps that need one (target `chat`, or the `fill_chat_input`, `minimize_chat`,
`maximize_chat` and `toggle_chat` actions) are skipped, and a guide made only of
such steps does not start. Existing guides work unchanged.

---

## 8. Connecting external AI tools via MCP

The application exposes its graph operations as a **Model Context Protocol (MCP)**
server. This lets external AI assistants (Claude, ChatGPT, Open WebUI, etc.)
interact with the graph directly — search, read, and write nodes — from their own
interface.

### 8.1 Available MCP tools

| Tool | Description |
|------|-------------|
| `search_graph` | Search nodes by query string |
| `get_node_details` | Get full details for a specific node |
| `get_related_nodes` | Get nodes connected to a given node |
| `find_similar_nodes` | Find nodes with similar names/descriptions; a node whose name or alias matches exactly comes first |
| `add_nodes` | Add new nodes and edges |
| `create_agent` | Create an enabled Agent with its internal subscription |
| `create_event_subscription` | Create a subscription for a public HTTP(S) webhook |
| `create_skill` | Create reusable instructions with content and when-to-use guidance |
| `create_active_knowledge_collection` | Create a collection with a unique kiosk short name |
| `create_collection_response` | Store answers linked to a collection by ID |
| `update_node` | Update node properties |
| `delete_nodes` | Delete nodes by ID |
| `describe_graph` | Describe visible graph content and relationship patterns, plus the coverage description when one is configured |
| `get_graph_stats` | Get summary statistics about the graph |
| `list_content_warnings` | List content that breaks the metamodel or looks unfinished |
| `preview_graph_merge` | Preview what merging a small graph document into the graph would add, overwrite, skip or reject — writes nothing (see [DATA_MANAGEMENT.md](DATA_MANAGEMENT.md#previewing-a-merge-import)) |
| `save_session_view` | Save a session at a specified revision and return its link |
| `get_capabilities` | Discover what the server supports |
| `connect_to_visualization_session` | Check that a session ID resolves, and whether a client is connected to it |
| `summon_session_viewport` | Move everyone connected to a session to one region of the canvas — given as bounds or as a set of node ids — the same as **Bring everyone here** |
| `show_graph_widget` | Show matching nodes as an interactive graph inside the chat (see [8.5](#85-interactive-graph-inside-the-chat)) |

Each dedicated create tool takes a `config` object. For example,
`create_skill(config={"name": "Review", "content": "Check consistency.",
"when_to_use": "When reviewing graph changes"})` creates a usable Skill.
These writes use the UI's create authorization
path and respect a bound session's staged write mode. Their schemas describe the
required fields; invalid configurations are rejected before any nodes are added.

### 8.2 Connecting

The MCP endpoint is available at:

```
https://your-server/mcp
```

Legacy SSE clients (older MCP protocol) can use:
```
https://your-server/mcp/sse
```

**A shorter tool list:** Add `?tools=core` to either address to list only the
tools for reading and editing nodes and edges, about 20 instead of more than 80:

```
https://your-server/mcp?tools=core
```

Use it with a client that loads every tool definition up front or limits how many
tools it accepts. Sessions, annotations, layout, templates and the in-chat graph
need the full list, which is what you get without the parameter. The short list
saves context; it does not restrict what the connection is allowed to do.

If the server sits behind the OAuth gateway and sign-in fails with `invalid_target`,
the client asks for access to the whole address including the parameter, which the
gateway does not accept. Use the address without it in that client.

**SSPCloud users:** See [SSPCloud-setup.md](./SSPCloud-setup.md) for step-by-step
instructions on connecting from Claude or ChatGPT.

**Authentication:** If `MCP_BASIC_AUTH=true` is configured server-side, the MCP
endpoint requires Basic Auth credentials. The web GUI and REST API remain unprotected
in this mode (suitable for Cloud Run + IAP deployments).

### 8.3 Live visualization control via session ID

Each session has a **session ID**, shown in the top bar next to the application
title (e.g. `3953-2493`) and reflected in the page URL (`?session=3953-2493`). The
ID targets a shared, server-stored session: an external AI connected via MCP can
use it to push results directly into that session's canvas — in real time, while
you watch — and anyone who opens the same URL or connects by ID sees the same
content.

![External AI controlling the canvas via session ID](images/mcp-session-control.png)
*ChatGPT with the graph's MCP tool connected. The user tells it "Use session-id 3953-2493 — show the international statistical organisations here." The AI calls MCP tools and the nodes appear live in the browser on the right.*

**How it works:**

1. Open the app in your browser — note the session ID in the top bar.
2. In your external AI assistant (Claude, ChatGPT, etc.), connect to the MCP server.
3. Tell the assistant the session ID and what you want to see:
   > *"Use session-id 3953-2493. Show the international statistical organisations."*
4. The assistant calls `connect_to_visualization_session` with your session ID, then
   uses tools like `search_graph` and `get_related_nodes` to fetch data and push the
   result to your browser window.

The canvas updates in real time — nodes appear, edges are drawn, and the layout
adjusts automatically, all driven by the external AI without any manual work in
the browser.

When the assistant **arranges** the view — laying nodes out as a left-to-right
flow, a grid, or swimlanes — the whole batch glides smoothly into place rather
than jumping node by node, and a small *"Assistant is arranging the view…"* badge
appears at the top of the canvas while it moves. You can keep dragging a node
during an arrange; the assistant's layout leaves whatever you are holding
untouched. If your system is set to **reduce motion**, the nodes snap straight to
their final positions instead of animating.

**Use cases:**

- Use a powerful external assistant (e.g. a model with extended context or web access)
  to drive complex graph explorations while you observe and interact in the browser.
- Combine natural-language queries from one AI with graph navigation in another tool.
- Share your session ID with a colleague who can then direct the visualization from
  their own AI assistant, in a collaborative session.

### 8.4 External pulse triggers

Beyond AI-driven control, any external system can make a single node **pulse** —
briefly glow, grow, or run a marker around its border — to draw your attention to
a live event, such as a new customer registering or a new dataset version being
created.

**How it works:**

1. In the session menu (**☰**), open the **⋮** menu on the session you are
   currently in and choose **Copy pulse-trigger URL**. This copies a dedicated,
   authenticated trigger URL to your clipboard.
2. Configure an external system (a webhook, an automation, a small script) to send
   an HTTP `POST` to that URL when its event fires, with a JSON body naming the
   node to react:

   ```json
   { "node_id": "customer-42", "style": "glow" }
   ```

   `style` is optional (`glow`, `grow`, or `marker`; defaults to `glow`), as are
   `color` and `duration_ms`.
3. The named node pulses in your open visualization the moment the URL is called —
   and for everyone sharing the session.

The URL carries a secret token scoped to the live session, so only systems you
hand it to can trigger a pulse. Choosing **Copy pulse-trigger URL** again issues a
fresh token and **revokes** the previous URL. The token lives only as long as the
session, so a trigger URL stops working once the session ends. If your system is
set to **reduce motion**, a triggered node shows a static highlight instead of an
animation.

### 8.5 Interactive graph inside the chat

Chat clients that support interactive MCP UI (the MCP Apps standard, implemented
by Claude and ChatGPT) can show the graph directly in the conversation. Ask the
assistant to *show* or *visualize* something — e.g. *"Show me the actors working
on data strategies as a graph"* — and it calls `show_graph_widget`. The client
renders a small graph canvas in the chat with the matching nodes and their
connections. In the canvas you can search again and expand a node's neighbours;
those calls go through the same MCP connection, so they see exactly what your
account may see.

Clients without interactive UI support get the matching nodes and edges with
canvas fields. Use node details for the full record.

---

## 9. On a phone

On a phone-sized screen (roughly 768 px wide and below) the canvas swaps its
desktop chrome — the header, search bar, toolbar, chat panel and session
menu — for a layout that fits a thumb.

**Navigation.** A compact top bar replaces the desktop header, and a six-slot
bottom navigation bar replaces the toolbar and the hamburger menu (four slots,
without **Search** and **Create**, when **Settings → Command box only** is on):

| Slot | Effect |
|------|--------|
| **Graph** | Closes any open panel and returns to the full-screen canvas |
| **Search** | Opens the graph search in a sheet that slides up from the bottom |
| **Create** | Opens the node-type picker in the same bottom sheet, for adding a
graph node (an Actor, Initiative, and so on) |
| **Annotate** | Opens the annotation toolbox — notes, text, labels, shapes,
icons, vote dots, heat maps, images and freehand drawing — in its own bottom
sheet. Kept as a separate slot from **Create** on purpose: an annotation is a
mark on the canvas, not a graph node, and the two creation flows stay visually
and behaviorally distinct even though both live behind the same style of
sheet |
| **Chat** | Opens the AI assistant (only shown when it is available) |
| **Menu** | Opens the session menu — the same panel described in
[section 5](#5-session-menu-and-settings), as a full-width overlay with a
dimmed scrim behind it on a phone, rather than the narrower panel desktop
uses. Tap the scrim, tap the **✕**, or press **Escape** to close it. |

Only one of these is ever open at a time — opening one closes whatever else was
open, so the canvas is never covered by more than one panel at once. On a phone
the annotation toolbox is *only* reachable through the **Annotate** slot; unlike
on desktop, it does not also float over the canvas as a small always-visible
strip, so it never competes with the bottom navigation for space.

**Editing an existing annotation on a phone.** Tap an annotation to select it, then tap
the small **✎ Edit** button that appears on it. That opens its property editor — colour,
opacity, rotation, layer, duplicate, delete, and whatever else that kind offers — in a
seventh sheet, laid out full-width for a thumb the same way the Annotate sheet is, and
subject to the same "only one panel open" rule as everything else in the list above
(opening it closes Annotate/Search/Create/Chat/Menu, and opening any of those closes it).
It has no bottom-nav slot of its own — it only opens contextually, from the annotation's
own Edit button, since it always needs an annotation to edit.

**Canvas controls.** The desktop zoom cluster is replaced by a compact pill in
the bottom-right corner with four touch-sized buttons: **zoom in**, **zoom out**,
**fit whole graph**, and **focus**. The minimap is not drawn at this width even
if you have switched it on under Settings — it would cover a large share of the
screen. Switching back to a wider screen restores the desktop controls and your
minimap setting; nothing is changed permanently.

Fitting the graph also frames it more tightly than on desktop, so a fitted graph
fills the screen instead of sitting in a wide margin.

**Focus view.** A large graph is hard to read on a phone, so you can narrow the
canvas to one node at a time:

1. Tap a node to select it. The **focus** button (◎) in the pill becomes active.
2. Tap **focus**. The canvas now shows only that node and the nodes directly
   connected to it, arranged in a ring around it.
3. Tap the same button again to return to the whole graph.

The focus view is a lens, not an edit. Leaving it puts every node back exactly
where it was, including nodes inside groups, and your notes, labels and arrows
come back with them — they are set aside while you are focused so the view frames
the ring rather than an annotation parked elsewhere on the canvas. The focus
layout itself is never saved: while you are focused, the canvas saves the view
you focused *from*, so an autosave or a session switch records your real layout
rather than the temporary one.

Because annotations are set aside, you cannot add a note, label or arrow while
focused — leave the focus view first. Everything else works as usual.

Focus needs a single node selected; it is not offered for notes, labels, arrows
or groups. The canvas returns to the full graph on its own if the node you are
focused on is removed, if you switch to another session, or if the screen stops
being phone-sized — turning a phone to landscape ends the focus view rather than
leaving you in it without the controls to get out.

---

## Appendix: Keyboard shortcuts

| Shortcut | Action |
|----------|--------|
| **Delete** | Delete selected node or edge |
| **Enter** (chat) | Send message |
| **Escape** | Cancel guide / close dialog |
| **Esc × 2** | Clear the canvas (remove all nodes from view). This always asks first; the dialog says what leaves the canvas and that the nodes stay in the graph, and **Keep it** cancels. On a **locked** visualization it does nothing (unlock it, or use the clear button, which asks with a stronger warning). |
| **Ctrl+Z** / **Cmd+Z** | Undo your latest eligible canvas action, including pen strokes |
| **Ctrl+Shift+Z** / **Cmd+Shift+Z** / **Ctrl+Y** | Redo your most recently undone canvas action |
| **Space + drag** | Pan the canvas |
| **Scroll wheel** | Zoom in/out |
| **Ctrl+Shift+F** / **Cmd+Shift+F** | Start or leave presentation mode (Escape also leaves it) |

---

## Appendix: Screenshot checklist

Screenshots for this guide are saved to `docs/images/` in PNG format.

| Filename | Status | What it shows |
|----------|--------|---------------|
| `ui-overview.png` | ✓ | Full app with graph, toolbar, search, and chat panel |
| `nodes-and-connections.png` | pending | A few nodes of different types with quiet connections, one node selected with its own connections at full strength |
| `toolbar.png` | ✓ | Left toolbar with node type icons |
| `create-node.png` | ✓ | Create node dialog with fields filled in |
| `create-edge.png` | ✓ | Canvas showing edge creation in progress |
| `context-menu.png` | ✓ | Right-click menu on a node, custom action visible |
| `search.png` | ✓ | Search bar with dropdown results |
| `chat-panel.png` | ✓ | Chat panel with a multi-turn conversation |
| `node-proposal.png` | pending | Node proposal dialog with similarity matches |
| `node-marking.png` | pending | Canvas with colour marking dots and legend |
| `document-upload.png` | ✓ | Chat after file upload with extracted entity proposals |
| `hamburger-menu.png` | ✓ | Session menu (☰) — left panel with session navigation and Settings entry |
| `recent-activity.png` | pending | Recent activity panel (right side), Session tab: entries with an Undo button and an actor badge |
| `create-agent.png` | ✓ | Create Agent dialog with all configuration sections |
| `skills.png` | ✓ | Chat panel bottom showing active skill and selected nodes |
| `mcp-session-control.png` | ✓ | External AI (ChatGPT) controlling the canvas via session ID |
| `session-summon-notice.png` | pending | Summoned collaborator's canvas with the "… brought you here" notice and its Return button; top bar showing the Bring everyone here button |
| `federation-depth.png` | pending | Canvas depth selector (requires federation-enabled instance) |
| `mobile-canvas-controls.png` | pending | Phone viewport with the compact zoom/fit/focus pill in the bottom-right corner |
| `mobile-focus-view.png` | pending | Phone viewport in focus view — one node ringed by its direct neighbours |
| `mobile-bottom-nav.png` | pending | Phone viewport showing the compact top bar and the six-slot bottom navigation |
| `mobile-create-sheet.png` | pending | Phone viewport with the Create bottom sheet open over the canvas |
| `mobile-annotate-sheet.png` | pending | Phone viewport with the Annotate bottom sheet open, showing the expanded annotation toolbox grid |
| `mobile-session-menu.png` | pending | Phone viewport with the session menu open as a full-width overlay and scrim |
| `metamodel-explorer.png` | pending | Metamodel explorer network view with a node type selected and its detail panel open |
| `annotation-reference-tiles.png` | pending | Canvas with reference tiles for a session, a web page and supporting material, plus one in its broken state |
| `staged-session.png` | pending | Canvas in a staged session: the dashed Staged session bar with its pending count, and a node with a dashed amber border and a "Staged: changed" badge |
| `staged-review.png` | pending | Staged changes review with one Ready change and one Conflict showing Before / This session / Graph now values and a resolution chosen |
| `node-attachments.png` | pending | Node detail dialog, Details tab: Attachments section with two files, the Attach file button and the limits hint |


### Reading attached files with tools

Attachment read tools can list files on a node, read text with page or other
locators, and search files on up to 20 nodes. Returned passages identify the node,
attachment, filename and locator for citations. Files reported as unreadable,
truncated or skipped are not evidence that a topic is absent. Images have no OCR.
Access depends on the instance switch, the caller's grant and node visibility.
See the [attachment security boundary](../backend/DEVELOPMENT.md#node-attachments)
before enabling these tools for an assistant or Agent.

Assistant and kiosk Markdown replies load only inline `data:image/` images.
Other images show their alt text and URL without loading them. Link targets
are visible, with links to another origin marked as external.

### Operator-written graph functions

Operators can enable short Python functions that read and update the graph through
restricted tools. Invoke an enabled function with the manual REST endpoint or
`python -m backend.functions.cli`; see [the development guide](../backend/DEVELOPMENT.md#manual-user-functions)
for configuration and request examples. Calls use the authenticated actor's graph
permissions. Repeating an idempotency key returns the same run record; use a new
key for a new run. If the function is already running, another invocation is
rejected as busy. Function records share agent run-history retention. Writes made
before a failed or timed-out run remain in the graph.

Webhook credentials can be minted, rotated and revoked through the function API.
The token is shown only on mint or rotation; save it securely. A graph-admin
authorization hook is required. Webhook invocation is not yet available.

Version 4 functions can write into a staged session when the caller supplies
that session on the manual invocation. Their changes stay in the session until
reviewed and merged; see the [function contract](USER_FUNCTION_CONTRACT.md#version-4-session-staged-writes).

Graph-change triggers can group bursts into bounded batches with contract version 7.
Set a debounce window and batch size in the trigger; events are delivered when
the window expires or the batch fills. See the [function contract](USER_FUNCTION_CONTRACT.md#version-7-graph-change-batching)
for limits and the invocation envelope.

### Inbound user-function webhooks

An administrator of the bound graph can enable an external function call using
its webhook settings. Set `FUNCTION_WEBHOOKS_ENABLED=true` on the instance,
mint a function token for the graph, then set `enabled` through the function's
webhook-settings endpoint. Send a JSON input object with the token as a Bearer
Authorization header. The token is shown only on mint or rotation; keep it
secret. The optional `allow_write` switch trusts the external caller to trigger
writes with the function's enabled grants and the system actor's graph access.
Leave it off for read-only webhooks. See [the function contract](USER_FUNCTION_CONTRACT.md#version-2-inbound-webhooks) for limits.
