"""
App Host Server - Unified FastAPI application exposing GraphService.

This module provides create_app() which builds a FastAPI application that:
- Exposes GraphService via REST API endpoints
- Registers MCP tools via MCPServer
- Serves static files for web app and widget
- Does NOT include LLM calls or chat logic (handled in later steps)

create_app() is composition only: the auth/CORS middleware, startup
diagnostics, MCP mount shim, legacy session SSE, direct tool routes, system
routes and agent routes each live in their own module under this package.

Usage:
    from backend.api_host import create_app

    # Default configuration
    app = create_app()

    # Custom configuration
    from backend.api_host.config import AppConfig
    config = AppConfig(graph_file="custom_graph.json")
    app = create_app(config)
"""

import contextlib
import json
import os
import logging
import threading
from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Optional

from fastapi import FastAPI
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles

# MCPServer is imported here (not only in mcp_mount) so it stays patchable as
# backend.api_host.server.MCPServer in tests that stub the MCP transport.
from mcp.server.mcpserver import MCPServer

from backend.config.discovery_config import (
    McpAuthFlags,
    check_discovery_mode,
    load_discovery_config,
    resolve_discovery_config_path,
)
from backend.core.session_auto_add import (
    SessionAutoAddRegistry,
    build_node_create_listener,
)
from backend.core.merge_record_retention import MergeRecordRetention
from backend.core.session_cleanup import EmptySessionCleanup
from backend.core.session_registry import SessionRegistry
from backend.core.session_store import FileSessionPersistenceBackend, SessionStore
from backend.core.shape_library import FileShapeLibraryPersistenceBackend, ShapeLibrary
from backend.core.user_preferences import UserPreferencesStore
from backend.ui.conversation_state import FileTaintRegistry
from backend.core.session_manager import SessionManager
from backend.core.write_modes import WriteModes

from backend.core import GraphStorage
from backend.runtime.authorization import GraphAuthorizationHook
from backend.runtime.extensions import (
    RuntimeExtensions,
    bind_runtime_extensions,
    get_runtime_extensions,
)
from backend.service import GraphService, create_rest_router, register_mcp_tools
from backend.service.json_response import install_error_handlers
from backend.service.mcp_tools import _push_to_session
from backend.ui import ChatService, DocumentService, create_ui_router
from backend.agents import AgentRegistry, AgentsSettings
from backend.agents.execution import SqliteExecutionStore
from backend.agents.execution.import_worker import recover_import_jobs
from backend.skills.graph import GraphSkillProvider, SkillCatalogRefresher
from backend.federation import (
    FederationFileConfig,
    FederationManager,
    load_federation_config,
    summarize_federation_config,
)
from backend.federation.publish import build_key_provider

from .config import AppConfig
from .gateway_assertion import GatewayAssertionStripMiddleware, build_gateway_verifier
from .diagnostics import build_startup_diagnostics, emit_startup_diagnostics_log
from .logging_config import configure_root_logging
from .middleware import (
    ActorHeaderMiddleware,
    RuntimeExtensionsMiddleware,
    add_auth_middleware,
    add_cors_middleware,
    compute_auth_active,
)
from .mcp_mount import build_mcp_instructions, mount_mcp
from .attachments import build_attachment_settings
from .persistence import (
    PersistenceConfigurationError,
    build_persistence_backend,
    build_session_settings,
)
from .session_binding import add_session_binding_middleware
from .session_stream import register_session_stream
from .tool_routes import register_tool_routes
from .system_routes import register_system_routes
from .agent_routes import register_agent_routes
from .federation_routes import register_federation_routes
from .discovery_routes import (
    ARD_MANIFEST_PATH,
    DiscoveryManifestCache,
    follow_discovery_sources,
    load_discovery_manifest,
    public_manifest_cache,
    register_discovery_routes,
)

if TYPE_CHECKING:
    from backend.service.schema_changes import SchemaChangeCoordinator

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class AppRuntime:
    """Started graph collaborators shared by HTTP and worker-only applications.

    Composition is fixed at construction. The caller owns shutdown via stop().
    """

    config: AppConfig
    graph_storage: GraphStorage
    graph_service: GraphService
    runtime_extensions: RuntimeExtensions
    federation_config: FederationFileConfig
    federation_summary: dict
    federation_manager: FederationManager
    agent_registry: AgentRegistry
    skill_provider: GraphSkillProvider
    schema_changes: "SchemaChangeCoordinator"

    def stop(self) -> None:
        """Stop background work and flush storage."""
        self.federation_manager.stop()
        self.agent_registry.stop()
        self.graph_storage.shutdown_events()

    def run_function(self, runner, spec, broker, envelope, **kwargs):
        """Run a user function with this runtime's fixed extensions."""
        from backend.functions.runner import run_function

        return run_function(
            runner,
            spec,
            broker,
            envelope,
            runtime_extensions=self.runtime_extensions,
            **kwargs,
        )


def _select_extensions(graph_storage, runtime_extensions):
    if graph_storage is not None:
        configured = graph_storage.runtime_extensions
        if runtime_extensions is not None and configured is not runtime_extensions:
            raise ValueError(
                "Pre-built storage must already use the supplied runtime_extensions; "
                "extensions cannot be replaced after construction"
            )
        return configured
    return (
        runtime_extensions
        if runtime_extensions is not None
        else get_runtime_extensions()
    )


def create_worker_runtime(
    config: Optional[AppConfig] = None,
    graph_storage: Optional[GraphStorage] = None,
    *,
    authorization_hook: Optional[GraphAuthorizationHook] = None,
    runtime_extensions: Optional[RuntimeExtensions] = None,
) -> AppRuntime:
    """Start graph, federation, events and agents without constructing HTTP routes.

    Accepts the same collaborators as create_app(). Call stop() on shutdown.
    """
    config = config if config is not None else AppConfig.from_env()
    extensions = _select_extensions(graph_storage, runtime_extensions)
    configure_root_logging(config.log_format)
    with bind_runtime_extensions(extensions):
        return _build_runtime(config, graph_storage, authorization_hook, extensions)


def _build_runtime(config, graph_storage, authorization_hook, runtime_extensions):
    # Extensions are bound before any store, delivery worker or registry is built.
    # Storage receives them explicitly; dispatchers and agent workers inherit them.
    if runtime_extensions.schema_source is not None:
        from backend.config.config_loader import set_schema_source

        set_schema_source(runtime_extensions.schema_source)
        if graph_storage is not None:
            # Pre-built storage derived its search text from the file schema.
            graph_storage.refresh_schema_search()
    federation_config = load_federation_config()
    federation_summary = summarize_federation_config(federation_config)

    # Initialize graph storage if not provided
    if graph_storage is None:
        graph_path = config.get_graph_path()
        embeddings_path = config.get_embeddings_path()
        graph_storage = GraphStorage(
            str(graph_path),
            embeddings_path=str(embeddings_path) if embeddings_path else None,
            history_max_events=config.history_max_events,
            history_max_age_days=config.history_max_age_days,
            persistence_backend=build_persistence_backend(config),
            runtime_extensions=runtime_extensions,
        )

    def _on_federated_node_event(operation, before_node, after_node):
        graph_storage.emit_federated_node_event(
            operation=operation,
            node_before=before_node,
            node_after=after_node,
            event_origin="federation-sync",
        )

    def _on_federated_edge_event(operation, before_edge, after_edge):
        graph_storage.emit_federated_edge_event(
            operation=operation,
            edge_before=before_edge,
            edge_after=after_edge,
            event_origin="federation-sync",
        )

    federation_manager = FederationManager(
        federation_config,
        on_node_event=_on_federated_node_event,
        on_edge_event=_on_federated_edge_event,
    )

    # Initialize event system for webhook delivery
    graph_storage.setup_events(enabled=True)

    # Initialize GraphService
    graph_service = GraphService(
        graph_storage,
        federation_manager=federation_manager,
        authorization_hook=authorization_hook,
        attachment_settings=build_attachment_settings(config, graph_storage),
        export_requires_admin=config.export_requires_admin,
    )

    # Run federation startup sync (best effort, never blocks startup on failures)
    federation_manager.sync_on_startup()
    federation_manager.start()

    # One Skill node provider for agents, the assistant and the MCP catalog.
    from backend.config.config_loader import get_skills_config
    from backend.runtime.attachment_access import attachment_tool_allowed

    skill_provider = GraphSkillProvider(
        graph_storage,
        graph_service.authorization_hook,
        graph_service.attachment_settings
        if attachment_tool_allowed("read_node_attachment", config.mcp_attachment_tools)
        else None,
        get_skills_config().mcp.ttlMs,
    )

    # Initialize Agent Registry for background agent workers
    agent_settings = AgentsSettings.from_env()
    agent_registry = AgentRegistry(
        settings=agent_settings,
        graph_storage=graph_storage,
        graph_service=graph_service,
        skill_provider=skill_provider,
    )

    # Connect agent delivery callback to event system
    # This allows agent-linked subscriptions to route events internally
    def agent_delivery_callback(event, subscription_id: str) -> bool:
        """Route events to agent queues for agent-linked subscriptions."""
        if not agent_registry.is_enabled:
            return False
        if not agent_registry.is_agent_subscription(subscription_id):
            return False
        return agent_registry.enqueue_for_subscription(
            subscription_id, event.to_webhook_payload()
        )

    graph_storage.set_agent_delivery_callback(agent_delivery_callback)

    # Start agent registry (loads agents and starts workers)
    agent_registry.start()

    # Register system listener to update agent registry on Agent node changes
    def agent_lifecycle_listener(event):
        if event.entity.kind != "node" or event.entity.type != "Agent":
            return

        node_id = event.entity.id
        if event.event_type == "node.create":
            agent_registry.handle_agent_created(node_id)
        elif event.event_type == "node.update":
            agent_registry.handle_agent_updated(node_id)
        elif event.event_type == "node.delete":
            agent_registry.handle_agent_deleted(node_id)

    graph_storage.add_system_listener(agent_lifecycle_listener)

    # Live schema changes reach every runtime, worker-only included; the HTTP
    # app adds its MCP listener to this coordinator.
    from backend.config.config_loader import get_schema_source
    from backend.service.schema_changes import SchemaChangeCoordinator

    schema_changes = SchemaChangeCoordinator(graph_storage)
    schema_changes.attach(get_schema_source())

    return AppRuntime(
        config=config,
        graph_storage=graph_storage,
        graph_service=graph_service,
        runtime_extensions=runtime_extensions,
        federation_config=federation_config,
        federation_summary=federation_summary,
        federation_manager=federation_manager,
        agent_registry=agent_registry,
        skill_provider=skill_provider,
        schema_changes=schema_changes,
    )


def _build_session_backends(
    session_backend: str,
    sessions_dir: str,
    graph_storage,
    on_postgres: bool,
    epoch_fencing: bool = False,
):
    """The session and template persistence backends ``SESSION_BACKEND``
    selects, once the session authority guard has allowed this boot
    (docs/design/session-template-postgres-store-authority.md)."""
    from backend.core.session_authority import check_session_authority

    graph_backend = graph_storage.persistence_backend
    result = check_session_authority(
        session_backend=session_backend,
        sessions_dir=sessions_dir,
        graph_backend=graph_backend if on_postgres else None,
    )
    if session_backend == "postgres":
        from backend.core.postgres_session_store import (
            PostgresSessionPersistenceBackend,
        )

        backends = (
            PostgresSessionPersistenceBackend(
                graph_backend, "session", fencing=epoch_fencing
            ),
            PostgresSessionPersistenceBackend(graph_backend, "template"),
        )
    else:
        # After the guard released the directory locks: the constructor takes
        # them on a handle of its own.
        backends = (
            FileSessionPersistenceBackend(sessions_dir),
            FileSessionPersistenceBackend(Path(sessions_dir) / "templates"),
        )
    logger.info(
        "Session store: backend=%s rule=%s cross_store_transactions=%s "
        "origin=%s claimed=%s restored_markers=%s",
        session_backend,
        result.rule,
        bool(on_postgres and graph_backend.capabilities().cross_store_transactions),
        result.origin,
        result.claimed,
        result.restored_markers,
    )
    return backends


def _mcp_paths_authenticated(config: AppConfig) -> bool:
    """Whether every /mcp call carries an authenticated identity.

    Core auth counts unless MCP_AUTH_ENABLED=false bypasses it, or unless
    gateway verification with MCP_GATEWAY_REQUIRED=false admits assertion-less
    calls as anonymous (decision D1). A gateway with MCP_GATEWAY_REQUIRED=true
    counts on its own. D1 anonymous callers are refused attachment tools per
    call, but attachment tools still stay off wherever anonymous callers reach
    /mcp at all.
    """
    gateway_admits_anonymous = (
        config.gateway_verification_configured
        and not config.mcp_gateway_required
        and config.mcp_gateway_anonymous_with_core_auth
    )
    core_auth = (
        compute_auth_active(config)
        and config.mcp_auth_enabled is not False
        and not gateway_admits_anonymous
    )
    gateway_required = (
        config.gateway_verification_configured and config.mcp_gateway_required
    )
    return core_auth or gateway_required


def create_app(
    config: Optional[AppConfig] = None,
    graph_storage: Optional[GraphStorage] = None,
    *,
    authorization_hook: Optional[GraphAuthorizationHook] = None,
    runtime_extensions: Optional[RuntimeExtensions] = None,
) -> FastAPI:
    """
    Create and configure the FastAPI application.

    Args:
        config: Optional configuration object. If None, uses defaults from environment.
        graph_storage: Optional pre-configured GraphStorage instance.
                      If None, creates one based on config. Pre-built storage must
                      already carry runtime_extensions when both are supplied.
        authorization_hook: Graph access decisions for the constructed GraphService.
        runtime_extensions: Fixed collaborators selected before any construction.

    Returns:
        Configured FastAPI application with REST API, MCP tools, and static file serving.
    """
    config = config if config is not None else AppConfig.from_env()
    # Loads the gateway JWKS now, so a missing or malformed one fails the boot.
    gateway_verifier = build_gateway_verifier(config)
    if config.mcp_attachment_tools != "off" and not _mcp_paths_authenticated(config):
        raise ValueError("MCP_ATTACHMENT_TOOLS requires authenticated MCP paths")
    discovery_path = resolve_discovery_config_path()
    discovery = load_discovery_config(discovery_path)
    discovery_warnings = check_discovery_mode(
        discovery,
        McpAuthFlags(
            auth_enabled=config.auth_enabled,
            mcp_basic_auth=config.mcp_basic_auth,
            mcp_auth_enabled=config.mcp_auth_enabled,
            trust_front_layer_actor=config.trust_front_layer_actor,
        ),
    )
    extensions = _select_extensions(graph_storage, runtime_extensions)
    # Validates the configured entry before anything starts; public is rebuilt
    # with its skills and the provider once the catalogue exists.
    discovery_manifest = load_discovery_manifest(discovery, discovery_path)
    configure_root_logging(config.log_format)
    for warning in discovery_warnings:
        logger.warning(warning)

    def discovery_manifest_with_skills(skills_extension):
        return public_manifest_cache(
            discovery, discovery_path, skills_extension, extensions.discovery_provider
        )

    # Bind only for construction; do not change the process default. Background
    # work retains the explicit instance via storage or AppRuntime.run_function().
    with bind_runtime_extensions(extensions):
        return _create_app(
            config,
            graph_storage,
            authorization_hook,
            extensions,
            discovery.mode,
            discovery_manifest,
            discovery_manifest_with_skills,
            gateway_verifier,
        )


def _create_app(
    config,
    graph_storage,
    authorization_hook,
    runtime_extensions,
    discovery_mode,
    discovery_manifest,
    discovery_manifest_with_skills,
    gateway_verifier,
):
    # The hooks it runs are bound further down, once their services exist.
    # Startup failing before the try skips shutdown, as with on_startup hooks.
    @contextlib.asynccontextmanager
    async def lifespan(app):
        import asyncio

        if profile_publisher is not None:
            profile_publisher.loop = asyncio.get_running_loop()
        if skill_catalog_refresher is not None:
            skill_catalog_refresher.start(asyncio.get_running_loop())
        await start_session_registry()
        if function_scheduler is not None:
            function_scheduler.start()
        if empty_session_cleanup is not None:
            # Started with the event loop its deletes run on.
            empty_session_cleanup.start()
        try:
            async with streamable_session_lifecycle():
                yield
        finally:
            await shutdown()

    app = FastAPI(
        title="Community Knowledge Graph",
        description="REST API and MCP server for community knowledge graph operations",
        version="1.0.0",
        lifespan=lifespan,
    )

    app.add_middleware(
        RuntimeExtensionsMiddleware, runtime_extensions=runtime_extensions
    )
    install_error_handlers(app)

    session_settings = build_session_settings(config)

    # Middleware order matters: the session binding is innermost, so a
    # request is authenticated before anything about the session it names is
    # looked at; auth is installed next so CORS (added last) wraps it as the
    # outermost layer, letting preflight requests through.
    add_session_binding_middleware(
        app,
        api_prefix=config.api_prefix,
        is_retired=lambda session_id: app.state.write_modes.is_retired(session_id),
        sessions_unreadable=lambda: (
            app.state.write_modes.store_holds_unreadable_records()
        ),
        exempt_path=ARD_MANIFEST_PATH if discovery_mode != "off" else None,
    )
    # Inside auth, which records the identity this rewrites the actor headers to.
    app.add_middleware(
        ActorHeaderMiddleware,
        trust_front_layer_actor=config.trust_front_layer_actor,
    )
    _auth_active = compute_auth_active(config)
    add_auth_middleware(
        app, config, discovery_mode=discovery_mode, gateway_verifier=gateway_verifier
    )
    add_cors_middleware(
        app,
        config,
        exempt_path=ARD_MANIFEST_PATH if discovery_mode != "off" else None,
    )

    runtime = _build_runtime(
        config, graph_storage, authorization_hook, runtime_extensions
    )
    graph_storage = runtime.graph_storage
    from backend.config.config_loader import DEFAULT_CONFIG_PATH
    from backend.federation.config import resolve_federation_config_path
    from backend.runtime.config_context import (
        get_tenant_config_dir,
        resolve_schema_config_path_info,
    )

    graph_path = Path(graph_storage.json_path).resolve()
    locations = {
        "graph": graph_path.parent,
        "schema config": Path(
            resolve_schema_config_path_info(DEFAULT_CONFIG_PATH)["path"]
        ).parent,
        "federation config": Path(resolve_federation_config_path()).parent,
    }
    tenant_dir = get_tenant_config_dir()
    if tenant_dir:
        locations = {"tenant config": Path(tenant_dir), **locations}
    token_path = config.get_webhook_tokens_db_path(graph_path, locations.values())
    for name, directory in locations.items():
        if token_path.resolve().is_relative_to(directory.resolve()):
            raise ValueError(
                f"Webhook token database must be outside the {name} directory"
            )
    graph_service = runtime.graph_service
    federation_manager = runtime.federation_manager
    federation_config = runtime.federation_config
    federation_summary = runtime.federation_summary
    agent_registry = runtime.agent_registry
    app.state.runtime = runtime

    # Store service on app state for access in routes
    app.state.graph_service = graph_service
    app.state.graph_storage = graph_storage
    app.state.agent_registry = agent_registry
    app.state.config = config
    app.state.federation_config = federation_config
    app.state.federation_summary = federation_summary
    app.state.federation_manager = federation_manager
    app.state.startup_diagnostics = build_startup_diagnostics(
        config=config,
        graph_storage=graph_storage,
        federation_summary=federation_summary,
        federation_manager=federation_manager,
        agent_registry=agent_registry,
    )
    emit_startup_diagnostics_log(app.state.startup_diagnostics)

    # Initialize server-side shared-session store + manager (multi-user sessions).
    # Sessions live outside the graph, one JSON file per session under a
    # directory next to the graph data (design D4/D5). The op-driven store is now
    # the single source of truth for session state; the legacy /sessions/{id}/stream
    # channel below is kept only to deliver MCP visualization pushes to the browser
    # (design §3.8) — the browser no longer uploads canvas state, MCP tools read it
    # from this store.
    #
    # Which sessions stage is decided by the staged-session records the graph
    # backend keeps (docs/SESSION_OVERLAY_CONTRACT.md §5.3), so the write modes
    # are built from the graph storage, and the session store asks them before
    # it hands out or recreates an id.
    try:
        write_modes = WriteModes(
            graph_storage.layer_store,
            default_mode=session_settings.default_write_mode,
            max_entries=session_settings.layer_max_entries,
            unreadable_records=graph_storage.staged_records_check,
        )
    except ValueError as exc:
        raise PersistenceConfigurationError(
            f"staged sessions cannot be configured: {exc}"
        ) from exc
    app.state.write_modes = write_modes
    # Merge records of deleted sessions are purged once the retention has
    # passed (docs/SESSION_OVERLAY_CONTRACT.md §11.5): at start, then
    # periodically, on a thread of its own, never inside a merge.
    merge_record_retention = None
    if graph_storage.layer_store is not None:
        merge_record_retention = MergeRecordRetention(
            graph_storage.layer_store,
            timedelta(days=session_settings.merge_record_retention_days),
        )
        merge_record_retention.start()
    sessions_dir = str(config.resolve_sessions_dir())
    session_backend, template_backend = _build_session_backends(
        session_settings.session_backend,
        sessions_dir,
        graph_storage,
        # A graph backend with no database to ask (a test's in-memory stand-in)
        # holds no authority row; the guard then reads only the markers.
        on_postgres=config.graph_backend == "postgres"
        and hasattr(graph_storage.persistence_backend, "_connection"),
        epoch_fencing=session_settings.epoch_fencing,
    )
    session_store = SessionStore(
        session_backend,
        staged_status=write_modes.staged_status,
    )
    session_manager = SessionManager(
        session_store,
        write_modes=write_modes,
        router=runtime_extensions.session_router,
    )
    from backend.core.template_store import TemplateStore

    session_manager.template_store = TemplateStore(
        template_backend,
        Path(resolve_schema_config_path_info(DEFAULT_CONFIG_PATH)["path"]).parent
        / "templates",
    )
    for template_id in session_manager.template_store.profile_ids():
        if (
            session_backend.load(template_id) is not None
            or write_modes.staged_status(template_id) != "none"
        ):
            raise ValueError("profile template ID collides with a session")
    # Writes need the identity the auth middleware authenticated (the REST
    # routes refuse without one); a commit invalidates the referencing sessions.
    session_manager.shape_library = ShapeLibrary(
        FileShapeLibraryPersistenceBackend(Path(sessions_dir) / "shape-library"),
        session_backend,
        templates=session_manager.template_store,
        writes_enabled=True,
        writers=session_store,
        invalidate=session_manager.publish_library_invalidation,
    )
    app.state.session_store = session_store
    app.state.session_manager = session_manager
    # The web app stores every session it creates; one that never held
    # content and sits unopened for the retention is deleted (docs/
    # MULTI_USER_SESSIONS_DESIGN.md D15).
    empty_session_cleanup = None
    if session_settings.empty_session_retention_hours:
        empty_session_cleanup = EmptySessionCleanup(
            session_manager,
            timedelta(hours=session_settings.empty_session_retention_hours),
        )

    # Durable store backing graph.json import's background embedding jobs.
    # Recovery (reclaiming a job left RUNNING by a crashed process, per
    # backend/service/import_service.py and
    # docs/adr/0006-graph-import-replace-mode.md) runs in a background thread
    # so a large re-embedding pass never delays startup, matching the "import
    # never blocks on embeddings" guarantee the feature makes for a live
    # request.
    import_job_store = SqliteExecutionStore(config.get_import_jobs_db_path())
    app.state.import_job_store = import_job_store

    def _recover_import_jobs() -> None:
        try:
            recover_import_jobs(import_job_store, graph_storage)
        except Exception:
            logger.exception("Import job recovery at startup failed (non-fatal)")

    threading.Thread(
        target=_recover_import_jobs, name="import-startup-recovery", daemon=True
    ).start()

    from backend.functions.controls import (
        DEFAULT_COOLDOWN_SECONDS,
        DEFAULT_FAILURE_THRESHOLD,
        FunctionControls,
    )
    from backend.functions.invocation import FunctionInvocationService

    function_invocation_service = FunctionInvocationService(
        graph_service,
        agent_registry.run_history_store,
        root=os.getenv("COMMUNITYOVERVIEW_FUNCTIONS_ROOT", "config/functions"),
        enabled=json.loads(os.getenv("COMMUNITYOVERVIEW_FUNCTIONS_ENABLED", "{}")),
        isolation_minimum=os.getenv(
            "COMMUNITYOVERVIEW_FUNCTIONS_ISOLATION_MINIMUM", "degraded"
        ),
        controls=FunctionControls(
            Path(token_path).with_name("webhook_tokens.function_controls.db"),
            failure_threshold=int(
                os.getenv("COMMUNITYOVERVIEW_FUNCTIONS_CIRCUIT_FAILURES")
                or DEFAULT_FAILURE_THRESHOLD
            ),
            cooldown_seconds=int(
                os.getenv("COMMUNITYOVERVIEW_FUNCTIONS_CIRCUIT_COOLDOWN_SECONDS")
                or DEFAULT_COOLDOWN_SECONDS
            ),
        ),
    )
    function_invocation_service.webhook_graph_bindings = json.loads(
        os.getenv("COMMUNITYOVERVIEW_FUNCTIONS_WEBHOOK_GRAPHS", "{}")
    )
    if not isinstance(function_invocation_service.webhook_graph_bindings, dict) or any(
        not isinstance(key, str) or not isinstance(value, str) or not value.strip()
        for key, value in function_invocation_service.webhook_graph_bindings.items()
    ):
        raise ValueError("Invalid webhook graph bindings")
    app.state.function_invocation_service = function_invocation_service
    schedule_graphs = json.loads(
        os.getenv("COMMUNITYOVERVIEW_FUNCTIONS_SCHEDULE_GRAPHS", "{}")
    )
    if not isinstance(schedule_graphs, dict) or any(
        not isinstance(key, str) or not isinstance(value, str) or not value.strip()
        for key, value in schedule_graphs.items()
    ):
        raise ValueError("Invalid schedule graph bindings")
    function_invocation_service.schedule_graph_bindings = schedule_graphs
    function_scheduler = None
    if any(key in function_invocation_service.enabled for key in schedule_graphs):
        from backend.functions.schedule_slots import ScheduleSlots
        from backend.functions.scheduler import FunctionScheduler

        ledger_path = Path(token_path).with_name("webhook_tokens.schedule_slots.db")
        execution_paths = [Path(import_job_store.db_path)]
        history_path = getattr(agent_registry.run_history_store, "db_path", None)
        if history_path and history_path != ":memory:":
            execution_paths.append(Path(history_path))
        if any(
            ledger_path.resolve() == path.resolve()
            or (ledger_path.exists() and path.exists() and ledger_path.samefile(path))
            for path in execution_paths
        ):
            raise ValueError("Schedule ledger and execution databases must be separate")
        ledger_path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        from backend.config.config_loader import get_schema

        function_scheduler = FunctionScheduler(
            function_invocation_service,
            ScheduleSlots(ledger_path),
            schedule_graphs,
            local_graph_id=graph_storage.get_graph_name(),
            sensitive_fields=lambda: {
                name: node.get("sensitive_fields", [])
                for name, node in get_schema()["node_types"].items()
            },
        )
        graph_storage.add_system_listener(function_scheduler.on_graph_event)
    app.state.function_scheduler = function_scheduler
    from backend.functions.token_store import WebhookTokenStore

    function_invocation_service.webhook_token_store = WebhookTokenStore(token_path)

    # Create and mount REST API router
    rest_router = create_rest_router(
        graph_service,
        session_manager=session_manager,
        import_job_store=import_job_store,
        function_invocation_service=function_invocation_service,
        user_preferences=UserPreferencesStore(Path(sessions_dir) / "user-preferences"),
    )
    app.include_router(rest_router, prefix=config.api_prefix)

    # Create UI Backend services (ChatService and DocumentService)
    logger.info(
        "Attachment tool access: assistant=%s, MCP=%s, Agents=none unless granted",
        config.assistant_attachment_access,
        config.mcp_attachment_tools,
    )
    chat_service = ChatService(
        graph_service,
        assistant_attachment_access=config.assistant_attachment_access,
        conversation_registry=FileTaintRegistry(sessions_dir),
        skill_provider=runtime.skill_provider,
    )
    document_service = DocumentService()

    # Load skills for expert agents with skills_urls or skill_node_ids.
    # Runs once synchronously at startup (a new event loop is created so this
    # is safe regardless of whether the caller is inside an async context).
    try:
        from backend.config.config_loader import (
            get_expert_agent_configs,
            get_skills_config,
        )

        _expert_configs = get_expert_agent_configs()
        if any(e.skills_urls or e.skill_node_ids for e in _expert_configs):
            chat_service.load_expert_skills_sync(_expert_configs, get_skills_config())
            logger.info(
                "Expert agent skills loaded for %d expert(s)",
                sum(1 for e in _expert_configs if e.skills_urls or e.skill_node_ids),
            )
    except Exception as _exc:
        logger.warning("Expert agent skills startup load failed (non-fatal): %s", _exc)

    # Store chat service on app state for access in routes
    app.state.chat_service = chat_service
    app.state.document_service = document_service

    # Create and mount UI Backend router
    ui_router = create_ui_router(chat_service, document_service)
    app.include_router(ui_router, prefix="/ui")

    # Initialize visualization session registry.
    # The asyncio event loop reference is injected in the startup handler
    # (registered below) so that sync MCP tools can push commands thread-safely.
    session_registry = SessionRegistry()
    app.state.session_registry = session_registry
    # A session id resolves when its session is stored, or - for a browser
    # whose session exists only as a live legacy push channel - when that
    # channel exists (§16.1).
    graph_service.attach_sessions(
        session_manager, push_target_known=session_registry.session_exists
    )

    # Session-scoped auto-add agents: react to node.create events and push each
    # matching new node additively into the bound session's live view (reusing
    # the additive _push_to_session path). Deterministic, no LLM, no graph
    # mutation — so it needs no loop prevention. The push seam keeps this wiring,
    # not core, responsible for transport.
    auto_add_registry = runtime_extensions.auto_add_registry
    if auto_add_registry is None:
        auto_add_registry = SessionAutoAddRegistry()
    app.state.auto_add_registry = auto_add_registry

    def _auto_add_push(session_id: str, node_payload: dict, agent_id: str) -> None:
        _push_to_session(
            session_registry,
            session_id,
            "session_auto_add_agent",
            # agent_id attributes the server-applied addition to this agent.
            {"nodes": [node_payload], "edges": [], "agent_id": agent_id},
            session_manager,
        )

    graph_storage.add_system_listener(
        build_node_create_listener(auto_add_registry, _auto_add_push)
    )

    start_session_registry = register_session_stream(
        app,
        session_registry,
        session_manager=session_manager,
        graph_service=graph_service,
        auto_add_registry=auto_add_registry,
        # An installed registry is shared: a session live on another instance
        # has no channel here, so pruning it is the embedder's.
        prune_auto_add_rules=runtime_extensions.auto_add_registry is None,
    )

    # Initialize the catalog and its resource bindings from the same snapshot.
    from backend.config.config_loader import _get_loader, get_skills_config

    skills_config = get_skills_config().mcp
    mcp_extensions = []
    if skills_config.enabled:
        from backend.skills.mcp import (
            CoreSkillProvider,
            GraphSemanticsProvider,
            SkillsExtension,
            graph_semantics_inputs,
        )

        enabled_tools = {"describe_graph"}
        if runtime.skill_provider.attachment_settings is not None:
            enabled_tools.add("read_node_attachment")
        mcp_extensions.append(
            SkillsExtension(
                [
                    CoreSkillProvider(enabled_tools),
                    GraphSemanticsProvider(
                        *graph_semantics_inputs(_get_loader().config),
                        skills_config.graphSemantics.ttlMs,
                        skills_config.graphSemantics.cacheScope,
                    ),
                    runtime.skill_provider,
                ],
                skills_config.ttlMs,
                skills_config.cacheScope,
            )
        )

    profile_publisher = None
    if mcp_extensions:
        from mcp.server.subscriptions import InMemorySubscriptionBus
        from backend.service.graph_profile import ProfileChangePublisher

        profile_publisher = ProfileChangePublisher(
            graph_storage,
            runtime_extensions.subscription_bus or InMemorySubscriptionBus(),
            graph_service.authorization_hook,
        )
        graph_storage.add_system_listener(profile_publisher.on_event)
        graph_storage.add_reload_listener(profile_publisher.on_event)

    # Keep rebuilt instructions aligned with the tools registered at startup.
    from functools import partial

    mcp_instructions = partial(
        build_mcp_instructions,
        skills_fallback=skills_config.enabled and skills_config.fallback,
        default_write_mode=session_settings.default_write_mode,
    )
    # Initialize MCPServer with dynamic instructions built from schema configuration
    mcp = MCPServer(
        config.mcp_name,
        instructions=mcp_instructions(),
        subscriptions=profile_publisher if mcp_extensions else False,
        **({"extensions": mcp_extensions} if mcp_extensions else {}),
    )
    if mcp_extensions:
        mcp.middleware.append(mcp_extensions[0].resource_access)
        mcp.middleware.append(profile_publisher.listen_filter)
    tools_map = register_mcp_tools(
        mcp,
        graph_service,
        session_registry=session_registry,
        session_manager=session_manager,
        auto_add_registry=auto_add_registry,
        widget_dist_path=config.widget_static_path,
        attachment_access=config.mcp_attachment_tools,
        profile_publisher=profile_publisher,
    )
    chat_service.attach_view_session_tools(tools_map)

    if mcp_extensions:
        from backend.skills.mcp import register_skill_tools

        register_skill_tools(
            mcp,
            mcp_extensions[0],
            graph_service.authorization_hook,
            skills_config.fallback,
        )
        # Skill node changes reach the catalogue without a restart.
        skill_catalog_refresher = SkillCatalogRefresher(mcp, mcp_extensions[0])
        skill_catalog_refresher.follow(graph_storage)
    else:
        skill_catalog_refresher = None
    app.state.skill_catalog_refresher = skill_catalog_refresher

    # Live schema changes: the runtime's coordinator validates and activates;
    # this listener recomputes instructions and schema-derived skills.
    from backend.service.schema_changes import mcp_schema_listener

    schema_changes = runtime.schema_changes
    schema_changes.add_listener(
        mcp_schema_listener(
            mcp,
            mcp_instructions,
            mcp_extensions[0] if mcp_extensions else None,
        )
    )
    app.state.schema_changes = schema_changes

    # Store MCP instance and tools map on app state
    app.state.mcp = mcp
    app.state.tools_map = tools_map

    streamable_session_lifecycle = mount_mcp(app, mcp, tools_map)

    # Direct tool-execution and export endpoints
    register_tool_routes(app, graph_service, tools_map, _auth_active)

    # System / operability routes (favicon, health, info, logout, …).
    # Their paths are disjoint from the /web and /widget static mounts, so the
    # registration order relative to those mounts does not affect resolution.
    register_system_routes(
        app,
        config,
        graph_storage,
        chat_service,
        federation_summary,
        federation_manager,
    )

    # Mount static files for web app and widget
    _mount_static_files(app, config)

    # Federation + agent-system status endpoints
    register_agent_routes(app, agent_registry, graph_service, federation_manager)

    # ARD manifest at the origin root; absent with discovery.mode off. Only
    # public lists skills, so only public follows their sources.
    discovery_cache = (
        DiscoveryManifestCache(discovery_manifest) if discovery_manifest else None
    )
    if discovery_mode == "public":
        skills_extension = mcp_extensions[0] if mcp_extensions else None
        discovery_cache = discovery_manifest_with_skills(skills_extension)
        follow_discovery_sources(
            discovery_cache, graph_storage, schema_changes, skills_extension
        )
    app.state.discovery_manifest = discovery_cache
    register_discovery_routes(app, discovery_cache)

    # Federation read route for other instances; absent unless publishing is on.
    register_federation_routes(
        app,
        graph_storage,
        federation_config.federation,
        build_key_provider(
            federation_config.federation,
            external_provider=runtime_extensions.federation_key_provider,
            reserved_tokens=(config.auth_bearer_token, config.auth_password),
        ),
    )

    async def shutdown():
        """Gracefully shutdown agent registry and event system."""
        if hasattr(app.state, "session_cleanup_task"):
            app.state.session_cleanup_task.cancel()
        if merge_record_retention is not None:
            merge_record_retention.stop()
        if empty_session_cleanup is not None:
            # Not joined: this runs on the loop a delete in flight waits on.
            # The run stops before its next delete.
            empty_session_cleanup.stop(timeout=0)
        if function_scheduler is not None:
            function_scheduler.stop()
        function_invocation_service.controls.close()
        if profile_publisher is not None:
            profile_publisher.loop = None
        if skill_catalog_refresher is not None:
            skill_catalog_refresher.stop()
        runtime.stop()

    # Added last, so outermost, on every deployment: nothing inside ever sees
    # a client-sent gateway assertion header, verified or not.
    app.add_middleware(
        GatewayAssertionStripMiddleware, capture=gateway_verifier is not None
    )

    return app


class _SPAStaticFiles(StaticFiles):
    """StaticFiles that marks HTML documents ``Cache-Control: no-store``.

    The SPA entry (index.html) is auth-guarded. Starlette's StaticFiles sends
    only Last-Modified, so browsers apply heuristic caching and would replay a
    cached authenticated shell after logout — letting a logged-out user reach
    the app by pasting /web/ in the address bar. Forcing revalidation on the
    HTML document makes that navigation hit the server (and 401 → sign-in) while
    the content-hashed JS/CSS assets stay cacheable.
    """

    async def get_response(self, path, scope):
        response = await super().get_response(path, scope)
        if response.headers.get("content-type", "").startswith("text/html"):
            response.headers["Cache-Control"] = "no-store"
        return response


def _mount_static_files(app: FastAPI, config: AppConfig) -> None:
    """
    Mount static file directories for web app and widget.

    Only mounts directories that exist.
    """
    # Mount web app static files
    web_path = Path(config.web_static_path)
    if web_path.exists() and web_path.is_dir():
        app.mount(
            "/web", _SPAStaticFiles(directory=str(web_path), html=True), name="web"
        )
    else:
        # Create fallback route that returns a placeholder
        @app.get("/web/{path:path}")
        async def web_placeholder(path: str) -> JSONResponse:
            return JSONResponse(
                {"error": "Web app not built", "path": str(web_path)}, status_code=404
            )

    # Mount widget static files
    widget_path = Path(config.widget_static_path)
    if widget_path.exists() and widget_path.is_dir():
        app.mount(
            "/widget",
            _SPAStaticFiles(directory=str(widget_path), html=True),
            name="widget",
        )
    else:
        # Create fallback route that returns a placeholder
        @app.get("/widget/{path:path}")
        async def widget_placeholder(path: str) -> JSONResponse:
            return JSONResponse(
                {"error": "Widget not built", "path": str(widget_path)}, status_code=404
            )


def get_app() -> FastAPI:
    """
    Factory function for uvicorn.

    Usage:
        uvicorn backend.api_host.server:get_app --factory
    """
    return create_app()


def main() -> None:
    """Run the application server with environment configuration."""
    import uvicorn

    config = AppConfig.from_env()
    uvicorn.run(
        "backend.api_host.server:get_app",
        factory=True,
        host=config.host,
        port=config.port,
    )
