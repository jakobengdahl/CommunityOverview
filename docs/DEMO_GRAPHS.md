# Demo graphs: reset, save versions, recreate

`scripts/demo_graph.py` runs the app on a demo graph that can be put back to a
known state, worked in, saved under a name and recreated later: for customer
demos, simulations and recordings.

```bash
source venv/bin/activate      # the environment ./start-dev.sh sets up
npm run build:web             # once, so /web/ is served

python scripts/demo_graph.py start                 # serve it; Ctrl+C stops
python scripts/demo_graph.py save spring-demo --note "with the volunteer story"
python scripts/demo_graph.py reset                 # back to the config/demo seed
python scripts/demo_graph.py reset spring-demo     # back to a saved version
python scripts/demo_graph.py list                  # versions and current state
```

`start` serves the web app at `http://127.0.0.1:8000/web/` and MCP at
`http://127.0.0.1:8000/mcp` (`--port` moves both), so a person in the browser
and an AI client over MCP work in the same graph. The first `start` begins from
the `config/demo` seed; later ones continue where the last one stopped.

Stop the server before `save` and `reset`. Both refuse while it runs.

## What a version holds

The graph with its change history, the schema, the sessions (layout,
annotations, staged changes, templates) and node attachments. Session ids are
kept, so a link to a session opens the same view each time its version is
recreated.

A version is never overwritten: `save` refuses a name that exists. It is a plain
directory under `data/demo/versions/`, which git ignores. To share versions or
keep them under version control, point `--versions-dir` or `DEMO_VERSIONS_DIR`
at a directory elsewhere, such as a private repository. Delete a version by
deleting its directory.

## What a reset can and cannot touch

- It replaces only `live/` and `state/` in the demo workspace, `data/demo` by
  default. A directory that holds files and is not already a demo workspace is
  refused, and `GRAPH_FILE` and the other storage settings are never read.
  `data/active/` and any deployed instance are out of reach.
- Unsaved changes are kept first, as a version named `autosave-<time>`.
- The new state is complete before the old one is moved away, and an
  interrupted reset is undone by the next `start`, `save` or `reset`.

The server listens on this machine only, without sign-in. Agents, functions,
federation and integrations are off. The assistant uses the LLM settings from
the shell or the repo's `.env` when there are any. Webhook subscriptions are
left out of a graph loaded with `--graph`; one added during a demo does send.

## Other starting points

```bash
python scripts/demo_graph.py reset --graph other.json --schema other_schema.json
python scripts/demo_graph.py --workspace data/demo-two start --port 8001
```

`--graph` starts from any graph file, for example one `GET /api/export`
returned; without `--schema` it runs on the `config/demo` schema. `--workspace`
keeps a second demo beside the first.

## Recording a version

```bash
node tools/demo-recording/record.mjs create-and-connect \
  --seed data/demo/versions/spring-demo/graph/graph.json \
  --schema data/demo/versions/spring-demo/config/schema_config.json
```

The recorder takes the graph and schema from the version, not its sessions.
