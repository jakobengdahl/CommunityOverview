"""
Configuration for the App Host server.

Provides sensible defaults that can be overridden via environment variables
or by passing a custom AppConfig to create_app().
"""

import os
import hashlib
import json
from dataclasses import dataclass, field
from typing import Optional
from pathlib import Path


def _strict_bool(name: str, default: str) -> bool:
    """Read a ``true``/``false`` setting (any case); anything else is a startup error."""
    value = os.getenv(name, default).strip().lower()
    if value not in ("true", "false"):
        raise ValueError(f"{name} must be true or false")
    return value == "true"


@dataclass
class AppConfig:
    """Configuration for the app host server."""

    # Graph storage configuration
    graph_file: str = field(
        default_factory=lambda: os.getenv("GRAPH_FILE", "graph.json")
    )
    # Binary sidecar holding the node embedding vectors. Unset means "next to
    # the graph file", which is what a standalone deployment wants.
    embeddings_file: Optional[str] = field(
        default_factory=lambda: os.getenv("EMBEDDINGS_FILE")
    )

    # Mutation-history retention. The GraphHistoryStore library default is
    # unbounded, deliberately — an audit trail is not something a library should
    # silently truncate. The application picks the open-core policy here.
    #
    # HISTORY_MAX_EVENTS bounds the sidecar so it cannot grow without limit; 0
    # removes the count cap, which keeps every record unless HISTORY_MAX_AGE_DAYS
    # is also set. The default is generous so a typical deployment is not trimmed
    # on upgrade, but it is a cap rather than a promise: a sidecar already holding
    # more than this loses the excess on the first compaction.
    #
    # HISTORY_MAX_AGE_DAYS is opt-in and unset by default. "Delete records older
    # than X" is a retention policy an operator has to choose, not one to
    # inherit from a default.
    history_max_events: int = field(
        default_factory=lambda: int(os.getenv("HISTORY_MAX_EVENTS") or "100000")
    )
    history_max_age_days: Optional[float] = field(
        default_factory=lambda: (
            float(os.environ["HISTORY_MAX_AGE_DAYS"])
            if os.getenv("HISTORY_MAX_AGE_DAYS")
            else None
        )
    )

    # Shared-session store directory (one JSON file per session). Defaults to a
    # "sessions" directory next to the graph file when unset.
    sessions_dir: Optional[str] = field(
        default_factory=lambda: os.getenv("SESSIONS_DIR")
    )

    # Durable store backing graph.json import's background embedding jobs
    # (see backend/service/import_service.py). Defaults to an
    # "import_jobs.db" SQLite file next to the graph file, so import jobs are
    # durable (survive a restart) out of the box, the same way the graph file
    # itself is.
    import_jobs_db: Optional[str] = field(
        default_factory=lambda: os.getenv("IMPORT_JOBS_DB")
    )

    # Which persistence backend holds the graph. "file" is the default and is
    # what every deployment has run so far: the JSON file at GRAPH_FILE.
    # "postgres" selects the shared store that lets several instances write one
    # graph, and needs GRAPH_POSTGRES_DSN plus the psycopg extra in
    # backend/requirements-postgres.txt.
    #
    # An unrecognised value is an error rather than a fallback to "file". A
    # deployment that meant to move to PostgreSQL and typed the name wrong
    # would otherwise boot happily on the file backend and look correct until
    # the second instance started.
    #
    # Empty is not unrecognised, though: `GRAPH_BACKEND=` is how a variable is
    # templated out of a compose file or a `gcloud run deploy --set-env-vars`,
    # and it means "unset" to whoever wrote it. `or` rather than a getenv
    # default, the same way HISTORY_MAX_EVENTS above reads an empty value.
    graph_backend: str = field(
        default_factory=lambda: os.getenv("GRAPH_BACKEND", "").strip().lower() or "file"
    )
    # libpq connection string for graph_backend="postgres". Carries a password
    # in most deployments, so it comes from the environment (Secret Manager on
    # Cloud Run) and is never logged.
    graph_postgres_dsn: Optional[str] = field(
        default_factory=lambda: os.getenv("GRAPH_POSTGRES_DSN")
    )
    # One database can hold several independent graphs, one per schema.
    graph_postgres_schema: str = field(
        default_factory=lambda: os.getenv("GRAPH_POSTGRES_SCHEMA", "public")
    )
    # An opaque identifier tagging every row this instance writes to the
    # PostgreSQL graph store, and narrowing every row it reads to that value or
    # to none. Unset - the default - is a store that keeps no scopes apart, and
    # behaves exactly as it did before this setting existed. What the value
    # distinguishes is the host's business: nothing here interprets it.
    #
    # Read RAW, and this is the one setting here that does not normalise. Empty
    # does NOT read as unset the way GRAPH_BACKEND and the pool size do above,
    # and the value is not stripped: both would turn an identifier the operator
    # got wrong into a store that keeps nothing apart, or into a different
    # scope than the one they set. `GRAPH_POSTGRES_SCOPE=` is refused at boot by
    # build_persistence_backend instead - the direction a setting that decides
    # which rows an instance can see has to be wrong in.
    graph_postgres_scope: Optional[str] = field(
        default_factory=lambda: os.getenv("GRAPH_POSTGRES_SCOPE")
    )
    # Connections this instance may hold, on top of the one LISTEN connection
    # the backend keeps for change notification. Unset uses the backend's own
    # default. docs/PERSISTENCE_BACKENDS.md, "Sizing it: what an instance
    # costs", has the budget an operator has to fit this under.
    graph_postgres_pool_size: Optional[int] = field(
        default_factory=lambda: (
            int(_v)
            if (_v := os.getenv("GRAPH_POSTGRES_POOL_SIZE", "").strip())
            else None
        )
    )

    # Staged sessions (docs/SESSION_OVERLAY_CONTRACT.md). Read raw and
    # validated by build_session_settings, which refuses a bad value at boot
    # with the variable named.
    #
    # GRAPH_STAGED_SESSIONS=true lets the graph backend hold session layers -
    # without it no session can be staged, and the backend creates no layer
    # file or table. SESSION_WRITE_MODE_DEFAULT is the mode a session created
    # without one gets: direct (the default, today's behaviour) or staged.
    # SESSION_LAYER_MAX_ENTRIES caps a layer; unset is 1000.
    # SESSION_MERGE_RECORD_RETENTION_DAYS is how long a deleted session's merge
    # records are kept; unset is 90. SESSION_EMPTY_RETENTION_HOURS is how long
    # a session that never held content may sit unopened before it is
    # deleted; unset is 24, 0 keeps such sessions.
    graph_staged_sessions: Optional[str] = field(
        default_factory=lambda: os.getenv("GRAPH_STAGED_SESSIONS")
    )
    session_write_mode_default: Optional[str] = field(
        default_factory=lambda: os.getenv("SESSION_WRITE_MODE_DEFAULT")
    )
    session_layer_max_entries: Optional[str] = field(
        default_factory=lambda: os.getenv("SESSION_LAYER_MAX_ENTRIES")
    )
    session_merge_record_retention_days: Optional[str] = field(
        default_factory=lambda: os.getenv("SESSION_MERGE_RECORD_RETENTION_DAYS")
    )
    session_empty_retention_hours: Optional[str] = field(
        default_factory=lambda: os.getenv("SESSION_EMPTY_RETENTION_HOURS")
    )
    # Where sessions and templates live: file (the default, under
    # sessions_dir) or postgres (the graph's schema; needs GRAPH_BACKEND=
    # postgres). Read raw and validated by build_session_settings.
    session_backend: Optional[str] = field(
        default_factory=lambda: os.getenv("SESSION_BACKEND")
    )
    # Whether the PostgreSQL session store rejects writes under a superseded
    # ownership epoch (session_routing.fencing_epoch). Off by default.
    session_epoch_fencing: Optional[str] = field(
        default_factory=lambda: os.getenv("SESSION_EPOCH_FENCING")
    )

    # Node attachments (docs/adr/0008-node-attachment-storage.md). Read raw and
    # validated by build_attachment_settings, which refuses a bad value at boot
    # with the variable named, rather than failing here on the first int().
    attachment_backend: Optional[str] = field(
        default_factory=lambda: os.getenv("ATTACHMENT_BACKEND")
    )
    # Root of the attachment store. Unset puts it beside the graph file
    # (<stem>.attachments); the PostgreSQL backend has no graph file, so there
    # attachments stay unavailable until this is set.
    attachment_dir: Optional[str] = field(
        default_factory=lambda: os.getenv("ATTACHMENT_DIR")
    )
    # Separates graphs sharing one attachment root. Unset: the graph file's
    # stem, or pg:<GRAPH_POSTGRES_SCHEMA>. A graph keeps its namespace for life.
    attachment_namespace: Optional[str] = field(
        default_factory=lambda: os.getenv("ATTACHMENT_NAMESPACE")
    )
    attachment_max_file_bytes: Optional[str] = field(
        default_factory=lambda: os.getenv("ATTACHMENT_MAX_FILE_BYTES")
    )
    attachment_max_files_per_node: Optional[str] = field(
        default_factory=lambda: os.getenv("ATTACHMENT_MAX_FILES_PER_NODE")
    )
    attachment_max_bytes_per_node: Optional[str] = field(
        default_factory=lambda: os.getenv("ATTACHMENT_MAX_BYTES_PER_NODE")
    )
    attachment_allowed_types: Optional[str] = field(
        default_factory=lambda: os.getenv("ATTACHMENT_ALLOWED_TYPES")
    )

    assistant_attachment_access: str = field(
        default_factory=lambda: os.getenv("ASSISTANT_ATTACHMENT_ACCESS", "off")
    )
    mcp_attachment_tools: str = field(
        default_factory=lambda: os.getenv("MCP_ATTACHMENT_TOOLS", "off")
    )

    # Server configuration
    # Container default; HOST overrides the server bind address.
    host: str = field(default_factory=lambda: os.getenv("HOST", "0.0.0.0"))  # nosec B104
    port: int = field(default_factory=lambda: int(os.getenv("PORT", "8000")))

    # API configuration
    api_prefix: str = field(default_factory=lambda: os.getenv("API_PREFIX", "/api"))

    # Static files configuration
    web_static_path: Optional[str] = field(
        default_factory=lambda: os.getenv("WEB_STATIC_PATH")
    )
    widget_static_path: Optional[str] = field(
        default_factory=lambda: os.getenv("WIDGET_STATIC_PATH")
    )

    # MCP configuration
    mcp_name: str = field(
        default_factory=lambda: os.getenv("MCP_NAME", "community-knowledge-graph")
    )

    # Security configuration
    auth_enabled: bool = field(
        default_factory=lambda: os.getenv("AUTH_ENABLED", "false").lower() == "true"
    )
    auth_username: Optional[str] = field(
        default_factory=lambda: os.getenv("AUTH_USERNAME")
    )
    auth_password: Optional[str] = field(
        default_factory=lambda: os.getenv("AUTH_PASSWORD")
    )
    auth_bearer_token: Optional[str] = field(
        default_factory=lambda: os.getenv("AUTH_BEARER_TOKEN")
    )
    # Default to no cross-origin access (same-origin only). Set CORS_ALLOWED_ORIGINS
    # to a comma-separated list (or "*") to opt specific origins in. A wildcard
    # default would let any site drive an auth-bypassed instance from the browser.
    cors_allowed_origins: list[str] = field(
        default_factory=lambda: [
            o.strip()
            for o in os.getenv("CORS_ALLOWED_ORIGINS", "").split(",")
            if o.strip()
        ]
    )
    mcp_basic_auth: bool = field(
        default_factory=lambda: os.getenv("MCP_BASIC_AUTH", "false").lower() == "true"
    )
    # Number of trusted reverse-proxy hops in front of the app. 0 (default) means
    # the app is reached directly, so per-client rate limiting keys on the socket
    # peer. Behind a proxy (e.g. Cloud Run: set to 1) the real client IP is read
    # from X-Forwarded-For, counting from the right so client-spoofed entries on
    # the left are ignored — otherwise every user shares one rate-limit bucket.
    trusted_proxy_hops: int = field(
        default_factory=lambda: int(os.getenv("TRUSTED_PROXY_HOPS", "0"))
    )
    # Actor headers (x-communityoverview-actor-id/-type/-name, auth-source) are
    # client settable, so by default they are stripped and the actor comes from
    # the authenticated identity. True keeps them, which is safe only behind a
    # front layer that strips and re-sets them on every request (an in-process
    # hosted ingress); an inbound name without an actor id is still dropped. See
    # backend/DEVELOPMENT.md.
    trust_front_layer_actor: bool = field(
        default_factory=lambda: (
            os.getenv("TRUST_FRONT_LAYER_ACTOR", "false").lower() == "true"
        )
    )
    # True makes whole-graph export (GET /api/export, /api/export/archive,
    # /export_graph) require the hook's admin action on top of read access.
    export_requires_admin: bool = field(
        default_factory=lambda: (
            os.getenv("EXPORT_REQUIRES_ADMIN", "false").lower() == "true"
        )
    )
    # When set to False, /mcp and /execute_tool bypass auth even if auth_enabled=True.
    # When None (default / env var absent), MCP follows auth_enabled — no behaviour change.
    mcp_auth_enabled: Optional[bool] = field(
        default_factory=lambda: (
            None
            if (_v := os.getenv("MCP_AUTH_ENABLED")) is None
            else _v.lower() == "true"
        )
    )

    # MCP OAuth gateway user assertions (ADR 0017). Verification is configured
    # when issuer, audience and JWKS (a file path or an https:// URL) are all
    # set; setting only some of them is a startup error.
    mcp_gateway_issuer: Optional[str] = field(
        default_factory=lambda: os.getenv("MCP_GATEWAY_ISSUER") or None
    )
    mcp_gateway_audience: Optional[str] = field(
        default_factory=lambda: os.getenv("MCP_GATEWAY_AUDIENCE") or None
    )
    mcp_gateway_jwks: Optional[str] = field(
        default_factory=lambda: os.getenv("MCP_GATEWAY_JWKS") or None
    )
    # Must match the gateway's mode: true when every /mcp call comes through a
    # gateway in oauth mode (an assertion-less call is then 401), false when
    # the gateway forwards anonymous callers. Core cannot observe the mode.
    mcp_gateway_required: bool = field(
        default_factory=lambda: _strict_bool("MCP_GATEWAY_REQUIRED", "false")
    )
    # Decision D1 in the gateway spec. With MCP_GATEWAY_REQUIRED=false, true
    # lets an assertion-less /mcp call with no credential at all continue as
    # read-only anonymous even where core Basic/bearer auth is configured
    # (only invoker IAM in front of core then keeps direct callers out); a
    # wrong credential stays a 401. Defaults to false (fail closed), keeping
    # today's 401 for every such call.
    mcp_gateway_anonymous_with_core_auth: bool = field(
        default_factory=lambda: _strict_bool(
            "MCP_GATEWAY_ANONYMOUS_WITH_CORE_AUTH", "false"
        )
    )

    # Profile configuration
    config_profile: str = field(
        default_factory=lambda: os.getenv("CONFIG_PROFILE", "default")
    )

    # Logging configuration
    log_format: str = field(default_factory=lambda: os.getenv("LOG_FORMAT", "text"))

    def __post_init__(self):
        """Resolve default static paths relative to this package."""
        from backend.runtime.attachment_access import validate_attachment_setting

        validate_attachment_setting(
            self.assistant_attachment_access, "ASSISTANT_ATTACHMENT_ACCESS"
        )
        validate_attachment_setting(self.mcp_attachment_tools, "MCP_ATTACHMENT_TOOLS")
        gateway_settings = (
            self.mcp_gateway_issuer,
            self.mcp_gateway_audience,
            self.mcp_gateway_jwks,
        )
        if any(gateway_settings) and not all(gateway_settings):
            raise ValueError(
                "MCP_GATEWAY_ISSUER, MCP_GATEWAY_AUDIENCE and MCP_GATEWAY_JWKS "
                "must be set together"
            )
        if self.mcp_gateway_required and not self.gateway_verification_configured:
            raise ValueError(
                "MCP_GATEWAY_REQUIRED=true needs MCP_GATEWAY_ISSUER, "
                "MCP_GATEWAY_AUDIENCE and MCP_GATEWAY_JWKS"
            )
        if self.mcp_gateway_required and self.mcp_auth_enabled is False:
            raise ValueError(
                "MCP_GATEWAY_REQUIRED=true cannot be combined with MCP_AUTH_ENABLED=false"
            )
        if self.web_static_path is None:
            # Default to frontend/web/dist relative to project root
            project_root = Path(__file__).parent.parent.parent
            self.web_static_path = str(project_root / "frontend" / "web" / "dist")

        if self.widget_static_path is None:
            # Default to frontend/widget/dist relative to project root
            project_root = Path(__file__).parent.parent.parent
            self.widget_static_path = str(project_root / "frontend" / "widget" / "dist")

    @property
    def gateway_verification_configured(self) -> bool:
        """True when core verifies MCP OAuth gateway user assertions."""
        return bool(
            self.mcp_gateway_issuer
            and self.mcp_gateway_audience
            and self.mcp_gateway_jwks
        )

    @classmethod
    def from_env(cls) -> "AppConfig":
        """Create configuration from environment variables."""
        return cls()

    def get_graph_path(self) -> Path:
        """Get resolved path to graph file."""
        graph_path = Path(self.graph_file)
        if not graph_path.is_absolute():
            # Try resolving relative to project root first (for data/active/graph.json)
            project_root = Path(__file__).parent.parent.parent
            candidate = project_root / self.graph_file
            if candidate.exists() or "data/" in self.graph_file:
                graph_path = candidate
            else:
                # Fall back to resolving relative to backend directory
                backend_dir = Path(__file__).parent.parent
                graph_path = backend_dir / self.graph_file
        return graph_path

    def resolve_sessions_dir(self) -> Path:
        """Where shared-session files live.

        `SESSIONS_DIR` when set, otherwise a `sessions` directory beside the
        graph file. Defined here rather than inline at the call site because
        it is the whole of the multi-instance session condition in
        `docs/CAPACITY.md`: whether several instances share sessions is
        decided by whether THIS path is on shared storage, and a rule stated
        in a deployment document needs one definition that a test can reach.
        """
        if self.sessions_dir:
            return Path(self.sessions_dir)
        return self.get_graph_path().parent / "sessions"

    def get_webhook_tokens_db_path(self, graph_path=None, excluded_dirs=()) -> Path:
        """Dedicated credential database in operator-controlled private state."""
        graph_path = (
            Path(graph_path) if graph_path is not None else self.get_graph_path()
        )
        configured_state = os.environ.get("COMMUNITYOVERVIEW_PRIVATE_STATE_DIR")
        if configured_state:
            state = Path(configured_state)
        else:
            # Keep the location stable across restarts, but separate independent
            # graph stores owned by the same OS user. Hash the whole identity so
            # PostgreSQL connection strings (which may contain passwords) are
            # never exposed in a path.
            identity = (
                [
                    "postgres",
                    self.graph_postgres_dsn,
                    self.graph_postgres_schema,
                    self.graph_postgres_scope,
                ]
                if self.graph_backend == "postgres"
                else ["file", str(graph_path.resolve())]
            )
            namespace = hashlib.sha256(json.dumps(identity).encode()).hexdigest()
            roots = [Path.home() / ".local" / "state"]
            # HOME can itself be beneath the graph directory (for example in
            # pytest subprocesses). Use the account home if that happens.
            try:
                import pwd

                roots.append(
                    Path(pwd.getpwuid(os.getuid()).pw_dir) / ".local" / "state"
                )
            except (ImportError, KeyError, AttributeError):
                pass
            excluded = [
                graph_path.parent.resolve(),
                *(Path(d).resolve() for d in excluded_dirs),
            ]
            state = next(
                (
                    root / "communityoverview" / namespace
                    for root in roots
                    if not any(
                        (root / "communityoverview" / namespace / "webhook_tokens.db")
                        .resolve()
                        .is_relative_to(directory)
                        for directory in excluded
                    )
                ),
                None,
            )
            if state is None:
                raise ValueError(
                    "No private state directory outside graph and config directories"
                )
        path = state / "webhook_tokens.db"
        if path.resolve() == self.get_import_jobs_db_path().resolve():
            raise ValueError("Webhook token and import job databases must be separate")
        return path

    def get_import_jobs_db_path(self) -> Path:
        """Resolved path to the import-jobs SQLite database.

        ``IMPORT_JOBS_DB`` when set (relative paths resolve against the graph
        file's directory, like ``EMBEDDINGS_FILE``); otherwise "import_jobs.db"
        beside the graph file.
        """
        if self.import_jobs_db:
            path = Path(self.import_jobs_db)
            if path.is_absolute():
                return path
            return self.get_graph_path().parent / path
        return self.get_graph_path().parent / "import_jobs.db"

    def get_embeddings_path(self) -> Optional[Path]:
        """Resolved path to the embedding sidecar, or None to derive it.

        A relative EMBEDDINGS_FILE is resolved against the graph file's
        directory, so the pair stays together on a mounted data volume.
        """
        if not self.embeddings_file:
            return None
        path = Path(self.embeddings_file)
        if path.is_absolute():
            return path
        return self.get_graph_path().parent / path
