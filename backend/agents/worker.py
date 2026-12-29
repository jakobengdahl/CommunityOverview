"""
Agent Worker for Event Processing.

Each agent has its own worker that:
- Consumes events from an in-memory queue
- Processes events using the configured LLM and tools
- Logs execution results
"""

import json
import logging
import queue
import threading
import time
from collections import deque
from datetime import datetime, timezone
from typing import Dict, Any, Optional, List, Callable
from dataclasses import dataclass, field, replace
from uuid import uuid4
from backend.runtime.extensions import (
    AdmissionDecision,
    AdmissionRefused,
    RuntimeContext,
    RuntimeEvent,
    RuntimeExtensions,
    bind_execution_context,
    bind_runtime_extensions,
    get_runtime_extensions,
    runtime_context,
)

from .config import AgentConfig, AgentsSettings
from backend.config import agent_modes
from .prompts import build_agent_system_prompt, build_event_user_message
from .llm_client import LLMClient, create_llm_client_from_settings
from .mcp_loader import MCPLoader
from backend.core.events.causation import (
    AGENT_EVENT_RATE_LIMIT,
    AGENT_EVENT_RATE_WINDOW_SECONDS,
    MAX_AGENT_CAUSATION_DEPTH,
    agent_mutation_context,
)
from backend.core.events.dispatcher import _copy_payload
from backend.skills.graph import GraphSkillProvider
from backend.skills.loader import (
    SkillDefinition,
    SkillMetadata,
    SkillsConfig,
    SkillsLoader,
)

from backend.runtime.content_logging import (
    argument_sizes,
    content_logging,
    is_tainted,
    log_failure,
    mark_tainted,
    safe_tool_name,
)
from backend.runtime.attachment_access import ATTACHMENT_TOOLS

logger = logging.getLogger(__name__)


@dataclass
class EventItem:
    """An event queued for processing."""

    event_id: str
    payload: Dict[str, Any]
    enqueued_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))
    context: Optional[RuntimeContext] = None
    attempt: int = 1


@dataclass
class ProcessingResult:
    """Result of processing an event."""

    event_id: str
    agent_id: str
    success: bool
    handled: bool  # Whether the agent decided to handle the event
    summary: str
    actions: List[Dict[str, Any]] = field(default_factory=list)
    graph_changes: List[str] = field(default_factory=list)
    error: Optional[str] = None
    processing_time_ms: float = 0
    turns_used: int = 0


RUN_FAILURE_WITH_ACTIONS = "{text} ({count} earlier tool call(s) attempted.)"


def _traced_actions(llm_result: Dict[str, Any]) -> List[Dict[str, Any]]:
    """The tool calls an LLM result's trace records as attempted.

    A call can still have been refused for bad input or blocked by the executor.
    """
    return [
        {"tool": tc.get("name"), "input": tc.get("input")}
        for turn in llm_result.get("trace", [])
        for tc in turn.get("tool_calls", [])
    ]


def _stopped_at_token_limit(llm_result: Dict[str, Any]) -> bool:
    return any("tool_calls_not_run" in turn for turn in llm_result.get("trace", []))


def _run_failure_text(result: ProcessingResult) -> str:
    """Failure text for run history, which stores no structured failure result."""
    text = result.error or result.summary or "processing failed"
    if result.actions:
        return RUN_FAILURE_WITH_ACTIONS.format(text=text, count=len(result.actions))
    return text


class AgentWorker:
    """
    Background worker that processes events for a single agent.

    The worker:
    - Runs in its own thread
    - Consumes events from an in-memory queue
    - Processes each event using the LLM with available tools
    - Logs results and errors
    """

    def __init__(
        self,
        config: AgentConfig,
        settings: AgentsSettings,
        mcp_loader: MCPLoader,
        graph_service: Optional[Any] = None,
        on_result: Optional[Callable[[ProcessingResult], None]] = None,
        skills_config: Optional[SkillsConfig] = None,
        graph_storage: Optional[Any] = None,
        run_recorder: Optional[Any] = None,
        proposal_store: Optional[Any] = None,
        runtime_extensions=None,
        skill_provider: Optional[GraphSkillProvider] = None,
    ):
        """
        Initialize the agent worker.

        Args:
            config: Agent configuration
            settings: Global agent settings
            mcp_loader: MCP loader for tool access
            graph_service: GraphService for agent tool calls
            on_result: Optional callback for processing results
            skills_config: SkillsConfig for the skills loader
            graph_storage: GraphStorage for reading linked Skill nodes
            run_recorder: Optional AgentRunRecorder for durable run history
            proposal_store: Optional ProposalStore backing agent governance
            skill_provider: The app's GraphSkillProvider for linked Skill nodes
        """
        self.config = config
        self.settings = settings
        self.mcp_loader = mcp_loader
        self.graph_service = graph_service
        self.on_result = on_result
        self._skills_config = skills_config or SkillsConfig()
        self._graph_storage = graph_storage
        self._skill_provider = skill_provider
        self._run_recorder = run_recorder
        self._proposal_store = proposal_store
        storage = graph_storage or getattr(graph_service, "_storage", None)
        configured = getattr(storage, "runtime_extensions", None)
        self._extensions = runtime_extensions or (
            configured
            if isinstance(configured, RuntimeExtensions)
            else get_runtime_extensions()
        )

        # Event queue
        self._queue: queue.Queue[Optional[EventItem]] = queue.Queue()

        # Worker thread
        self._thread: Optional[threading.Thread] = None
        self._running = False
        self._stop_event = threading.Event()
        self._lock = threading.Lock()
        self._guard_lock = threading.Lock()
        self._event_admissions: deque[float] = deque()
        self._pause_reason: Optional[str] = None

        # LLM client (created on demand)
        self._llm_client: Optional[LLMClient] = None

        # Shared skills loader — created once, persists its internal cache across events
        self._skills_loader: Optional[SkillsLoader] = None

        # Cached skills (loaded once per config, reset on reload_config)
        self._cached_skills: Optional[List[SkillDefinition]] = None

        # Statistics
        self.events_processed = 0
        self.events_failed = 0
        self.last_event_at: Optional[datetime] = None

    @property
    def agent_id(self) -> str:
        """Get the agent ID."""
        return self.config.agent_id

    @property
    def is_running(self) -> bool:
        """Check if the worker is running."""
        return self._running

    @property
    def queue_size(self) -> int:
        """Get the current queue size."""
        return self._queue.qsize()

    def start(self) -> None:
        """Start the worker thread."""
        with self._lock:
            if self._running:
                logger.warning(f"Worker {self.agent_id} already running")
                return

            self._stop_event.clear()
            self._running = True
            self._thread = threading.Thread(
                target=self._process_loop,
                name=f"agent-worker-{self.agent_id}",
                daemon=True,
            )
            self._thread.start()
            logger.info(f"Agent worker started: {self.config.name} ({self.agent_id})")

    def stop(self, wait: bool = True, timeout: float = 5.0) -> None:
        """
        Stop the worker thread.

        Args:
            wait: Whether to wait for the thread to finish
            timeout: Maximum time to wait
        """
        with self._lock:
            if not self._running:
                return

            self._running = False
            self._stop_event.set()
            # Send sentinel to unblock the queue
            self._queue.put(None)

        if wait and self._thread:
            self._thread.join(timeout=timeout)
            logger.info(f"Agent worker stopped: {self.config.name}")

    def enqueue(self, event_payload: Dict[str, Any]) -> bool:
        """
        Add an event to the processing queue.

        Args:
            event_payload: The webhook event payload
        """
        event_payload = _copy_payload(event_payload)
        if not self._admit_event(event_payload):
            return False
        event_id = event_payload.get("event_id", "unknown")
        item = EventItem(
            event_id=event_id,
            payload=event_payload,
            context=runtime_context("agent_work", agent_id=self.agent_id),
        )
        self._queue.put(item)
        logger.debug(f"Agent {self.agent_id}: Event {event_id} enqueued")
        return True

    def _admit_event(self, event_payload: Dict[str, Any]) -> bool:
        """Bound agent chains and bursts before they can consume LLM capacity."""
        origin = event_payload.get("origin") or {}
        depth = (
            origin.get("event_causation_depth", 0) if isinstance(origin, dict) else -1
        )
        if type(depth) is int and 0 <= depth < MAX_AGENT_CAUSATION_DEPTH:
            return True
        reason = "Event rejected: causation depth limit exceeded or invalid."
        self._guard_event("loop_guard.rejected", "causation_depth_limit", event_payload)
        logger.warning("Agent %s: %s", self.agent_id, reason)
        if self._run_recorder is not None:
            run_id = self._run_recorder.record_start(
                self.agent_id, self.config.name, event_payload
            )
            self._run_recorder.record_failure(run_id, reason)
        return False

    def _guard_event(self, event_type, reason, payload=None, context=None):
        payload = payload or {}
        origin = payload.get("origin") or {}
        self._extensions.event_sink.emit(
            RuntimeEvent(
                event_type,
                reason,
                context
                or runtime_context(
                    "agent_work",
                    agent_id=self.agent_id,
                    event_id=payload.get("event_id", ""),
                    correlation_id=origin.get("event_correlation_id", "")
                    if isinstance(origin, dict)
                    else "",
                ),
                (self.agent_id,),
            )
        )

    def _processing_delay(self) -> float:
        """Reserve processing capacity; queued events survive temporary throttling."""
        with self._guard_lock:
            now = time.monotonic()
            while (
                self._event_admissions
                and now - self._event_admissions[0] >= AGENT_EVENT_RATE_WINDOW_SECONDS
            ):
                self._event_admissions.popleft()
            if len(self._event_admissions) >= AGENT_EVENT_RATE_LIMIT:
                if self._pause_reason is None:
                    self._guard_event("loop_guard.throttled", "event_rate_limit")
                self._pause_reason = "Agent temporarily paused: event rate limit; queued events resume automatically."
                return max(
                    0.0,
                    self._event_admissions[0] + AGENT_EVENT_RATE_WINDOW_SECONDS - now,
                )
            if self._pause_reason is not None:
                self._guard_event("loop_guard.recovered", "event_rate_recovered")
            self._pause_reason = None
            self._event_admissions.append(now)
            return 0.0

    def reload_config(self, new_config: AgentConfig) -> None:
        """
        Update the agent configuration.

        Args:
            new_config: New configuration to apply
        """
        with self._lock:
            self.config = new_config
            self._llm_client = None
            self._skills_loader = None  # Reset so a fresh loader is created
            self._cached_skills = None  # Force skill reload on next event
            with self._guard_lock:
                self._pause_reason = None
                self._event_admissions.clear()
            logger.info(f"Agent {self.agent_id}: Configuration reloaded")

    def _load_skills(self) -> List[SkillDefinition]:
        """
        Load skills from configured URLs, local skills_dir, and linked Skill graph nodes.

        Called once on first event (or after reload_config) and the result
        is cached for the lifetime of the current config.

        Creates a dedicated event loop (asyncio.new_event_loop) instead of
        asyncio.run() so this is safe to call from threads that may already
        have a running loop or nested calls.
        """
        import asyncio

        skills: List[SkillDefinition] = []
        seen_ids: set = set()  # deduplication key across all three source types

        # Get or create the shared loader under the worker lock to avoid a data
        # race with reload_config(), which nulls self._skills_loader from a
        # different thread while this method may be mid-execution.
        with self._lock:
            if self._skills_loader is None:
                self._skills_loader = SkillsLoader(self._skills_config)
            loader = self._skills_loader

        loop = asyncio.new_event_loop()
        try:
            # Stage 1 → Stage 2 progressive loading for URL-based skills.
            # Metadata (frontmatter) is fetched first; raw text is cached by
            # the loader so the Stage 2 full-content parse adds no HTTP round-trips.
            if self.config.skills_urls:
                try:
                    url_metas: List[SkillMetadata] = loop.run_until_complete(
                        loader.load_metadata_from_urls(self.config.skills_urls)
                    )
                    url_skills = loop.run_until_complete(
                        loader.load_full_skills(url_metas)
                    )
                    for s in url_skills:
                        if s.id not in seen_ids:
                            seen_ids.add(s.id)
                            skills.append(s)
                    logger.info(
                        f"Agent {self.config.name}: Loaded {len(url_skills)} skill(s) from URLs"
                    )
                except Exception as exc:
                    logger.warning(
                        f"Agent {self.config.name}: Skills URL load failed: {exc}"
                    )

            # Stage 1 → Stage 2 for local skills directory
            try:
                local_metas: List[SkillMetadata] = loop.run_until_complete(
                    loader.load_metadata_from_dir()
                )
                local_skills = loop.run_until_complete(
                    loader.load_full_skills(local_metas)
                )
                added = 0
                for s in local_skills:
                    if s.id not in seen_ids:
                        seen_ids.add(s.id)
                        skills.append(s)
                        added += 1
                    else:
                        logger.debug("Skipping duplicate local skill id=%s", s.id)
                if added:
                    logger.info(
                        f"Agent {self.config.name}: Loaded {added} skill(s) from local dir"
                    )
            except Exception as exc:
                logger.warning(
                    f"Agent {self.config.name}: Local skills dir load failed: {exc}"
                )
        finally:
            loop.close()

        # Load from linked Skill nodes in the graph
        provider = self._skill_provider or (
            self._graph_storage and GraphSkillProvider(self._graph_storage)
        )
        if self.config.skill_node_ids and provider:
            for node_id in self.config.skill_node_ids:
                try:
                    skill = provider.skill_definition(
                        node_id, self._skills_config.max_skill_body_chars
                    )
                    if skill is None:
                        logger.debug("Node %s is no usable Skill node", node_id)
                        continue
                    if skill.id not in seen_ids:
                        seen_ids.add(skill.id)
                        skills.append(skill)
                        logger.debug("Loaded Skill node: %s", skill.name)
                    else:
                        logger.debug("Skipping duplicate graph skill id=%s", skill.id)
                except Exception as exc:
                    logger.warning("Failed to load Skill node %s: %s", node_id, exc)

        return skills

    def _process_loop(self) -> None:
        """Main processing loop."""
        while self._running:
            try:
                # Wait for next event with timeout
                item = self._queue.get(timeout=1.0)

                if item is None:
                    # Sentinel value, exit loop
                    break

                self._process_event(item)

            except queue.Empty:
                # Timeout, continue loop
                continue
            except Exception as e:
                log_failure(
                    logger,
                    logging.ERROR,
                    "processing_loop_failed",
                    e,
                    context=f"Agent {self.agent_id}",
                )

    def _process_event(self, item: EventItem) -> None:
        """Process a single event."""
        if not self._admit_event(item.payload):
            return
        origin = item.payload.get("origin") or {}
        context = replace(
            item.context or runtime_context("agent_work", agent_id=self.agent_id),
            event_id=item.event_id,
            causation_depth=origin.get("event_causation_depth", 0) + 1,
            correlation_id=origin.get("event_correlation_id") or item.event_id,
            attempt=item.attempt,
        )
        while not self._stop_event.is_set():
            with bind_execution_context(context):
                delay = self._processing_delay()
            if not delay:
                break
            if self._stop_event.wait(min(delay, 1.0)):
                return
        if self._stop_event.is_set():
            return
        start_time = time.time()
        event_payload = item.payload
        event_id = item.event_id

        logger.info(
            f"Agent {self.config.name}: Processing event {event_id} "
            f"(type: {event_payload.get('event_type', 'unknown')})"
        )

        tainted = False
        run_id = None
        if self._run_recorder is not None:
            run_id = self._run_recorder.record_start(
                self.agent_id, self.config.name, event_payload
            )

        try:
            context = replace(context, run_id=run_id or str(uuid4()))
            while True:
                if self._stop_event.is_set():
                    raise AdmissionRefused(
                        AdmissionDecision("deny", "execution_stopped")
                    )
                decision = self._extensions.admit(context)
                if decision.outcome == "allow":
                    break
                if decision.outcome == "deny":
                    raise AdmissionRefused(decision)
                if self._stop_event.wait(max(0, decision.retry_at - time.time())):
                    raise AdmissionRefused(
                        AdmissionDecision("deny", "execution_stopped")
                    )
                item.attempt += 1
                context = replace(context, attempt=item.attempt)
                # A deferral may outlive the original guard reservation. Judge
                # the retry independently, so admission cannot shift a burst
                # past the core's processing-rate window.
                while not self._stop_event.is_set():
                    with bind_execution_context(context):
                        delay = self._processing_delay()
                    if not delay:
                        break
                    if self._stop_event.wait(min(delay, 1.0)):
                        raise AdmissionRefused(
                            AdmissionDecision("deny", "execution_stopped")
                        )
            # Per run, so a built-in definition removed from the configuration
            # since the worker started fails the run instead of running stale.
            run_setup = agent_modes.resolve_core_run(
                self.agent_id,
                self.config.mode_metadata(),
                self.config.prompts.task_prompt,
                self.config.mcp_integration_ids,
            )

            # Ensure LLM client is ready
            if not self._llm_client:
                self._llm_client = self._create_llm_client()

            # Get tools for this agent's integrations
            if (
                run_setup.get("exact_integrations")
                and not run_setup["mcp_integration_ids"]
            ):
                tool_definitions = []
            else:
                tool_definitions = self.mcp_loader.get_tool_definitions(
                    integration_ids=run_setup["mcp_integration_ids"]
                )

            unavailable = self.mcp_loader.unavailable_integrations(
                run_setup["mcp_integration_ids"]
            )
            if unavailable:
                logger.warning(
                    "Agent %s: requested integrations unavailable: %s",
                    self.config.name,
                    unavailable,
                )

            from .governance import coerce_autonomy, filter_tool_definitions
            from backend.runtime.attachment_access import agent_attachment_access

            def resolve_attachment_access():
                storage = self._graph_storage or getattr(
                    self.graph_service, "_storage", None
                )
                node = storage.get_node(self.agent_id) if storage is not None else None
                if node is None:
                    return "none"
                return agent_attachment_access(
                    (node.metadata or {}).get("attachment_access", "none"),
                    agent_id=self.agent_id,
                )

            tool_definitions = filter_tool_definitions(
                tool_definitions,
                autonomy_level=coerce_autonomy(self.config.autonomy_level),
                tool_allowlist=self.config.tool_allowlist,
                mcp_loader=self.mcp_loader,
                attachment_access=resolve_attachment_access(),
                proposal_store_available=self._proposal_store is not None,
            )

            tool_names = [t["name"] for t in tool_definitions]

            # Get schema context from graph service (if available)
            schema = None
            if self.graph_service and hasattr(self.graph_service, "get_schema"):
                try:
                    schema = self.graph_service.get_schema()
                except Exception as e:
                    log_failure(
                        logger,
                        logging.WARNING,
                        "schema_load_failed",
                        e,
                        context=f"Agent {self.config.name}",
                    )

            # Load skills lazily (once per config lifecycle)
            if self._cached_skills is None:
                self._cached_skills = self._load_skills()

            # Build system prompt
            system_prompt = build_agent_system_prompt(
                task_prompt=run_setup["task_prompt"],
                available_tools=tool_names,
                schema=schema,
                skills=self._cached_skills or None,
                unavailable_integrations=unavailable or None,
                stringency=self.config.stringency,
            )

            # Build user message with event
            user_message = build_event_user_message(event_payload)

            # Create tool executor, gated by the agent's autonomy level and tool
            # allowlist. Mutating tools under an approval-gated level become
            # durable proposals instead of executing.
            tool_executor = self.mcp_loader.create_tool_executor(
                graph_service=self.graph_service,
                agent_id=self.agent_id,
            )
            from .governance import AutonomyGate

            origin = event_payload.get("origin") or {}
            gate = AutonomyGate(
                autonomy_level=coerce_autonomy(self.config.autonomy_level),
                tool_allowlist=self.config.tool_allowlist,
                mcp_loader=self.mcp_loader,
                proposal_store=self._proposal_store,
                agent_id=self.agent_id,
                agent_name=self.config.name,
                run_id=run_id,
                correlation_id=origin.get("event_correlation_id"),
                attachment_access_resolver=resolve_attachment_access,
                authorization_hook=getattr(
                    self.graph_service, "authorization_hook", None
                ),
            )
            tool_executor = gate.wrap(tool_executor)

            execute_tool = tool_executor

            def tool_executor(name: str, arguments: Dict[str, Any]) -> Any:
                nonlocal tainted
                if self._pause_reason is not None:
                    return {"error": self._pause_reason}
                with agent_mutation_context(self.agent_id, event_payload):
                    try:
                        tool_result = execute_tool(name, arguments)
                        if (
                            isinstance(tool_result, dict)
                            and tool_result.get("untrusted_content") is True
                        ):
                            mark_tainted()
                        return tool_result
                    finally:
                        # Keep failure logs redacted even if persisting taint fails.
                        tainted = tainted or is_tainted()

            # Bind identity across the loop, including refusals before dispatch.
            from backend.service.attachment_tools import tool_caller

            # Execute with tools
            with (
                content_logging(known_tools=tool_names),
                tool_caller("agent", self.agent_id),
                bind_execution_context(context),
                bind_runtime_extensions(
                    self._extensions, admission_wait=self._stop_event.wait
                ),
            ):
                result = self._llm_client.execute_with_tools(
                    system_prompt=system_prompt,
                    user_message=user_message,
                    tools=tool_definitions,
                    tool_executor=tool_executor,
                    max_turns=self.settings.max_agent_turns,
                )

            # Log detailed trace (reasoning and tool calls)
            self._log_execution_trace(result, tainted=tainted, known_tools=tool_names)

            # Parse the agent's response
            processing_result = self._parse_agent_response(
                event_id=event_id,
                llm_result=result,
                start_time=start_time,
            )

            self.events_processed += 1
            self.last_event_at = datetime.now(timezone.utc)

            logger.info(
                f"Agent {self.config.name}: Event {event_id} processed - "
                f"handled={processing_result.handled}, "
                f"actions={len(processing_result.actions)}, "
                f"time={processing_result.processing_time_ms:.0f}ms"
            )

        except Exception as e:
            log_failure(
                logger,
                logging.ERROR,
                "event_failed",
                e,
                redact=tainted,
                context=f"Agent {self.config.name}: Event {event_id}",
            )
            self.events_failed += 1

            failure_text = f"event_failed ({type(e).__name__})" if tainted else str(e)
            processing_result = ProcessingResult(
                event_id=event_id,
                agent_id=self.agent_id,
                success=False,
                handled=False,
                summary=failure_text,
                error=failure_text,
                processing_time_ms=(time.time() - start_time) * 1000,
            )

        # Record the terminal outcome in durable run history.
        if self._run_recorder is not None and run_id is not None:
            if processing_result.success:
                self._run_recorder.record_success(
                    run_id,
                    result={
                        "handled": processing_result.handled,
                        "summary": (processing_result.summary or "")[:500],
                        "actions": len(processing_result.actions),
                        "turns": processing_result.turns_used,
                    },
                )
            else:
                self._run_recorder.record_failure(
                    run_id, _run_failure_text(processing_result)
                )

        # Notify callback if set
        if self.on_result:
            try:
                self.on_result(processing_result)
            except Exception as e:
                log_failure(
                    logger, logging.ERROR, "result_callback_failed", e, redact=tainted
                )

    def _log_execution_trace(
        self, result: Dict[str, Any], *, tainted=False, known_tools=()
    ) -> None:
        """Keep ordinary diagnostics while respecting the run's content boundary."""
        agent_name = self.config.name
        for turn in result.get("trace", []):
            turn_num = turn.get("turn", "?")
            text = turn.get("text_response")
            if text and not tainted:
                logger.info(
                    "Agent %s [turn %s] reasoning: %s", agent_name, turn_num, text[:500]
                )
            for tc in turn.get("tool_calls", []):
                name = tc.get("name", "?")
                arguments = tc.get("input", {})
                if tainted or name.removeprefix("GRAPH__") in ATTACHMENT_TOOLS:
                    logger.info(
                        "Agent %s [turn %s] tool call: %s %s",
                        agent_name,
                        turn_num,
                        safe_tool_name(name, known_tools),
                        argument_sizes(arguments),
                    )
                else:
                    logger.info(
                        "Agent %s [turn %s] tool call: %s(%s)",
                        agent_name,
                        turn_num,
                        name,
                        json.dumps(arguments, default=str, ensure_ascii=False)[:300],
                    )
        final = result.get("final_response")
        if final and not tainted:
            logger.info("Agent %s final response: %s", agent_name, final[:500])
        if not result.get("success"):
            logger.warning(
                "Agent %s error_code=execution_failed%s",
                agent_name,
                "" if tainted else f" error={result.get('error', 'unknown')}",
            )

    def _create_llm_client(self) -> LLMClient:
        """Create the LLM client, resolving the agent's model profile if configured."""
        return create_llm_client_from_settings(
            self.settings, self.config.model_profile_id
        )

    def _parse_agent_response(
        self,
        event_id: str,
        llm_result: Dict[str, Any],
        start_time: float,
    ) -> ProcessingResult:
        """Parse the LLM result into a ProcessingResult."""
        processing_time_ms = (time.time() - start_time) * 1000

        if not llm_result.get("success"):
            return ProcessingResult(
                event_id=event_id,
                agent_id=self.agent_id,
                success=False,
                handled=False,
                summary=llm_result.get("error", "Unknown error"),
                actions=_traced_actions(llm_result)
                if _stopped_at_token_limit(llm_result)
                else [],
                error=llm_result.get("error"),
                processing_time_ms=processing_time_ms,
                turns_used=llm_result.get("turns", 0),
            )

        # Try to parse the final response as JSON
        final_response = llm_result.get("final_response", "")
        handled = True
        summary = final_response
        actions = []
        graph_changes = []

        # Try to extract structured response
        try:
            # Look for JSON in the response
            if "{" in final_response:
                # Find JSON block
                start_idx = final_response.find("{")
                end_idx = final_response.rfind("}") + 1
                json_str = final_response[start_idx:end_idx]
                parsed = json.loads(json_str)

                handled = parsed.get("handled", True)
                summary = parsed.get("summary", final_response)
                actions = parsed.get("actions", [])
                graph_changes = parsed.get("graph_changes", [])

        except (json.JSONDecodeError, ValueError):
            # Not valid JSON, use raw response
            pass

        # The final response is model output: its "actions" may not be a list
        if not isinstance(actions, list):
            actions = []

        # Extract actions from trace
        actions.extend(_traced_actions(llm_result))

        return ProcessingResult(
            event_id=event_id,
            agent_id=self.agent_id,
            success=True,
            handled=handled,
            summary=summary,
            actions=actions,
            graph_changes=graph_changes,
            processing_time_ms=processing_time_ms,
            turns_used=llm_result.get("turns", 0),
        )

    def get_status(self) -> Dict[str, Any]:
        """Get worker status information."""
        return {
            "agent_id": self.agent_id,
            "agent_name": self.config.name,
            "enabled": self.config.enabled,
            "running": self._running,
            "paused": self._pause_reason is not None,
            "pause_reason": self._pause_reason,
            "queue_size": self.queue_size,
            "events_processed": self.events_processed,
            "events_failed": self.events_failed,
            "last_event_at": (
                self.last_event_at.isoformat() if self.last_event_at else None
            ),
            "mcp_integrations": self.config.mcp_integration_ids,
        }
