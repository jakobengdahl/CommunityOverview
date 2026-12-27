#!/usr/bin/env python3
"""Run a demo graph that can be reset, saved as a named version and recreated.

    python scripts/demo_graph.py start            # serve the demo graph locally
    python scripts/demo_graph.py save spring-demo # keep the current state
    python scripts/demo_graph.py reset            # back to the config/demo seed
    python scripts/demo_graph.py reset spring-demo
    python scripts/demo_graph.py list

Everything happens inside a workspace directory of its own (default
``data/demo``), recognised by a marker file. No command reads GRAPH_FILE or
any other storage setting, so a reset cannot reach the graph of a normal
instance. See docs/DEMO_GRAPHS.md.
"""

import argparse
import fcntl
import hashlib
import json
import os
import re
import shutil
import signal
import subprocess
import sys
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, Iterator, List, Optional

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT))

SEED = "seed"
SEED_GRAPH = REPO_ROOT / "config" / "demo" / "graph.json"
SEED_SCHEMA = REPO_ROOT / "config" / "demo" / "schema_config.json"
MARKER = ".demo-workspace.json"
MANIFEST = "manifest.json"
AUTOSAVE_PREFIX = "autosave-"
NAME_PATTERN = re.compile(r"[a-z0-9][a-z0-9-]{0,63}")

# uvicorn with .env loading off, on every python-dotenv version the app allows.
SERVER = (
    "import dotenv; dotenv.load_dotenv = lambda *a, **k: False; "
    "import uvicorn; uvicorn.main()"
)
# What the server process needs from the shell; nothing that configures the app.
INHERITED_ENV = (
    "PATH",
    "HOME",
    "USER",
    "LOGNAME",
    "LANG",
    "LC_ALL",
    "LC_CTYPE",
    "TMPDIR",
    "VIRTUAL_ENV",
    "PYTHONPATH",
    "HTTPS_PROXY",
    "HTTP_PROXY",
    "NO_PROXY",
    "SSL_CERT_FILE",
    "REQUESTS_CA_BUNDLE",
)
# The assistant's settings, taken from the shell or the repo's .env, so a demo
# can show it answering.
LLM_ENV = (
    "LLM_PROVIDER",
    "LLM_MODEL",
    "LLM_MAX_TOKENS",
    "LLM_ENABLE_THINKING",
    "ANTHROPIC_API_KEY",
    "OPENAI_API_KEY",
    "OPENAI_BASE_URL",
    "OPENAI_MODEL",
    "OPENAI_TOOL_CALLING",
)


class DemoError(Exception):
    """A command refused; nothing was changed."""


class DemoWorkspace:
    """One demo graph's working state (``live``) and its saved versions."""

    def __init__(self, root: Path, versions_dir: Optional[Path] = None):
        self.root = Path(root).absolute()
        self.live = self.root / "live"
        self.state = self.root / "state"
        self.versions_dir = (
            Path(versions_dir).absolute() if versions_dir else self.root / "versions"
        )
        # A reset replaces these directories, so versions cannot live in them,
        # nor beside them, where a version could take one of their names.
        if self.versions_dir.resolve() == self.root.resolve():
            raise DemoError("the versions need a directory of their own")
        for replaced in ("live", "live.new", "live.old", "state"):
            if self.versions_dir.resolve().is_relative_to(
                (self.root / replaced).resolve()
            ):
                raise DemoError(f"{self.versions_dir} is emptied by every reset")

    @contextmanager
    def locked(self) -> Iterator[None]:
        """Hold the workspace, creating it when its directory is new or empty.

        ``start`` holds it for as long as its server runs, and the server
        inherits the lock, so no command can replace files under a live server.
        """
        if not (self.root / MARKER).is_file():
            if self.root.exists() and (
                not self.root.is_dir() or any(self.root.iterdir())
            ):
                raise DemoError(f"{self.root} is not empty and not a demo workspace")
            self.root.mkdir(parents=True, exist_ok=True)
            _write_json(self.root / MARKER, {"format": 1})
        with open(self.root / "lock", "a") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise DemoError(
                    "the demo server (or another command) is using this workspace; "
                    "stop it first"
                ) from None
            self._lock_fd = lock.fileno()
            self._recover()
            yield

    def _recover(self) -> None:
        """Finish or undo a swap that was interrupted."""
        previous = self.root / "live.old"
        if previous.exists() and not self.live.exists():
            previous.rename(self.live)
        for leftover in (previous, self.root / "live.new"):
            shutil.rmtree(leftover, ignore_errors=True)

    def version_path(self, name: str) -> Path:
        if not NAME_PATTERN.fullmatch(name) or name == SEED:
            raise DemoError(
                f"{name!r} is not a version name; use lowercase letters, digits "
                f"and hyphens (and not {SEED!r})"
            )
        return self.versions_dir / name

    def versions(self) -> List[Dict]:
        """The saved versions' manifests, oldest first."""
        found = [
            json.loads(path.read_text(encoding="utf-8")) | {"name": path.parent.name}
            for path in self.versions_dir.glob(f"*/{MANIFEST}")
            if NAME_PATTERN.fullmatch(path.parent.name)
        ]
        # A shared directory may hold other tools' manifests too.
        found = [m for m in found if {"saved_at", "based_on", "nodes"} <= m.keys()]
        return sorted(found, key=lambda m: (m["saved_at"], m["name"]))

    def current(self) -> Optional[Dict]:
        """What the live state was made from, and whether it changed since."""
        if not self.live.exists():
            return None
        origin = json.loads((self.live / "origin.json").read_text(encoding="utf-8"))
        return {**origin, "changed": _digest(self.live) != origin["digest"]}

    def save(self, name: str, note: str = "") -> Dict:
        """Keep the live state as a version. An existing name is never replaced."""
        target = self.version_path(name)
        if target.exists():
            raise DemoError(f"version {name!r} exists; choose another name")
        if not self.live.exists():
            raise DemoError("there is no demo graph yet; run start or reset first")
        origin = json.loads((self.live / "origin.json").read_text(encoding="utf-8"))
        self.versions_dir.mkdir(parents=True, exist_ok=True)
        partial = self.versions_dir / f".{name}.partial"
        shutil.rmtree(partial, ignore_errors=True)
        shutil.copytree(self.live, partial)
        (partial / "origin.json").unlink()
        _fold_journal(partial / "graph")
        graph = _read_graph(partial / "graph" / "graph.json")
        manifest = {
            "format": 1,
            "saved_at": _now(),
            "note": note,
            "based_on": origin["source"],
            "nodes": len(graph["nodes"]),
            "edges": len(graph["edges"]),
            "sessions": len(list((partial / "sessions").glob("*.json"))),
        }
        _write_json(partial / MANIFEST, manifest)
        partial.rename(target)
        # The live state now is this version, so a reset need not autosave it.
        self._write_origin(self.live, name)
        return {**manifest, "name": name}

    def reset(
        self,
        source: str = SEED,
        graph: Optional[Path] = None,
        schema: Optional[Path] = None,
    ) -> Optional[str]:
        """Replace the live state with a version, the seed or a graph file.

        Unsaved changes are kept as an autosave version first, whose name is
        returned. The replacement is complete before the old state is moved.
        """
        fresh = self.root / "live.new"
        if graph is None and source != SEED:
            version = self.version_path(source)
            if not (version / MANIFEST).is_file():
                raise DemoError(f"there is no version {source!r}; see list")
            _read_graph(version / "graph" / "graph.json")
            shutil.copytree(version, fresh)
            (fresh / MANIFEST).unlink()
        else:
            graph_file = Path(graph or SEED_GRAPH)
            schema_file = Path(schema or SEED_SCHEMA)
            if not schema_file.is_file():
                raise DemoError(f"{schema_file} does not exist")
            document = _without_webhooks(_read_graph(graph_file))
            source = str(graph_file.absolute()) if graph else SEED
            for part in ("graph", "config", "sessions", "attachments"):
                (fresh / part).mkdir(parents=True)
            _write_json(fresh / "graph" / "graph.json", document)
            shutil.copyfile(schema_file, fresh / "config" / "schema_config.json")
            _write_json(
                fresh / "config" / "federation_config.json",
                {"federation": {"enabled": False, "graphs": []}},
            )
        self._write_origin(fresh, source)

        current = self.current()
        autosave = None
        if current and current["changed"]:
            stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S-%f")
            autosave = f"{AUTOSAVE_PREFIX}{stamp}"
            self.save(autosave, note=f"before reset to {source}")
        previous = self.root / "live.old"
        if self.live.exists():
            self.live.rename(previous)
        fresh.rename(self.live)
        shutil.rmtree(previous, ignore_errors=True)
        shutil.rmtree(self.state, ignore_errors=True)
        return autosave

    @staticmethod
    def _write_origin(live: Path, source: str) -> None:
        _write_json(live / "origin.json", {"source": source, "digest": _digest(live)})

    def serve(self, port: int) -> int:
        """Run the app on the live state until it is stopped."""
        self.state.mkdir(exist_ok=True)
        command = [sys.executable, "-c", SERVER, "backend.api_host.server:get_app"]
        command += ["--factory", "--host", "127.0.0.1", "--port", str(port)]
        # Open browser tabs hold event streams that would otherwise never end.
        command += ["--timeout-graceful-shutdown", "3"]
        server = subprocess.Popen(
            command,
            cwd=REPO_ROOT,
            env=server_env(self.live, self.state),
            pass_fds=(self._lock_fd,),
        )
        signal.signal(signal.SIGTERM, lambda *_: server.terminate())
        while True:
            try:
                code = server.wait()
                # Stopping it is how a demo ends, not a failure.
                return 0 if code in (-signal.SIGTERM, -signal.SIGINT) else code
            except KeyboardInterrupt:
                # Ctrl+C reaches the server too; wait for its clean shutdown.
                continue


def server_env(live: Path, state: Path) -> Dict[str, str]:
    """The environment for a server that can only see the demo workspace.

    Nothing else reaches it: SERVER switches the app's own .env loading off.
    """
    from dotenv import dotenv_values

    dotenv = dotenv_values(REPO_ROOT / ".env")
    env = {key: os.environ[key] for key in INHERITED_ENV if key in os.environ}
    env |= {key: os.environ.get(key) or dotenv.get(key) or "" for key in LLM_ENV}
    if not env["LLM_PROVIDER"]:
        openai_only = env["OPENAI_API_KEY"] and not env["ANTHROPIC_API_KEY"]
        env["LLM_PROVIDER"] = "openai" if openai_only else "claude"
    # An empty value is not "unset" to every reader of these.
    env = {key: value for key, value in env.items() if value}
    return env | {
        "CONFIG_PROFILE": "demo",
        "GRAPH_BACKEND": "file",
        "SESSION_BACKEND": "file",
        "ATTACHMENT_BACKEND": "file",
        "GRAPH_POSTGRES_DSN": "",
        "GRAPH_FILE": str(live / "graph" / "graph.json"),
        "EMBEDDINGS_FILE": str(live / "graph" / "graph.embeddings.bin"),
        "SESSIONS_DIR": str(live / "sessions"),
        "ATTACHMENT_DIR": str(live / "attachments"),
        # Fixed, so files saved in one workspace are found in another.
        "ATTACHMENT_NAMESPACE": "demo",
        "SCHEMA_FILE": str(live / "config" / "schema_config.json"),
        "GRAPH_SCHEMA_CONFIG": "",
        "FEDERATION_FILE": str(live / "config" / "federation_config.json"),
        "GRAPH_FEDERATION_CONFIG": "",
        "COMMUNITYOVERVIEW_TENANT_CONFIG_DIR": "",
        "GRAPH_STAGED_SESSIONS": "true",
        # A restored version's sessions are old by definition; keep them all.
        "SESSION_EMPTY_RETENTION_HOURS": "0",
        "IMPORT_JOBS_DB": str(state / "import_jobs.db"),
        "COMMUNITYOVERVIEW_PRIVATE_STATE_DIR": str(state / "private"),
        "AGENTS_ENABLED": "false",
        "AGENTS_RUN_HISTORY_DB": str(state / "agent_runs.db"),
        "AGENTS_GOVERNANCE_DB": str(state / "agent_governance.db"),
        "MCP_INTEGRATIONS": "",
        "COMMUNITYOVERVIEW_FUNCTIONS_ROOT": str(state / "functions"),
        "COMMUNITYOVERVIEW_FUNCTIONS_ENABLED": "{}",
        "COMMUNITYOVERVIEW_FUNCTIONS_WEBHOOK_GRAPHS": "{}",
        "COMMUNITYOVERVIEW_FUNCTIONS_SCHEDULE_GRAPHS": "{}",
        "FUNCTION_WEBHOOKS_ENABLED": "false",
        "AUTH_ENABLED": "false",
        "MCP_AUTH_ENABLED": "false",
        "BRAVE_API_KEY": "",
    }


def _fold_journal(graph_dir: Path) -> None:
    """Make graph.json complete when the server did not shut down cleanly."""
    journal = graph_dir / "graph.journal.ndjson"
    if not journal.exists() or not journal.stat().st_size:
        return
    from backend.core.storage_backends import FileGraphPersistenceBackend

    backend = FileGraphPersistenceBackend(
        graph_dir / "graph.json", staged_sessions=True
    )
    backend.load_graph_data()
    backend.checkpoint()


def _read_graph(path: Path) -> Dict:
    try:
        graph = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise DemoError(f"{path} is not a readable graph file: {exc}") from None
    if not isinstance(graph, dict) or not all(
        isinstance(graph.get(key), list) for key in ("nodes", "edges")
    ):
        raise DemoError(f"{path} has no nodes and edges lists")
    return graph


def _without_webhooks(graph: Dict) -> Dict:
    """Drop webhook subscriptions, so an exported graph cannot call its receivers."""
    dropped = {n["id"] for n in graph["nodes"] if n.get("type") == "EventSubscription"}
    graph["nodes"] = [n for n in graph["nodes"] if n["id"] not in dropped]
    graph["edges"] = [
        e for e in graph["edges"] if not dropped & {e["source"], e["target"]}
    ]
    return graph


def _digest(live: Path) -> str:
    """Identifies the state's content; derived files and the origin are left out."""
    digest = hashlib.sha256()
    for path in sorted(p for p in live.rglob("*") if p.is_file()):
        relative = path.relative_to(live).as_posix()
        if relative == "origin.json" or path.name.endswith(
            (".embeddings.bin", ".lock")
        ):
            continue
        content = path.read_bytes()
        if relative == "graph/graph.json":
            # The server stamps the file's metadata on every start.
            graph = _read_graph(path)
            content = json.dumps([graph["nodes"], graph["edges"]]).encode()
        if not content:
            continue
        digest.update(f"{relative}\0{len(content)}\0".encode())
        digest.update(content)
    return digest.hexdigest()


def _write_json(path: Path, value: Dict) -> None:
    path.write_text(
        json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _describe(manifest: Dict) -> str:
    line = (
        f"{manifest['name']}  {manifest['saved_at']}  {manifest['nodes']} nodes, "
        f"{manifest['edges']} edges, {manifest['sessions']} sessions"
    )
    return f"{line}  {manifest['note']}" if manifest["note"] else line


def _print_reset(source: str, autosave: Optional[str]) -> None:
    if autosave:
        print(f"unsaved changes kept as version {autosave}")
    print(f"demo graph reset to {source}")


def _parse_args(argv: Optional[List[str]]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Run, reset and save versions of a demo graph."
    )
    parser.add_argument(
        "--workspace",
        type=Path,
        default=REPO_ROOT / "data" / "demo",
        help="the demo's own directory (default: data/demo)",
    )
    parser.add_argument(
        "--versions-dir",
        type=Path,
        default=os.environ.get("DEMO_VERSIONS_DIR") or None,
        help="where versions are kept (default: DEMO_VERSIONS_DIR, else the workspace)",
    )
    commands = parser.add_subparsers(dest="command", required=True)
    start = commands.add_parser("start", help="serve the demo graph as it stands")
    start.add_argument("--port", type=int, default=8000)
    save = commands.add_parser("save", help="keep the current state as a version")
    save.add_argument("name")
    save.add_argument("--note", default="", help="what the version is for")
    reset = commands.add_parser(
        "reset", help="go back to the seed, a version or a graph file"
    )
    reset.add_argument("version", nargs="?", default=SEED)
    reset.add_argument("--graph", type=Path, help="a graph.json to start from instead")
    reset.add_argument("--schema", type=Path, help="its schema (default: config/demo)")
    commands.add_parser("list", help="show the versions and the current state")
    args = parser.parse_args(argv)
    if args.command == "reset":
        if args.graph and args.version != SEED:
            parser.error("give a version or --graph, not both")
        if args.schema and not args.graph:
            parser.error("--schema needs --graph")
    return args


def _run(args: argparse.Namespace) -> int:
    workspace = DemoWorkspace(args.workspace, args.versions_dir)
    if args.command == "list":
        for manifest in workspace.versions():
            print(_describe(manifest))
        current = workspace.current()
        if current:
            changed = "with unsaved changes" if current["changed"] else "unchanged"
            print(f"current: {current['source']}, {changed}")
        return 0
    with workspace.locked():
        if args.command == "save":
            print("saved " + _describe(workspace.save(args.name, args.note)))
        elif args.command == "reset":
            autosave = workspace.reset(args.version, args.graph, args.schema)
            _print_reset(args.graph or args.version, autosave)
        else:
            if not workspace.live.exists():
                workspace.reset()
            base = f"http://127.0.0.1:{args.port}"
            print(f"demo graph: {base}/web/  MCP: {base}/mcp  (Ctrl+C stops)")
            return workspace.serve(args.port)
    return 0


def main(argv: Optional[List[str]] = None) -> int:
    args = _parse_args(argv)
    try:
        return _run(args)
    except DemoError as exc:
        print(f"refused: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
