"""
Agent Registry for Managing Agent Workers.

The registry:
- Loads Agent nodes from the graph at startup
- Starts workers for enabled agents
- Handles agent lifecycle (create, update, delete)
- Routes events to agent queues
"""

import logging
import threading
from typing import Dict, Any, Optional, List, Callable, TYPE_CHECKING

from .config import AgentConfig, AgentsSettings
from .worker import AgentWorker, ProcessingResult
from .mcp_loader import MCPLoader
from .scheduler import AgentScheduler
from .run_history import AgentRunRecorder, STATUS_TO_STATE
from .run_history_retention import RetentionSweeper
from .execution import (
    ExecutionKind,
    ExecutionStore,
    InMemoryExecutionStore,
    RetryPolicy,
    SqliteExecutionStore,
)
from .governance import (
    GovernanceManager,
    InMemoryProposalStore,
    ProposalStore,
    SqliteProposalStore,
)
from .governance.gate import original_tool_name
from backend.runtime.attachment_access import (
    ATTACHMENT_WRITE_TOOLS,
    agent_attachment_access,
    attachment_tool_refusal,
)
from backend.service.attachment_tools import (
    approved_write,
    audit_attachment_refusal,
    tool_caller,
)
from backend.skills.loader import SkillsConfig

if TYPE_CHECKING:
    from backend.core import GraphStorage
    from backend.service import GraphService

logger = logging.getLogger(__name__)


class AgentRegistry:
    """
    Central registry for managing agent workers.

    Responsibilities:
    - Load agent configurations from the graph
    - Start/stop/reload agent workers
    - Route events to appropriate agent queues
    - Handle agent node mutations (create/update/delete)
    """

    def __init__(
        self,
        settings: AgentsSettings,
        graph_storage: "GraphStorage",
        graph_service: "GraphService",
        skills_config: Optional[SkillsConfig] = None,
        execution_store: Optional[ExecutionStore] = None,
        proposal_store: Optional[ProposalStore] = None,
        skill_provider=None,
    ):
        """
        Initialize the agent registry.

        Args:
            settings: Global agent settings
            graph_storage: GraphStorage for reading agent and skill nodes
            graph_service: GraphService for agent tool calls
            skills_config: Configuration for the skills loading system
            execution_store: Store backing durable AgentRun history. When None,
                one is created from settings.run_history_db (SQLite when set,
                otherwise a volatile in-memory store). Injectable for tests.
            proposal_store: Store backing durable agent proposals (governance).
                When None, one is created from settings.governance_db. Injectable
                for tests.
            skill_provider: The app's GraphSkillProvider for linked Skill nodes.
        """
        self.settings = settings
        self._skill_provider = skill_provider
        self._storage = graph_storage
        self._service = graph_service
        self._skills_config = skills_config or SkillsConfig()

        # Durable AgentRun history sink. max_attempts=1 so a failed run is
        # terminal (recorded as failed) rather than rescheduled — history
        # records outcomes, it does not re-run work.
        if execution_store is None:
            history_policy = RetryPolicy(max_attempts=1)
            if settings.run_history_db:
                execution_store = SqliteExecutionStore(
                    settings.run_history_db, retry_policy=history_policy
                )
            else:
                execution_store = InMemoryExecutionStore(retry_policy=history_policy)
        self._run_recorder = AgentRunRecorder(execution_store)

        # Durable agent governance: proposals with persistent approve/reject.
        if proposal_store is None:
            if settings.governance_db:
                proposal_store = SqliteProposalStore(settings.governance_db)
            else:
                proposal_store = InMemoryProposalStore()
        self._proposal_store = proposal_store
        self._retention = settings.run_history_retention
        self._retention_sweeper = RetentionSweeper(
            execution_store, self._retention, proposal_store=proposal_store
        )
        self._governance = GovernanceManager(
            proposal_store, executor_factory=self._build_apply_executor
        )

        # Active workers
        self._workers: Dict[str, AgentWorker] = {}
        self._lock = threading.Lock()
        self._init_lock = threading.Lock()  # serialises _ensure_initialized()

        # MCP loader (shared across agents)
        self._mcp_loader: Optional[MCPLoader] = None

        # Subscription to agent mapping
        # Maps subscription_id -> agent_id
        self._subscription_agent_map: Dict[str, str] = {}

        # Result callback
        self._on_result: Optional[Callable[[ProcessingResult], None]] = None

        # Time-based scheduler (shared, started alongside the registry)
        self._scheduler = AgentScheduler()

    @property
    def run_history_store(self):
        """The shared one-attempt history store for agents and functions."""
        return self._run_recorder.store

    @property
    def is_enabled(self) -> bool:
        """Check if the agent system is enabled."""
        return self.settings.enabled

    def set_result_callback(
        self,
        callback: Callable[[ProcessingResult], None],
    ) -> None:
        """Set a callback for processing results."""
        self._on_result = callback

    def _ensure_initialized(self) -> bool:
        """
        Ensure the agent runtime is initialized (MCP loader connected).

        Called lazily when agents are created dynamically, handling the case
        where AGENTS_ENABLED was not set at startup but a user creates an
        agent via the UI.

        Returns:
            True if initialized successfully, False on error.
        """
        if self._mcp_loader is not None:
            return True

        # Double-checked locking: serialise concurrent callers (e.g. two rapid
        # handle_agent_updated() calls) so MCPLoader is only connected once.
        with self._init_lock:
            if self._mcp_loader is not None:
                return True

            self._mcp_loader = MCPLoader(self.settings.mcp_integrations)

            try:
                tool_results = self._mcp_loader.connect_all()
                total_tools = sum(len(tools) for tools in tool_results.values())
                logger.info(
                    f"MCP loader initialized: {total_tools} tools "
                    f"from {len(tool_results)} integrations"
                )
            except Exception as e:
                logger.error(f"Failed to initialize MCP loader: {e}")
                self._mcp_loader = None
                return False

        return True

    def start(self) -> None:
        """
        Start the agent registry.

        Loads agent configurations and starts workers for enabled agents.
        """
        # Retention applies to history already at rest, so it runs even when
        # the agent runtime itself is disabled. A no-op when unconfigured.
        self._retention_sweeper.start()

        if not self.settings.enabled:
            logger.info("Agent system is disabled, skipping startup")
            return

        logger.info("Starting agent registry...")

        # Initialize MCP loader with configured integrations
        if not self._ensure_initialized():
            return

        # Load and start agents
        agents = self._load_agents()
        logger.info(f"Found {len(agents)} agent node(s)")

        started_count = 0
        for agent_config in agents:
            if agent_config.enabled and agent_config.runs_in_core:
                try:
                    self._start_worker(agent_config)
                    started_count += 1
                except Exception as e:
                    logger.error(f"Failed to start agent {agent_config.name}: {e}")

        logger.info(f"Agent registry started: {started_count} agent worker(s) running")

    def stop(self) -> None:
        """Stop all agent workers."""
        logger.info("Stopping agent registry...")

        self._scheduler.stop()
        self._retention_sweeper.stop()

        with self._lock:
            for agent_id, worker in list(self._workers.items()):
                try:
                    worker.stop(wait=True, timeout=5.0)
                except Exception as e:
                    logger.error(f"Error stopping worker {agent_id}: {e}")

            self._workers.clear()
            self._subscription_agent_map.clear()

        # Disconnect MCP loader
        if self._mcp_loader:
            self._mcp_loader.disconnect_all()

        logger.info("Agent registry stopped")

    def _load_agents(self) -> List[AgentConfig]:
        """Load all Agent nodes from the graph."""
        agents = []

        for node in self._storage.nodes.values():
            node_type = (
                node.type.value if hasattr(node.type, "value") else str(node.type)
            )
            if node_type != "Agent":
                continue

            try:
                config = AgentConfig.from_node(node)
                agents.append(config)
            except Exception as e:
                logger.warning(f"Failed to parse agent node {node.id}: {e}")

        return agents

    def _start_worker(self, config: AgentConfig) -> None:
        """Start a worker for an agent."""
        worker = None
        with self._lock:
            if config.agent_id in self._workers:
                logger.warning(f"Worker already exists for agent {config.agent_id}")
                return

            worker = AgentWorker(
                config=config,
                settings=self.settings,
                mcp_loader=self._mcp_loader,
                graph_service=self._service,
                on_result=self._on_result,
                skills_config=self._skills_config,
                graph_storage=self._storage,
                run_recorder=self._run_recorder,
                proposal_store=self._proposal_store,
                skill_provider=self._skill_provider,
            )
            worker.start()
            self._workers[config.agent_id] = worker

            # Register subscription mapping
            if config.subscription_id:
                self._subscription_agent_map[config.subscription_id] = config.agent_id
                logger.debug(
                    f"Registered subscription {config.subscription_id} -> agent {config.agent_id}"
                )

        if worker is not None:
            self._scheduler.register(config.agent_id, config, worker)
            if self.settings.scheduler_enabled:
                # idempotent; also covers dynamic-agent creation when AGENTS_ENABLED
                # was false at boot
                self._scheduler.start()

    def _stop_worker(self, agent_id: str) -> None:
        """Stop a worker for an agent."""
        self._scheduler.unregister(agent_id)
        with self._lock:
            worker = self._workers.pop(agent_id, None)
            if worker:
                # Remove subscription mapping
                sub_id = worker.config.subscription_id
                if sub_id and sub_id in self._subscription_agent_map:
                    del self._subscription_agent_map[sub_id]

                worker.stop(wait=True)

    def enqueue(self, agent_id: str, event_payload: Dict[str, Any]) -> bool:
        """
        Enqueue an event for a specific agent.

        Args:
            agent_id: Target agent ID
            event_payload: Event payload

        Returns:
            True if event was enqueued, False if agent not found
        """
        with self._lock:
            worker = self._workers.get(agent_id)
            if not worker:
                logger.warning(f"No worker found for agent {agent_id}")
                return False

            return worker.enqueue(event_payload) is not False

    def enqueue_for_subscription(
        self,
        subscription_id: str,
        event_payload: Dict[str, Any],
    ) -> bool:
        """
        Enqueue an event for the agent linked to a subscription.

        Args:
            subscription_id: EventSubscription node ID
            event_payload: Event payload

        Returns:
            True if event was enqueued, False if no agent found
        """
        with self._lock:
            agent_id = self._subscription_agent_map.get(subscription_id)
            if not agent_id:
                return False

            worker = self._workers.get(agent_id)
            if not worker:
                logger.warning(
                    f"Agent {agent_id} registered for subscription {subscription_id} "
                    f"but no worker found"
                )
                return False

            if worker.enqueue(event_payload) is False:
                return False
            logger.debug(
                f"Routed event to agent {agent_id} via subscription {subscription_id}"
            )
            return True

    def is_agent_subscription(self, subscription_id: str) -> bool:
        """Check if a subscription is linked to an agent."""
        with self._lock:
            return subscription_id in self._subscription_agent_map

    def get_agent_for_subscription(self, subscription_id: str) -> Optional[str]:
        """Get the agent ID for a subscription."""
        with self._lock:
            return self._subscription_agent_map.get(subscription_id)

    def handle_agent_created(self, node_id: str) -> None:
        """Handle creation of a new Agent node."""
        node = self._storage.get_node(node_id)
        if not node:
            return

        node_type = node.type.value if hasattr(node.type, "value") else str(node.type)
        if node_type != "Agent":
            return

        try:
            config = AgentConfig.from_node(node)
            if config.enabled and config.runs_in_core:
                # Ensure runtime is initialized (handles dynamic creation
                # when AGENTS_ENABLED was not set at startup)
                if not self._ensure_initialized():
                    logger.error(
                        f"Cannot start agent {config.name}: MCP initialization failed"
                    )
                    return

                # Auto-enable agent system when agents are created dynamically
                if not self.settings.enabled:
                    self.settings.enabled = True
                    logger.info("Agent system auto-enabled (agent created dynamically)")

                self._start_worker(config)
                logger.info(f"Started worker for new agent: {config.name}")
        except Exception as e:
            logger.error(f"Failed to start worker for new agent {node_id}: {e}")

    def handle_agent_updated(self, node_id: str) -> None:
        """Handle update of an Agent node."""
        node = self._storage.get_node(node_id)
        if not node:
            # Node was deleted
            self._stop_worker(node_id)
            return

        node_type = node.type.value if hasattr(node.type, "value") else str(node.type)
        if node_type != "Agent":
            return

        try:
            config = AgentConfig.from_node(node)

            # Determine what action to take (and apply in-lock updates) while holding
            # the lock, then perform start/stop actions outside it — _start_worker and
            # _stop_worker each acquire the lock themselves, so we must not hold it here.
            should_start = False
            should_stop = False
            worker_to_reschedule = None

            with self._lock:
                existing_worker = self._workers.get(node_id)

                # An external (or invalid) mode runs no core worker; switching
                # to one stops the worker like disabling does.
                if config.enabled and config.runs_in_core:
                    if existing_worker:
                        existing_worker.reload_config(config)

                        # Update subscription mapping
                        old_sub_id = None
                        for sub_id, agent_id in list(
                            self._subscription_agent_map.items()
                        ):
                            if agent_id == node_id:
                                old_sub_id = sub_id
                                break

                        if old_sub_id and old_sub_id != config.subscription_id:
                            del self._subscription_agent_map[old_sub_id]

                        if config.subscription_id:
                            self._subscription_agent_map[config.subscription_id] = (
                                node_id
                            )

                        logger.info(f"Reloaded agent: {config.name}")
                        worker_to_reschedule = existing_worker
                    else:
                        should_start = True
                else:
                    if existing_worker:
                        should_stop = True

            if worker_to_reschedule is not None:
                self._scheduler.unregister(node_id)
                self._scheduler.register(node_id, config, worker_to_reschedule)
                if self.settings.scheduler_enabled:
                    self._scheduler.start()  # idempotent; needed if schedule was just added

            if should_start:
                if self._ensure_initialized():
                    if not self.settings.enabled:
                        self.settings.enabled = True
                        logger.info(
                            "Agent system auto-enabled (agent enabled dynamically)"
                        )
                    self._start_worker(config)
                    logger.info(f"Started worker for enabled agent: {config.name}")
                else:
                    logger.error(
                        f"Cannot start agent {config.name}: MCP initialization failed"
                    )
            elif should_stop:
                self._stop_worker(node_id)
                logger.info(f"Stopped worker for disabled agent: {config.name}")

        except Exception as e:
            logger.error(f"Failed to handle agent update {node_id}: {e}")

    def handle_agent_deleted(self, node_id: str) -> None:
        """Handle deletion of an Agent node."""
        self._stop_worker(node_id)
        logger.info(f"Stopped worker for deleted agent: {node_id}")

    def get_worker_status(self, agent_id: str) -> Optional[Dict[str, Any]]:
        """Get status of a specific worker."""
        with self._lock:
            worker = self._workers.get(agent_id)
            if worker:
                return worker.get_status()
        return None

    def get_all_status(self) -> Dict[str, Any]:
        """Get status of all workers and the registry."""
        with self._lock:
            workers_status = {
                agent_id: worker.get_status()
                for agent_id, worker in self._workers.items()
            }

            return {
                "enabled": self.settings.enabled,
                "worker_count": len(self._workers),
                "subscription_count": len(self._subscription_agent_map),
                "mcp_integrations": [
                    i.to_dict() for i in self.settings.mcp_integrations
                ],
                "workers": workers_status,
            }

    def list_workers(self) -> List[str]:
        """List all active worker agent IDs."""
        with self._lock:
            return list(self._workers.keys())

    def list_runs(
        self,
        *,
        agent_id: Optional[str] = None,
        kind: Optional[str] = None,
        status: Optional[str] = None,
        limit: Optional[int] = None,
    ) -> List[Dict[str, Any]]:
        """
        Return durable AgentRun history, newest-first.

        ``kind`` filters by trigger ("scheduled" | "event"); ``status`` filters
        by the AgentRun status vocabulary ("queued" | "running" | "succeeded" |
        "failed" | "cancelled"). Unknown filter values yield an empty result.
        """
        kind_enum = None
        if kind is not None:
            try:
                kind_enum = ExecutionKind(kind)
            except ValueError:
                return []
        states = None
        if status is not None:
            state = STATUS_TO_STATE.get(status)
            if state is None:
                return []
            states = [state]
        return self._run_recorder.list_runs(
            agent_id=agent_id,
            kind=kind_enum,
            states=states,
            limit=limit,
            created_after=self._retention.read_cutoff(),
        )

    def get_run(self, run_id: str) -> Optional[Dict[str, Any]]:
        """Return a single AgentRun by id, or None (also outside the read window)."""
        return self._run_recorder.get_run(
            run_id, created_after=self._retention.read_cutoff()
        )

    def get_run_retention_policy(self) -> Dict[str, Any]:
        """The effective run-history retention policy and the last sweep's record."""
        last = self._retention_sweeper.last_report
        return {
            **self._retention.to_dict(),
            "last_sweep": last.to_dict() if last is not None else None,
        }

    # ------------------------------------------------------------------
    # Governance: proposals
    # ------------------------------------------------------------------

    def _build_apply_executor(self, agent_id: str):
        """Raw (ungated) tool executor used to apply an approved proposal."""
        self._ensure_initialized()
        raw = self._mcp_loader.create_tool_executor(
            graph_service=self._service, agent_id=agent_id
        )

        def apply(tool, arguments):
            original = original_tool_name(self._mcp_loader, tool)
            worker = self._workers.get(agent_id)
            unavailable = worker is None or not worker.config.enabled
            if unavailable or worker.get_status()["paused"]:
                if original in ATTACHMENT_WRITE_TOOLS:
                    with tool_caller("agent", agent_id), approved_write():
                        audit_attachment_refusal(original, "agent_unavailable")
                if unavailable:
                    raise ValueError("Agent is unavailable or disabled")
                raise ValueError(
                    "Agent is paused; retry with a new proposal after recovery"
                )
            if original in ATTACHMENT_WRITE_TOOLS:
                # Re-resolve the proposing Agent's grant from storage, so a
                # grant revoked or an Agent deleted since also stops queued writes.
                node = self._service.storage.get_node(agent_id)
                refused = attachment_tool_refusal(
                    original,
                    agent_attachment_access(
                        (node.metadata or {}).get("attachment_access", "none")
                        if node is not None
                        else "none",
                        agent_id=agent_id,
                    ),
                    self._service.authorization_hook,
                )
                with tool_caller("agent", agent_id), approved_write():
                    if refused is not None:
                        audit_attachment_refusal(original, refused["error_code"])
                        return refused
                    return raw(tool, arguments)
            return raw(tool, arguments)

        return apply

    def list_proposals(
        self,
        *,
        agent_id: Optional[str] = None,
        status: Optional[str] = None,
        limit: Optional[int] = None,
    ) -> List[Dict[str, Any]]:
        """List agent proposals, newest-first. Unknown status → empty."""
        return self._governance.list_proposals(
            agent_id=agent_id, status=status, limit=limit
        )

    def get_proposal(self, proposal_id: str) -> Optional[Dict[str, Any]]:
        """Return a single proposal by id, or None."""
        return self._governance.get_proposal(proposal_id)

    def approve_proposal(
        self, proposal_id: str, *, decided_by: Optional[str] = None
    ) -> Optional[Dict[str, Any]]:
        """Approve a proposal; applies the action for act_after_approval agents."""
        return self._governance.approve(proposal_id, decided_by=decided_by)

    def reject_proposal(
        self, proposal_id: str, *, decided_by: Optional[str] = None
    ) -> Optional[Dict[str, Any]]:
        """Reject a proposal."""
        return self._governance.reject(proposal_id, decided_by=decided_by)

    def get_available_mcp_integrations(self) -> List[Dict[str, Any]]:
        """Get list of available MCP integrations for UI."""
        return [i.to_dict() for i in self.settings.mcp_integrations]

    def get_schedules(self) -> List[Dict[str, Any]]:
        """
        Return schedule metadata for all active agents that have a schedule set.

        Intended for SaaS / infrastructure layers that manage external schedulers
        (e.g. GCP Cloud Scheduler).  Each entry contains enough information to
        create or reconcile a Cloud Scheduler job:

            - agent_id    → use as the job name / resource label
            - trigger_path → POST to this path to fire the agent
            - schedule.cron / schedule.timezone → job schedule
        """
        with self._lock:
            result = []
            for agent_id, worker in self._workers.items():
                schedule = worker.config.schedule
                if not schedule:
                    continue
                result.append(
                    {
                        "agent_id": agent_id,
                        "agent_name": worker.config.name,
                        "trigger_path": f"/agents/{agent_id}/trigger",
                        "schedule": schedule.to_dict(),
                    }
                )
        return result

    def trigger_agent(self, agent_id: str) -> bool:
        """
        Enqueue a scheduled_trigger event for the given agent.

        Intended for the POST /agents/{id}/trigger HTTP endpoint so that
        external schedulers (e.g. GCP Cloud Scheduler) can fire an agent on
        demand without requiring the in-process AgentScheduler to be running.

        Returns True if the event was enqueued, False if no worker exists.
        """
        from .scheduler import _build_payload
        from datetime import datetime, timezone

        with self._lock:
            worker = self._workers.get(agent_id)
            if not worker:
                return False
            config = worker.config

        if not config.schedule:
            logger.warning(
                "trigger_agent: agent %s has no schedule configured", agent_id
            )
            return False

        payload = _build_payload(config, datetime.now(timezone.utc))
        if worker.enqueue(payload) is False:
            return False
        logger.info(
            "External trigger: enqueued scheduled_trigger for agent %s", agent_id
        )
        return True
