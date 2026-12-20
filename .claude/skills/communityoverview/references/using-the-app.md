# Using the web app: how-tos

Open `<base>/web/` (e.g. `http://localhost:8000/web/`). The screen has a left
toolbar (create nodes, annotation tools), the graph canvas, a top bar (search,
session menu ☰, session ID) and the assistant panel on the right (shown only when
an LLM key is configured).

The first visit to an empty canvas shows a short **Getting started** card; reopen
it from ☰. Returning visitors instead get a card listing their recent sessions.

## Find something and put it on the canvas

1. Type in the search bar. Matching is fuzzy over names, aliases, descriptions,
   summaries and tags; case and accents do not matter.
2. **Enter** adds the highlighted result (the first by default); or click a result.
3. *No close matches* means nothing matched every word in a name, alias or type:
   pick with arrow keys or click, try a broader term, or ask the assistant.

Alternatives: in the chat input type `/find <name>` (or `/find type:Actor`), or ask
the assistant ("show the initiatives about open data").

## Explore neighbours

- Click **+** on a card to add the cards connected to it.
- Above the threshold (default 15 new cards) a dialog offers **Add all**, **Add the
  first 15**, or only selected relationship types.
- Double-click a card for its detail dialog (fields, connections, **History** tab).
- **Fit view** (frame button among the zoom controls) frames everything.

## Create and edit

- **Node**: click (or drag) a node-type icon in the left toolbar, fill in the form, **Save**.
- **Edge**: hover a card until its handle appears, drag to the target card, choose
  the relationship type.
- **Edit**: double-click → **Edit**. **Delete**: right-click → **Delete**, or select
  and press **Delete** (confirmation; at most 10 nodes at once).
- **Via the assistant**: "Add an initiative called …, run by …". It proposes nodes
  with duplicate detection and asks before adding.
- **From a document**: paperclip in the chat input → upload a PDF, Word (.docx) or
  text file; the assistant proposes extracted entities for you to confirm.

## Sessions: save, return, share

- Your canvas is a **session** stored on the server and saved automatically. Its
  ID is in the top bar and the URL (`?session=1234-5678-9012-3456`).
- **Share**: send the URL, or ☰ → hover the session → **⋮** → **Copy link**. Anyone
  opening it joins the same session; changes appear live and presence dots show who
  is there. Each person keeps their own pan and zoom; **Bring everyone here** moves
  everyone to your view.
- **Return**: ☰ → **Recent sessions** (named sessions by name, others by ID), or
  **Connect to session (via ID)**. A new session appears in the list once something
  is on its canvas.
- **Name / copy / delete**: ☰ → **⋮** on a session → **Name session**, **Create a copy**
  (layout and annotations copied; graph nodes stay shared), **Delete session**
  (removes it for everyone).
- **Start new session**: ☰ → **Start new session**.
- Guard against accidental clearing (**Esc × 2** clears the canvas): ☰ → **Lock visualization**.

The copied link uses the installation's public address when
`COMMUNITYOVERVIEW_PUBLIC_BASE_URL` is set, otherwise the address in your browser.

## Link to one card (deep link)

Right-click a card (or open its detail dialog) → **Copy link to this card**. The
link is `?session=<id>&node=<node-id>`: it opens the session, adds the card if
needed, centres it and opens its details. `?node=<node-id>` alone does the same in
a fresh session. A missing or inaccessible card shows "Card not found" and leaves
the canvas unchanged.

## Review changes before they reach the graph (staged sessions)

Available when the server runs with `GRAPH_STAGED_SESSIONS=true`.

1. ☰ → **Start new session** → **Staged session** (or switch a direct session with
   **Switch to staged…** in the header's pencil menu; this cannot be undone).
2. Edit as usual. Staged cards get a dashed amber border and a badge (*Staged: new*,
   *changed*, *deleted*); only people in this session see the changes.
3. Click the **Staged session** chip to review: per field, **Before**, **This
   session** and **Graph now**, with a status (Ready, Conflict, Gone from graph, Id
   taken, Missing endpoint).
4. Resolve anything not Ready (**Use this session's version**, **Keep the graph's
   version**, **Create as a new node**, or **Enter the values**), tick changes, then
   **Merge** (all ticked changes as one step) or **Discard**.

File attachments are not staged; they are stored at once.

## Use the command box

In the chat input:

- `@` plus two characters lists matching nodes, node types and templates. **Enter**
  inserts a mention the assistant can look up; **Ctrl+Enter** / **⌘+Enter** adds the
  node to the canvas instead.
- `/` lists commands (find, create, session, view, settings …), each opening the same
  dialog as its button. `/find <name>` puts a node on the canvas.
- **Tab** writes a suggestion into the input without running it; **Esc** closes the list.
- **Ctrl+K** / **⌘K** focuses the input from anywhere.
- **Settings → Command box only** makes the input the single place to search and
  create (`/Toggle command box only` switches it off).

## Present in a meeting

Start with the easel button in the header, ☰ → **Presentation mode**, or
**Ctrl+Shift+F** / **Cmd+Shift+F**. It hides toolbars, search and the assistant, shows
the session name as a title and fits the view. You can pan, zoom, select and use **+**;
editing is off. **Esc** or the corner button leaves and restores your previous view.

## Attach files to a node

For node types with `allows_attachments: true` in the schema: open the node's
detail dialog → **Details** → **Attachments** → **Attach file**. The hint shows the
server's limits (default 25 MiB per file, 10 files and 100 MiB per node). Click a
name to download; **Delete** asks for confirmation. Whether the assistant may read
attachment text depends on server switches that are off by default.

## Ask the assistant

- Ask in any language; it answers in yours. Write it as a question ("Which
  datasets are connected to …?") or a request ("show …", "add …").
- It changes your view only when you ask to see, show or add something; replacing
  the whole view always asks for confirmation on a card.
- **New conversation** under the input starts fresh.
- Use it to start guides: "Start the introduction guide" (or open `?guide=<id>`).

## Other useful places

- ☰ → **Recent activity**: undo for canvas actions, and an audit log of graph changes.
- ☰ → **Settings**: version, graph statistics, metamodel explorer, view settings,
  your display name, **Export graph** (JSON), **Log out** (when sign-in is on).
- Keyboard: **Delete** removes the selection, **Ctrl/Cmd+Z** undo,
  **Ctrl/Cmd+Shift+Z** redo, **Space + drag** pans, scroll zooms.
