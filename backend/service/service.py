"""
GraphService - thin facade over the service sub-modules.

All business logic lives in the four focused modules:
  access.py    — authorization and visibility helpers
  queries.py   — read-only operations
  mutations.py — write operations
  views.py     — saved views and export

Callers (rest_api.py, mcp_tools.py, …) continue to use this class unchanged;
public method signatures are preserved exactly.
"""

import functools
import inspect
from contextlib import ExitStack, contextmanager
from functools import partial
from typing import (
    TYPE_CHECKING,
    Any,
    AsyncIterator,
    Callable,
    Dict,
    Iterator,
    List,
    Optional,
    Union,
)

from backend.core import GraphStorage, layer_store, system_node_rules
from backend.core.session_manager import LayoutBusy
from backend.core.session_routing import WRITE, call_arguments
from backend.core.storage_search import MATCH_MODE_SUBSTRING
from backend.runtime.authorization import (
    GRAPH_ACTION_MUTATE,
    GRAPH_ACTION_READ,
    GRAPH_OPERATION_DISCARD,
    GRAPH_OPERATION_MERGE,
    DefaultGraphAuthorizationHook,
    GraphAuthorizationHook,
)
from backend.federation import FederationManager
from backend.runtime import session_context
from backend.skills import lock as skill_lock
from backend.config import agent_modes

from . import access, attachments, content_warnings, queries, mutations, views
from . import import_service
from . import attachment_tools, staged_review, type_conventions
from .attachment_tools import AttachmentReadTools, ATTACHMENT_READ_DEFAULT_CHARS
from .attachments import AttachmentSettings
from .composed import annotate_staged_state
from .staging import SessionGate, StagedWrite, refusal_result

import logging

if TYPE_CHECKING:
    from backend.agents.execution import ExecutionStore
    from backend.core.session_manager import SessionManager

logger = logging.getLogger(__name__)

# A merge or discard named a direct session: it holds no staged changes.
SESSION_NOT_STAGED = "session_not_staged"
# A merge id already used by another session's merge (I9 holds per session).
MERGE_ID_TAKEN = "merge_id_taken"
# The origin of every graph event a session merge fires (§11.5).
MERGE_EVENT_ORIGIN = "session-merge"


def _session_write(method):
    """Route a graph write bound to a session (``session_context``) where the
    session runs: a call to the operation of the method's name, with every
    argument it was given, which re-binds the session where it executes."""
    signature = inspect.signature(method)

    @functools.wraps(method)
    def call(self, *args, **kwargs):
        session_id = session_context.current_session_id()
        inputs = call_arguments(signature, self, *args, **kwargs)
        manager = self._session_gate.session_manager
        if session_id is None or not _routes(manager):
            return method(self, **inputs)
        return manager.route(
            method.__name__, WRITE, session_id, {"session_id": session_id, **inputs}
        )

    call.session_write = method
    return call


def _routes(manager: Optional["SessionManager"]) -> bool:
    """Whether a session call goes through ``manager``'s router: only once a
    service has registered the operations it can run (``attach_sessions``)."""
    return manager is not None and manager.bound_service is not None


class GraphService:
    """
    Central service class for all graph operations.

    Wraps GraphStorage and provides a clean API for:
    - Searching and querying
    - CRUD operations
    - Similarity detection
    - Statistics
    - Saved views management

    This class does NOT make any LLM calls - it only handles
    requests from clients and LLMs through various protocols.
    """

    # How often a staged write is decided again when another op changed an
    # entry it read before it could land (``layer_store.LayerRaced``).
    STAGING_ATTEMPTS = 3

    def __init__(
        self,
        storage: GraphStorage,
        federation_manager: Optional[FederationManager] = None,
        authorization_hook: Optional[GraphAuthorizationHook] = None,
        attachment_settings: Optional[AttachmentSettings] = None,
        runtime_extensions=None,
        export_requires_admin: bool = False,
    ):
        self._storage = storage
        self.export_requires_admin = export_requires_admin
        if runtime_extensions is not None:
            storage.runtime_extensions = runtime_extensions
        self._federation_manager = federation_manager
        self._authorization_hook = authorization_hook or DefaultGraphAuthorizationHook()
        # None leaves the node attachment routes answering
        # ``attachments_unavailable``; see backend/api_host/attachments.py.
        self._attachment_settings = attachment_settings
        self._attachment_read_tools = AttachmentReadTools(self)
        # Which session a call acts in, and whether its writes stage
        # (docs/SESSION_OVERLAY_CONTRACT.md §9). Until sessions are attached,
        # a call naming a session is refused, never handled as a direct one.
        self._session_gate = SessionGate(storage)
        self._type_conventions_cache = type_conventions.TypeConventionsCache()
        if hasattr(storage, "add_system_listener"):
            storage.add_system_listener(self._type_conventions_cache.invalidate)
            storage.add_reload_listener(self._type_conventions_cache.invalidate)

    def attach_sessions(
        self,
        session_manager: "SessionManager",
        *,
        push_target_known: Optional[Callable[[str], bool]] = None,
    ) -> None:
        """Resolve the sessions requests name through ``session_manager``, and
        bind it to this service: its operations and access checks are
        registered here, once; a manager bound to another service refuses
        (``SessionServiceBound``).

        ``push_target_known`` says whether a session id has a live legacy push
        channel, which makes a session known without stored state.
        """
        session_manager.bind_service(
            self,
            self._session_operations(session_manager),
            access.RequestSessionAccess(self),
        )
        self._session_gate = SessionGate(
            self._storage, session_manager, push_target_known=push_target_known
        )

    def use_session_gate(self, session_manager: "SessionManager") -> None:
        """Resolve sessions through ``session_manager`` without binding it:
        for a copy of a service acting on a manager it was not attached to."""
        self._session_gate = SessionGate(self._storage, session_manager)

    @property
    def session_gate(self) -> SessionGate:
        return self._session_gate

    @contextmanager
    def reading_in(self, session_id: Optional[str]) -> Iterator[None]:
        """Resolve node ids for ``session_id``'s own canvas in its composed
        view, when it is a staged session (§8.2); otherwise as before. For the
        session tools and routes, which name their session rather than act in
        one; a request already acting in another session was refused before."""
        if (
            session_id
            and session_context.current_session_id() is None
            and self._session_gate.is_staged(session_id)
        ):
            with session_context.bind_session(session_id):
                yield
        else:
            yield

    def _session_operations(self, manager: "SessionManager") -> Dict[str, Any]:
        """This service's session-scoped operations by name, for ``manager``
        to run a call routed to it, locally or from another instance."""
        from . import session_capture, templates

        operations: Dict[str, Any] = {}
        for name, value in vars(type(self)).items():
            method = getattr(value, "session_write", None)
            if method is not None:
                operations[name] = partial(self._run_bound, method)
        operations.update(
            merge_staged_changes=self._merge_staged_changes,
            discard_staged_changes=self._discard_staged_changes,
            insert_template=partial(templates._insert_template, self, manager),
            save_session_view=partial(
                session_capture._save_session_view, self, manager
            ),
        )
        return operations

    def _run_bound(self, method, session_id: str, **inputs: Any) -> Dict[str, Any]:
        with session_context.bind_session(session_id):
            return method(self, **inputs)

    def _in_session(self, operation: str, local, **arguments: Any) -> Dict[str, Any]:
        """Run a write naming its session where that session runs
        (backend/core/session_routing.py); without sessions, here."""
        manager = self._session_gate.session_manager
        if arguments["session_id"] is None or not _routes(manager):
            return local(**arguments)
        return manager.route(operation, WRITE, arguments["session_id"], arguments)

    def _write(
        self,
        target: str,
        expected_session_seq: Optional[int],
        run: Callable[[Optional[StagedWrite]], Dict[str, Any]],
        **defaults: Any,
    ) -> Dict[str, Any]:
        """Run a write in the graph, or in the request's staged session.

        A refusal - the session does not resolve, the layer is full, another
        participant staged first - comes back as a result carrying
        ``defaults``, the keys the direct write's refusals carry.
        """
        try:
            staging = self._session_gate.for_write(target, expected_session_seq)
        except Exception as exc:
            refused = refusal_result(exc, **defaults)
            if refused is None:
                raise
            return refused
        if staging is None:
            session_id = session_context.current_session_id()
            if session_id is None:
                return run(None)
            # A deposed owner's direct write must not land in the graph after
            # a newer owner staged the session or moved its seq on: the fence
            # stays held until the write is done.
            store = self._session_gate.session_manager.store
            unit = (
                self._graph_unit
                if store.joins(self._storage.persistence_backend)
                else None
            )
            with store.fenced(session_id, unit):
                return run(None)
        for attempt in range(self.STAGING_ATTEMPTS):
            try:
                with (
                    self._session_gate.session_manager.store._lock,
                    self._session_gate.session_manager.store._backend.transaction(),
                    self._storage.write_lock,
                ):
                    return run(staging)
            except layer_store.LayerRaced:
                # Another op changed an entry this one read: decided again on
                # the layer as it is now, so neither change is lost. Nothing
                # was staged or fanned out by the refused attempt.
                if attempt + 1 == self.STAGING_ATTEMPTS:
                    return refusal_result(LayoutBusy(), **defaults)
            except Exception as exc:
                refused = refusal_result(exc, **defaults)
                if refused is None:
                    raise
                return refused
        raise AssertionError("unreachable")  # pragma: no cover

    @contextmanager
    def _graph_unit(self) -> Iterator[None]:
        """Graph locks, then a unit of work the graph write joins, taken as
        templates take them for a copy into a session."""
        with ExitStack() as held:
            held.enter_context(self._storage.node_lifecycle_lock)
            held.enter_context(self._storage.write_lock)
            held.enter_context(self._storage.unit_of_work())
            yield

    def _read(
        self,
        target: str,
        run: Callable[[Any], Dict[str, Any]],
        *,
        action: str = GRAPH_ACTION_READ,
        **defaults: Any,
    ) -> Dict[str, Any]:
        """Run a read against the graph, or, in a staged session, against the
        session's composed view (§8.2), with every entity it returns marked
        with its ``staged_state``.

        ``action`` and ``target`` are what the read asks the hook: the view
        leaves out every layer entry that narrowing does not wholly cover. The
        read still asks the hook itself, and is refused as it would be on the
        graph.
        """
        try:
            session_id = self._session_gate.read_session()
        except Exception as exc:
            refused = refusal_result(exc, **defaults)
            if refused is None:
                raise
            return refused
        if session_id is None:
            return run(self._storage)
        decision = access.evaluate_graph_access(
            self._authorization_hook, action=action, target=target
        )
        if not decision.allowed:
            # Refused by the read itself, which reads nothing first.
            return run(self._storage)
        try:
            composed = self._session_gate.compose(session_id, decision.graph_access)
        except Exception as exc:
            refused = refusal_result(exc, **defaults)
            if refused is None:
                raise
            return refused
        return annotate_staged_state(run(composed), composed)

    # ==================== Staged changes (§10-§12) ====================

    def _layer_session(
        self, session_id: str, *, action: str, target: str, operation: str = ""
    ):
        """Ask the hook, then resolve ``session_id``: returns the hook's
        decision and the session's write mode, or a refusal result. The hook
        comes first, so a refused caller learns nothing about the session."""
        decision = access.evaluate_graph_access(
            self._authorization_hook,
            action=action,
            target=target,
            graph_operation=operation,
            session_id=session_id,
        )
        if not decision.allowed:
            return None, access.build_access_denied_result(
                action=action, target=target, decision=decision
            )
        try:
            mode = self._session_gate.named_mode(session_id)
        except Exception as exc:
            refused = refusal_result(exc)
            if refused is None:
                raise
            return None, refused
        return decision, mode

    def _load_review(self, session_id: str, graph_access) -> staged_review.Review:
        manager = self._session_gate.session_manager
        entries = manager.write_modes.layer_store.load_layer(session_id)
        if manager.write_modes.staged_status(session_id) != layer_store.STATUS_ACTIVE:
            # Retired since it was resolved: refused, never read as empty.
            raise session_context.not_found(session_id)
        return staged_review.Review(self._storage, entries, graph_access)

    @staticmethod
    def _not_staged(session_id: str) -> Dict[str, Any]:
        return {
            "success": False,
            "error": SESSION_NOT_STAGED,
            "message": f"session {session_id!r} is direct; it holds no staged changes",
        }

    def get_staged_changes(self, session_id: str) -> Dict[str, Any]:
        """The diff of a staged session's layer (§10), one item per entry the
        caller's view wholly covers. A direct session has none."""
        decision, mode = self._layer_session(
            session_id, action=GRAPH_ACTION_READ, target="get_staged_changes"
        )
        if decision is None:
            return mode
        if mode != "staged":
            return {
                "success": True,
                "session_id": session_id,
                "write_mode": mode,
                "items": [],
                "count": 0,
            }
        try:
            review = self._load_review(session_id, decision.graph_access)
        except Exception as exc:
            refused = refusal_result(exc)
            if refused is None:
                raise
            return refused
        items = review.items()
        return {
            "success": True,
            "session_id": session_id,
            "write_mode": mode,
            "items": items,
            "count": len(items),
        }

    def staged_change_counts(self, session_ids: List[str]) -> Dict[str, int]:
        """How many staged changes wait in each session the caller names, for
        the sessions that hold any. Each is answered exactly as
        ``get_staged_changes`` answers it, so whatever the authorization hook
        decides there (its ``read`` on ``get_staged_changes`` with the
        ``session_id``) decides the count too. Direct, unknown, refused and
        empty sessions are left out; a session the caller did not name never
        is in the answer (§10.1)."""
        counts: Dict[str, int] = {}
        for session_id in dict.fromkeys(session_ids):
            result = self.get_staged_changes(session_id)
            if result.get("success") and result.get("count"):
                counts[session_id] = result["count"]
        return counts

    def merge_staged_changes(
        self,
        session_id: str,
        merge_id: Any,
        entries: Any = "all",
        resolutions: Any = None,
    ) -> Dict[str, Any]:
        return self._in_session(
            "merge_staged_changes",
            self._merge_staged_changes,
            session_id=session_id,
            merge_id=merge_id,
            entries=entries,
            resolutions=resolutions,
        )

    def _merge_staged_changes(
        self,
        session_id: str,
        merge_id: Any,
        entries: Any = "all",
        resolutions: Any = None,
    ) -> Dict[str, Any]:
        """Merge staged entries into the graph as one unit (§11).

        ``entries`` is ``all`` or a list of ``{kind, entity_id}``;
        ``resolutions`` a list of ``{kind, entity_id, choice, values?}``;
        ``merge_id`` the caller's id for the merge, which makes a repeat
        return the first result (I9). Graph events fire as for direct
        writes, with ``event_origin`` ``session-merge`` and the merge id as
        correlation id."""
        decision, mode = self._layer_session(
            session_id,
            action=GRAPH_ACTION_MUTATE,
            target="merge_staged_changes",
            operation=GRAPH_OPERATION_MERGE,
        )
        if decision is None:
            return mode
        try:
            layer_store.check_merge_id(merge_id)
        except layer_store.InvalidLayerRequest as exc:
            return {
                "success": False,
                "error": staged_review.INVALID_MERGE_REQUEST,
                "message": f"merge_id: {exc}",
            }
        if mode != "staged":
            return self._not_staged(session_id)
        manager = self._session_gate.session_manager
        graph_access = decision.graph_access
        planned: Dict[str, Any] = {}

        def prepare():
            review = self._load_review(session_id, graph_access)
            selected = staged_review.normalise_selection(review, entries)
            chosen = staged_review.normalise_resolutions(resolutions, selected)
            plan, results = staged_review.plan_merge(
                review,
                selected,
                chosen,
                actor=access.build_mutation_actor_id(target="merge_staged_changes"),
                merge_id=merge_id,
                expected=staged_review.expected_versions(entries),
            )
            # A collection's short_name must be unique in the graph the merge
            # leaves; the stage judged it against an earlier main.
            merged = {node.id: node for node in self._storage.nodes.values()}
            for write in plan.writes:
                if write.kind == "node":
                    if write.payload is None:
                        merged.pop(write.entity_id, None)
                    else:
                        merged[write.entity_id] = write.payload
            # A staged response was server-written when staged; a manual
            # metadata value is the caller's own and judged as a direct write.
            manual_metadata = {
                entity_id
                for (kind, entity_id), resolution in chosen.items()
                if kind == "node"
                and resolution.get("choice") == staged_review.MANUAL
                and any(
                    field.startswith("metadata.")
                    for field in resolution.get("values") or {}
                )
            }
            for write in plan.writes:
                if write.kind == "node":
                    before = self._storage.get_node(write.entity_id)
                    skill_lock.check(before, write.payload)
                    agent_modes.check_write(before, write.payload)
                    with ExitStack() as rules:
                        if write.entity_id not in manual_metadata:
                            rules.enter_context(system_node_rules.server_written())
                        system_node_rules.check_write(
                            before, write.payload, merged.values()
                        )
            planned["results"] = results
            planned["plan"] = plan
            planned["leftovers"] = attachments.leftover_attachments_of_absent_nodes(
                self._storage,
                self._attachment_settings,
                [
                    w.entity_id
                    for w in plan.writes
                    if w.kind == "node" and w.expect_absent
                ],
            )
            return plan

        event_context = access.build_event_context(
            target="merge_staged_changes",
            event_origin=MERGE_EVENT_ORIGIN,
            event_correlation_id=merge_id,
        )
        try:
            manager.check_layer_op(session_id)
            # Checked again inside the merge's own unit, which holds the fence
            # until the graph and layer changes commit.
            with (
                system_node_rules.webhooks_resolved(
                    resolutions, manager.write_modes.layer_store.load_layer(session_id)
                ),
                manager.store.merge_fence(session_id) as fence,
            ):
                landed = self._storage.apply_session_merge(
                    session_id, merge_id, prepare, event_context, fence=fence
                )
        except staged_review.ReviewRefused as exc:
            return exc.to_result()
        except layer_store.MergeRaced as exc:
            return {
                "success": False,
                "error": exc.code,
                "message": "the graph or the layer changed since the merge was "
                "decided; read the diff again",
            }
        except layer_store.MergeIdTaken:
            return {
                "success": False,
                "error": MERGE_ID_TAKEN,
                "message": "this merge id is already used; choose another",
            }
        except mutations._WRITE_ERRORS as exc:
            return mutations.write_error_result(exc)
        except ValueError as exc:
            if isinstance(exc, layer_store.InvalidLayerRequest):
                refused = refusal_result(exc)
                if refused is not None:
                    return refused
            return {
                "success": False,
                "error": "validation_error",
                "message": f"Error validating input: {exc}",
            }
        except Exception as exc:
            refused = refusal_result(exc)
            if refused is None:
                raise
            return refused

        if landed.replayed:
            return {
                "success": True,
                "session_id": session_id,
                "merge_id": merge_id,
                "replayed": True,
                "merged": self._replayed_items(landed.record, graph_access),
            }
        plan = planned["plan"]
        results = planned["results"]
        for item in results:
            target = item.get("new_entity_id") or item["entity_id"]
            item["revision"] = landed.revisions.get((item["kind"], target))
        deleted_nodes = [
            w.entity_id
            for w in plan.writes
            if w.kind == "node" and w.action == "delete"
        ]
        created_nodes = [
            w.entity_id for w in plan.writes if w.kind == "node" and w.expect_absent
        ]
        attachments.quarantine_leftover_attachments(
            self._attachment_settings, planned["leftovers"], created_nodes
        )
        attachments.delete_attachments_of_nodes(
            self._attachment_settings, deleted_nodes
        )
        applied = None
        if plan.removals:
            applied = manager.announce_layer_change(
                session_id,
                {
                    "op": "graph_changes_merged",
                    "merge_id": merge_id,
                    "removals": [list(key) for key in plan.removals],
                    "dropped_node_ids": self._nodes_gone_from_graph(plan.removals),
                },
            )
        return access.attach_mutation_attribution(
            {
                "success": True,
                "session_id": session_id,
                "merge_id": merge_id,
                "replayed": False,
                "merged": results,
                "removed_entries": [list(key) for key in plan.removals],
                "session_seq": None if applied is None else applied["seq"],
            },
            event_context,
        )

    def _nodes_gone_from_graph(self, removals) -> List[str]:
        """The node keys among *removals* the graph does not hold: a discarded
        create, a merged delete, a create merged under a new id."""
        return [
            entity_id
            for kind, entity_id in removals
            if kind == "node" and self._storage.get_node(entity_id) is None
        ]

    def _replayed_items(self, record: Dict[str, Any], graph_access) -> List[Dict]:
        """A replayed merge's items, as far as the caller's view covers them
        now: an entity it cannot see, or one that no longer exists, is left
        out rather than named."""
        revisions = {
            (a.get("kind"), a.get("entity_id")): a.get("revision")
            for a in record.get("applied") or []
        }
        items = []
        for item in record.get("entries") or []:
            item = dict(item)
            target = item.get("new_entity_id") or item.get("entity_id")
            item["revision"] = revisions.get((item.get("kind"), target))
            if graph_access.enabled:
                ids = [target] if item.get("kind") == "node" else []
                if item.get("kind") == "edge":
                    edge = self._storage.edges.get(target)
                    ids = [] if edge is None else [edge.source, edge.target]
                if not ids or not all(
                    access.is_node_visible(self._storage.get_node(nid), graph_access)
                    for nid in ids
                ):
                    continue
            items.append(item)
        return items

    def discard_staged_changes(
        self, session_id: str, entries: Any = "all"
    ) -> Dict[str, Any]:
        return self._in_session(
            "discard_staged_changes",
            self._discard_staged_changes,
            session_id=session_id,
            entries=entries,
        )

    def _discard_staged_changes(
        self, session_id: str, entries: Any = "all"
    ) -> Dict[str, Any]:
        """Remove staged entries from the layer (§12): ``all`` - every entry
        the caller's view covers - or a list of ``{kind, entity_id}``. The
        graph does not change and no graph event fires (I10)."""
        decision, mode = self._layer_session(
            session_id,
            action=GRAPH_ACTION_MUTATE,
            target="discard_staged_changes",
            operation=GRAPH_OPERATION_DISCARD,
        )
        if decision is None:
            return mode
        if mode != "staged":
            return self._not_staged(session_id)
        manager = self._session_gate.session_manager
        # The discard and the op that sequences it under one fence: a newer
        # owner's epoch refuses both, or neither.
        with manager.store.fenced(session_id):
            try:
                manager.check_layer_op(session_id)
                removed = self._discard_in_view(
                    session_id, entries, decision.graph_access
                )
            except staged_review.ReviewRefused as exc:
                return exc.to_result()
            except Exception as exc:
                refused = refusal_result(exc)
                if refused is None:
                    raise
                return refused
            applied = None
            if removed:
                applied = manager.announce_layer_change(
                    session_id,
                    {
                        "op": "graph_changes_discarded",
                        "removals": [list(key) for key in removed],
                        "dropped_node_ids": self._nodes_gone_from_graph(removed),
                    },
                )
        return {
            "success": True,
            "session_id": session_id,
            "removed_entries": [list(key) for key in removed],
            "session_seq": None if applied is None else applied["seq"],
        }

    def _discard_in_view(self, session_id: str, entries: Any, graph_access):
        """Remove the selected entries the caller's view covers, each only
        while it is still the entry the caller's review read: one restaged
        since - possibly out of that view - refuses the discard in the store,
        and it is decided again on the layer as it is then."""
        store = self._session_gate.session_manager.write_modes.layer_store
        for attempt in range(self.STAGING_ATTEMPTS):
            review = self._load_review(session_id, graph_access)
            if entries == "all":
                keys = sorted(review.in_view)
            else:
                try:
                    keys = staged_review.normalise_selection(review, entries)
                except staged_review.ReviewRefused as exc:
                    if exc.code != staged_review.MERGE_RACED:
                        raise
                    # Gone already, or never the caller's to see: either way
                    # there is nothing of it to discard.
                    keys = [
                        key
                        for key in staged_review.requested_keys(entries)
                        if key in review.in_view
                    ]
            if not keys:
                return []
            # The versions the caller reviewed (§12): an entry restaged since
            # is not discarded unseen. Read only for the entries in view, as a
            # merge does, so an entry outside it answers the same whatever
            # version it is named with.
            selected = set(keys)
            pinned = staged_review.expected_versions(
                [
                    item
                    for item in entries
                    if (item.get("kind"), item.get("entity_id")) in selected
                ]
                if isinstance(entries, list)
                else entries
            )
            expected = {
                key: layer_store.entry_version(review.entries[key]) for key in keys
            }
            changed = [
                key for key in keys if pinned.get(key, expected[key]) != expected[key]
            ]
            if changed:
                raise staged_review.ReviewRefused(
                    staged_review.MERGE_RACED,
                    "some selected entries changed since they were read; read "
                    "the diff again",
                    409,
                    entries=[{"kind": k, "entity_id": i} for k, i in changed],
                )
            try:
                return store.discard(session_id, keys, expected=expected)
            except layer_store.LayerRaced:
                if attempt + 1 == self.STAGING_ATTEMPTS:
                    raise LayoutBusy()
        raise AssertionError("unreachable")  # pragma: no cover

    @property
    def storage(self) -> GraphStorage:
        """Access the underlying storage (for advanced use cases)."""
        return self._storage

    @property
    def authorization_hook(self) -> GraphAuthorizationHook:
        """The active authorization hook.

        Exposed so surfaces that authorize outside the node/edge CRUD path
        (e.g. the MCP visualization-session tools) evaluate against the *same*
        hook instance the hosted layer swaps in, rather than a fresh default.
        """
        return self._authorization_hook

    @property
    def attachment_settings(self) -> Optional[AttachmentSettings]:
        return self._attachment_settings

    # ==================== Node Attachments ====================
    # See backend/service/attachments.py and ADR 0008.

    def attachment_tool_list(self, node_id: str):
        return self._attachment_read_tools.list(node_id=node_id)

    def attachment_tool_read(
        self,
        node_id: str,
        attachment_id: str,
        offset=0,
        max_chars=ATTACHMENT_READ_DEFAULT_CHARS,
    ):
        return self._attachment_read_tools.read(
            node_id=node_id,
            attachment_id=attachment_id,
            offset=offset,
            max_chars=max_chars,
        )

    def attachment_tool_search(self, query: str, node_ids: list[str], top_k=8):
        return self._attachment_read_tools.search(
            query=query, node_ids=node_ids, top_k=top_k
        )

    def attachment_tool_add(
        self,
        node_id: str,
        filename: str,
        content_text: Optional[str] = None,
        content_base64: Optional[str] = None,
        content_type: Optional[str] = None,
    ):
        return attachment_tools.add_attachment(
            self, node_id, filename, content_text, content_base64, content_type
        )

    def attachment_tool_delete(self, node_id: str, attachment_id: str):
        return attachment_tools.delete_attachment(self, node_id, attachment_id)

    def list_node_attachments(self, node_id: str) -> Dict[str, Any]:
        return attachments.list_node_attachments(
            self._storage, self._authorization_hook, self._attachment_settings, node_id
        )

    def get_node_attachment_record(
        self, node_id: str, attachment_id: str
    ) -> Dict[str, Any]:
        return attachments.get_node_attachment_record(
            self._storage,
            self._authorization_hook,
            self._attachment_settings,
            node_id,
            attachment_id,
        )

    def open_node_attachment(self, node_id: str, attachment_id: str) -> Dict[str, Any]:
        return attachments.open_node_attachment(
            self._storage,
            self._authorization_hook,
            self._attachment_settings,
            node_id,
            attachment_id,
        )

    async def add_node_attachment(
        self,
        node_id: str,
        *,
        filename: Optional[str],
        declared_content_type: Optional[str],
        content: Union[bytes, AsyncIterator[bytes]],
        content_length: Optional[int] = None,
    ) -> Dict[str, Any]:
        return await attachments.add_node_attachment(
            self._storage,
            self._authorization_hook,
            self._attachment_settings,
            node_id,
            filename=filename,
            declared_content_type=declared_content_type,
            content=content,
            content_length=content_length,
        )

    def attachment_upload_refusal(
        self, node_id: str, content_length: int
    ) -> Optional[Dict[str, Any]]:
        return attachments.upload_refusal(
            self._storage,
            self._authorization_hook,
            self._attachment_settings,
            node_id,
            content_length,
        )

    def delete_node_attachment(
        self, node_id: str, attachment_id: str
    ) -> Dict[str, Any]:
        return attachments.delete_node_attachment(
            self._storage,
            self._authorization_hook,
            self._attachment_settings,
            node_id,
            attachment_id,
        )

    # ==================== Search Operations ====================

    def search_graph(
        self,
        query: str,
        node_types: Optional[List[str]] = None,
        limit: int = 50,
        action: Optional[str] = None,
        federation_depth: Optional[int] = None,
        tags_any: Optional[List[str]] = None,
        tags_all: Optional[List[str]] = None,
        tags_none: Optional[List[str]] = None,
        metadata_filters: Optional[List[Dict[str, Any]]] = None,
        include_archived: bool = False,
        semantic: bool = False,
        match_mode: str = MATCH_MODE_SUBSTRING,
    ) -> Dict[str, Any]:
        return self._read(
            "search_graph",
            lambda storage: queries.search_graph(
                storage,
                self._federation_manager,
                self._authorization_hook,
                query,
                node_types=node_types,
                limit=limit,
                action=action,
                federation_depth=federation_depth,
                tags_any=tags_any,
                tags_all=tags_all,
                tags_none=tags_none,
                metadata_filters=metadata_filters,
                include_archived=include_archived,
                semantic=semantic,
                match_mode=match_mode,
            ),
            nodes=[],
            edges=[],
        )

    def get_node_details(self, node_id: str) -> Dict[str, Any]:
        return self._read(
            "get_node_details",
            lambda storage: queries.get_node_details(
                storage, self._authorization_hook, node_id
            ),
        )

    def get_agent_modes(self, agent_id: Optional[str] = None) -> Dict[str, Any]:
        """The configured agent mode choices and, with ``agent_id``, that
        Agent's availability, read as get_node_details reads the node."""
        result = {"success": True, **agent_modes.current_config().public()}
        if agent_id is None:
            return result
        details = self.get_node_details(agent_id)
        if not details.get("success"):
            return details
        if details["node"].get("type") != agent_modes.AGENT_NODE_TYPE:
            return {"success": False, "error": f"Node with ID {agent_id} not found"}
        result["agent"] = agent_modes.availability(details["node"])
        return result

    def get_related_nodes(
        self,
        node_id: str,
        relationship_types: Optional[List[str]] = None,
        depth: int = 1,
        include_archived: bool = False,
    ) -> Dict[str, Any]:
        return self._read(
            "get_related_nodes",
            lambda storage: queries.get_related_nodes(
                storage,
                self._authorization_hook,
                node_id,
                relationship_types=relationship_types,
                depth=depth,
                include_archived=include_archived,
            ),
            nodes=[],
            edges=[],
        )

    def list_typed_nodes(
        self,
        node_type: str,
        tags_all: Optional[List[str]] = None,
        tags_any: Optional[List[str]] = None,
        subtypes_any: Optional[List[str]] = None,
        limit: int = 500,
        include_archived: bool = False,
    ) -> Dict[str, Any]:
        return self._read(
            f"list_typed_nodes:{node_type}",
            lambda storage: queries.list_typed_nodes(
                storage,
                self._authorization_hook,
                node_type=node_type,
                tags_all=tags_all,
                tags_any=tags_any,
                subtypes_any=subtypes_any,
                limit=limit,
                include_archived=include_archived,
            ),
            nodes=[],
        )

    def list_typed_edges(
        self,
        edge_type: str,
        tags_all: Optional[List[str]] = None,
        tags_any: Optional[List[str]] = None,
        limit: int = 500,
        include_archived: bool = False,
    ) -> Dict[str, Any]:
        return self._read(
            f"list_typed_edges:{edge_type}",
            lambda storage: queries.list_typed_edges(
                storage,
                self._authorization_hook,
                edge_type=edge_type,
                tags_all=tags_all,
                tags_any=tags_any,
                limit=limit,
                include_archived=include_archived,
            ),
            edges=[],
        )

    # ==================== Similarity Operations ====================

    def find_similar_nodes(
        self,
        name: str,
        node_type: Optional[str] = None,
        threshold: float = 0.7,
        limit: int = 5,
    ) -> Dict[str, Any]:
        return self._read(
            "find_similar_nodes",
            lambda storage: queries.find_similar_nodes(
                storage,
                self._authorization_hook,
                name,
                node_type=node_type,
                threshold=threshold,
                limit=limit,
            ),
        )

    def find_similar_nodes_batch(
        self,
        names: List[str],
        node_type: Optional[str] = None,
        threshold: float = 0.7,
        limit: int = 5,
    ) -> Dict[str, Any]:
        return self._read(
            "find_similar_nodes_batch",
            lambda storage: queries.find_similar_nodes_batch(
                storage,
                self._authorization_hook,
                names,
                node_type=node_type,
                threshold=threshold,
                limit=limit,
            ),
        )

    # ==================== CRUD Operations ====================

    @_session_write
    def add_nodes(
        self,
        nodes: List[Dict[str, Any]],
        edges: List[Dict[str, Any]],
        event_origin: Optional[str] = None,
        event_session_id: Optional[str] = None,
        event_correlation_id: Optional[str] = None,
        expect_absent: bool = False,
        expected_session_seq: Optional[int] = None,
        allow_federated_endpoints: bool = True,
        assign_ids: bool = False,
    ) -> Dict[str, Any]:
        """``assign_ids``: the MCP tool and the in-app assistant may
        name a new node with a placeholder id; it gets a server id and the
        result's ``id_mapping`` maps placeholder to real id."""
        with system_node_rules.webhooks_resolved(nodes):
            return self._write(
                "add_nodes",
                expected_session_seq,
                partial(
                    self._add_nodes_resolved,
                    nodes=nodes,
                    edges=edges,
                    event_origin=event_origin,
                    event_session_id=event_session_id,
                    event_correlation_id=event_correlation_id,
                    expect_absent=expect_absent,
                    allow_federated_endpoints=allow_federated_endpoints,
                    assign_ids=assign_ids,
                ),
                added_node_ids=[],
                added_edge_ids=[],
            )

    def _add_nodes_resolved(
        self,
        staging: Optional[StagedWrite],
        *,
        nodes: List[Dict[str, Any]],
        edges: List[Dict[str, Any]],
        event_origin: Optional[str] = None,
        event_session_id: Optional[str] = None,
        event_correlation_id: Optional[str] = None,
        expect_absent: bool = False,
        allow_federated_endpoints: bool = True,
        assign_ids: bool = False,
    ) -> Dict[str, Any]:
        """``add_nodes`` with the session's write mode already resolved by the
        caller, so a caller holding the graph write lock never asks the
        session store again."""
        id_mapping: Dict[str, str] = {}
        if assign_ids:
            # A node only the session layer holds is not a placeholder either.
            nodes, edges, id_mapping = mutations.assign_node_ids(
                nodes,
                edges,
                staging.knows_node()
                if staging is not None
                else lambda node_id: node_id in self._storage.nodes,
            )
        result = self._add_nodes_with_ids(
            staging,
            nodes=nodes,
            edges=edges,
            event_origin=event_origin,
            event_session_id=event_session_id,
            event_correlation_id=event_correlation_id,
            expect_absent=expect_absent,
            allow_federated_endpoints=allow_federated_endpoints,
        )
        if id_mapping and isinstance(result, dict):
            result["id_mapping"] = id_mapping
        return result

    def _add_nodes_with_ids(
        self,
        staging: Optional[StagedWrite],
        *,
        nodes: List[Dict[str, Any]],
        edges: List[Dict[str, Any]],
        event_origin: Optional[str] = None,
        event_session_id: Optional[str] = None,
        event_correlation_id: Optional[str] = None,
        expect_absent: bool = False,
        allow_federated_endpoints: bool = True,
    ) -> Dict[str, Any]:
        if staging is not None:
            # Nothing lands in the graph, so no attachment changes hands.
            return mutations.add_nodes(
                self._storage,
                self._authorization_hook,
                nodes,
                edges,
                event_origin=event_origin,
                event_session_id=event_session_id,
                event_correlation_id=event_correlation_id,
                expect_absent=expect_absent,
                staging=staging,
                allow_federated_endpoints=allow_federated_endpoints,
            )
        with self._storage.node_lifecycle_lock:
            # Keep competing service creates/deletes out without holding the
            # graph write lock during attachment file I/O.
            # Files left under an id whose node was deleted must not become the
            # new node's (ADR 0008 sec 8): note them now, quarantine them once
            # the node is in the graph.
            leftovers = attachments.leftover_attachments_of_absent_nodes(
                self._storage,
                self._attachment_settings,
                [
                    n["id"]
                    for n in nodes
                    if isinstance(n, dict) and isinstance(n.get("id"), str)
                ],
            )
            return mutations.add_nodes(
                self._storage,
                self._authorization_hook,
                nodes,
                edges,
                event_origin=event_origin,
                event_session_id=event_session_id,
                event_correlation_id=event_correlation_id,
                expect_absent=expect_absent,
                allow_federated_endpoints=allow_federated_endpoints,
                on_nodes_landed=lambda landed: (
                    attachments.quarantine_leftover_attachments(
                        self._attachment_settings, leftovers, landed
                    )
                ),
            )

    def resolve_teleport(
        self,
        node_id: str,
        session_id: str = "",
        search_query: str = "",
        local_gui_url: str = "",
    ) -> Dict[str, Any]:
        return queries.resolve_teleport(
            self._storage,
            self._authorization_hook,
            self._federation_manager,
            node_id,
            session_id=session_id,
            search_query=search_query,
            local_gui_url=local_gui_url,
        )

    @_session_write
    def adopt_federated_node(
        self,
        federated_node_id: str,
        local_name: Optional[str] = None,
        relationship_type: str = "ADOPTED_FROM",
        create_new_copy: bool = False,
        event_origin: Optional[str] = None,
        event_session_id: Optional[str] = None,
        event_correlation_id: Optional[str] = None,
        expected_session_seq: Optional[int] = None,
    ) -> Dict[str, Any]:
        def adopt(staging):
            if staging is not None:
                return run(staging)
            with self._storage.node_lifecycle_lock:
                return run(None)

        leftovers = {}

        def snapshot(node_ids):
            leftovers.update(
                attachments.leftover_attachments_of_absent_nodes(
                    self._storage, self._attachment_settings, node_ids
                )
            )

        def run(staging):
            return mutations.adopt_federated_node(
                self._storage,
                self._federation_manager,
                self._authorization_hook,
                federated_node_id,
                local_name=local_name,
                relationship_type=relationship_type,
                create_new_copy=create_new_copy,
                event_origin=event_origin,
                event_session_id=event_session_id,
                event_correlation_id=event_correlation_id,
                staging=staging,
                before_nodes_added=snapshot,
                on_nodes_landed=lambda landed: (
                    attachments.quarantine_leftover_attachments(
                        self._attachment_settings, leftovers, landed
                    )
                ),
            )

        source = (
            self._federation_manager.get_cached_node(federated_node_id)
            if self._federation_manager and self._federation_manager.enabled
            else None
        )
        with system_node_rules.webhooks_resolved(getattr(source, "metadata", None)):
            return self._write(
                "adopt_federated_node",
                expected_session_seq,
                adopt,
                added_node_ids=[],
                added_edge_ids=[],
            )

    @_session_write
    def update_node(
        self,
        node_id: str,
        updates: Dict[str, Any],
        event_origin: Optional[str] = None,
        event_session_id: Optional[str] = None,
        event_correlation_id: Optional[str] = None,
        metadata_merge: bool = False,
        expected_updated_at: Optional[str] = None,
        expected_revision: Optional[int] = None,
        expected_session_seq: Optional[int] = None,
    ) -> Dict[str, Any]:
        with system_node_rules.webhooks_resolved(updates):
            return self._write(
                "update_node",
                expected_session_seq,
                lambda staging: mutations.update_node(
                    self._storage,
                    self._authorization_hook,
                    node_id,
                    updates,
                    event_origin=event_origin,
                    event_session_id=event_session_id,
                    event_correlation_id=event_correlation_id,
                    metadata_merge=metadata_merge,
                    expected_updated_at=expected_updated_at,
                    expected_revision=expected_revision,
                    staging=staging,
                ),
            )

    @_session_write
    def batch_update_nodes(
        self,
        updates: List[Dict[str, Any]],
        event_origin: Optional[str] = None,
        event_session_id: Optional[str] = None,
        event_correlation_id: Optional[str] = None,
        expected_session_seq: Optional[int] = None,
    ) -> Dict[str, Any]:
        with system_node_rules.webhooks_resolved(updates):
            return self._write(
                "batch_update_nodes",
                expected_session_seq,
                lambda staging: mutations.batch_update_nodes(
                    self._storage,
                    self._authorization_hook,
                    updates,
                    event_origin=event_origin,
                    event_session_id=event_session_id,
                    event_correlation_id=event_correlation_id,
                    staging=staging,
                ),
                results=[],
                counts={},
            )

    @_session_write
    def delete_nodes(
        self,
        node_ids: List[str],
        confirmed: bool = False,
        event_origin: Optional[str] = None,
        event_session_id: Optional[str] = None,
        event_correlation_id: Optional[str] = None,
        expected_revisions: Optional[Dict[str, int]] = None,
        expected_session_seq: Optional[int] = None,
    ) -> Dict[str, Any]:
        def delete(staging: Optional[StagedWrite]) -> Dict[str, Any]:
            result = mutations.delete_nodes(
                self._storage,
                self._authorization_hook,
                node_ids,
                confirmed=confirmed,
                event_origin=event_origin,
                event_session_id=event_session_id,
                event_correlation_id=event_correlation_id,
                expected_revisions=expected_revisions,
                staging=staging,
            )
            if staging is None:
                # After the graph delete, never before: a crash in between
                # leaves an orphan attachment directory, not a live node
                # without its files. A staged delete removes nothing (I1).
                attachments.delete_attachments_of_nodes(
                    self._attachment_settings, result.get("deleted_node_ids") or []
                )
            return result

        def run(staging: Optional[StagedWrite]) -> Dict[str, Any]:
            if staging is not None:
                return delete(staging)
            with self._storage.node_lifecycle_lock:
                return delete(staging)

        return self._write(
            "delete_nodes",
            expected_session_seq,
            run,
            deleted_node_ids=[],
            affected_edge_ids=[],
        )

    @_session_write
    def archive_nodes(
        self,
        node_ids: List[str],
        event_origin: Optional[str] = None,
        event_session_id: Optional[str] = None,
        event_correlation_id: Optional[str] = None,
        expected_session_seq: Optional[int] = None,
    ) -> Dict[str, Any]:
        return self._write(
            "archive_nodes",
            expected_session_seq,
            lambda staging: mutations.set_nodes_archived(
                self._storage,
                self._authorization_hook,
                node_ids,
                True,
                event_origin=event_origin,
                event_session_id=event_session_id,
                event_correlation_id=event_correlation_id,
                staging=staging,
            ),
            node_ids=[],
        )

    @_session_write
    def unarchive_nodes(
        self,
        node_ids: List[str],
        event_origin: Optional[str] = None,
        event_session_id: Optional[str] = None,
        event_correlation_id: Optional[str] = None,
        expected_session_seq: Optional[int] = None,
    ) -> Dict[str, Any]:
        return self._write(
            "archive_nodes",
            expected_session_seq,
            lambda staging: mutations.set_nodes_archived(
                self._storage,
                self._authorization_hook,
                node_ids,
                False,
                event_origin=event_origin,
                event_session_id=event_session_id,
                event_correlation_id=event_correlation_id,
                staging=staging,
            ),
            node_ids=[],
        )

    # ==================== Edge CRUD Operations ====================

    @_session_write
    def add_edge(
        self,
        source: str,
        target: str,
        type: Optional[str] = None,
        label: Optional[str] = None,
        event_origin: Optional[str] = None,
        event_session_id: Optional[str] = None,
        event_correlation_id: Optional[str] = None,
        expected_session_seq: Optional[int] = None,
    ) -> Dict[str, Any]:
        return self._write(
            "add_edge",
            expected_session_seq,
            lambda staging: mutations.add_edge(
                self._storage,
                self._authorization_hook,
                source,
                target,
                type=type,
                label=label,
                event_origin=event_origin,
                event_session_id=event_session_id,
                event_correlation_id=event_correlation_id,
                staging=staging,
            ),
        )

    @_session_write
    def update_edge(
        self,
        edge_id: str,
        updates: Dict[str, Any],
        event_origin: Optional[str] = None,
        event_session_id: Optional[str] = None,
        event_correlation_id: Optional[str] = None,
        expected_revision: Optional[int] = None,
        expected_session_seq: Optional[int] = None,
    ) -> Dict[str, Any]:
        return self._write(
            "update_edge",
            expected_session_seq,
            lambda staging: mutations.update_edge(
                self._storage,
                self._authorization_hook,
                edge_id,
                updates,
                event_origin=event_origin,
                event_session_id=event_session_id,
                event_correlation_id=event_correlation_id,
                expected_revision=expected_revision,
                staging=staging,
            ),
        )

    @_session_write
    def delete_edge(
        self,
        edge_id: str,
        event_origin: Optional[str] = None,
        event_session_id: Optional[str] = None,
        event_correlation_id: Optional[str] = None,
        expected_revision: Optional[int] = None,
        expected_session_seq: Optional[int] = None,
    ) -> Dict[str, Any]:
        return self._write(
            "delete_edge",
            expected_session_seq,
            lambda staging: mutations.delete_edge(
                self._storage,
                self._authorization_hook,
                edge_id,
                event_origin=event_origin,
                event_session_id=event_session_id,
                event_correlation_id=event_correlation_id,
                expected_revision=expected_revision,
                staging=staging,
            ),
        )

    @_session_write
    def delete_edges(
        self,
        edge_ids: List[str],
        confirmed: bool = False,
        event_origin: Optional[str] = None,
        event_session_id: Optional[str] = None,
        event_correlation_id: Optional[str] = None,
        expected_session_seq: Optional[int] = None,
    ) -> Dict[str, Any]:
        return self._write(
            "delete_edges",
            expected_session_seq,
            lambda staging: mutations.delete_edges(
                self._storage,
                self._authorization_hook,
                edge_ids,
                confirmed=confirmed,
                event_origin=event_origin,
                event_session_id=event_session_id,
                event_correlation_id=event_correlation_id,
                staging=staging,
            ),
            deleted_edge_ids=[],
        )

    @_session_write
    def archive_edges(
        self,
        edge_ids: List[str],
        event_origin: Optional[str] = None,
        event_session_id: Optional[str] = None,
        event_correlation_id: Optional[str] = None,
        expected_session_seq: Optional[int] = None,
    ) -> Dict[str, Any]:
        return self._write(
            "archive_edges",
            expected_session_seq,
            lambda staging: mutations.set_edges_archived(
                self._storage,
                self._authorization_hook,
                edge_ids,
                True,
                event_origin=event_origin,
                event_session_id=event_session_id,
                event_correlation_id=event_correlation_id,
                staging=staging,
            ),
            edge_ids=[],
        )

    @_session_write
    def unarchive_edges(
        self,
        edge_ids: List[str],
        event_origin: Optional[str] = None,
        event_session_id: Optional[str] = None,
        event_correlation_id: Optional[str] = None,
        expected_session_seq: Optional[int] = None,
    ) -> Dict[str, Any]:
        return self._write(
            "archive_edges",
            expected_session_seq,
            lambda staging: mutations.set_edges_archived(
                self._storage,
                self._authorization_hook,
                edge_ids,
                False,
                event_origin=event_origin,
                event_session_id=event_session_id,
                event_correlation_id=event_correlation_id,
                staging=staging,
            ),
            edge_ids=[],
        )

    # ==================== Statistics & Metadata ====================

    def get_graph_stats(self) -> Dict[str, Any]:
        return self._read(
            "get_graph_stats",
            lambda storage: queries.get_graph_stats(
                storage, self._federation_manager, self._authorization_hook
            ),
        )

    # ==================== History Operations ====================

    def get_graph_history(self, limit: int = 50, offset: int = 0) -> Dict[str, Any]:
        return queries.get_graph_history(
            self._storage, self._authorization_hook, limit=limit, offset=offset
        )

    def get_node_history(
        self, node_id: str, limit: int = 50, offset: int = 0
    ) -> Dict[str, Any]:
        return queries.get_node_history(
            self._storage, self._authorization_hook, node_id, limit=limit, offset=offset
        )

    def get_edge_history(
        self, edge_id: str, limit: int = 50, offset: int = 0
    ) -> Dict[str, Any]:
        return queries.get_edge_history(
            self._storage, self._authorization_hook, edge_id, limit=limit, offset=offset
        )

    def list_node_types(self) -> Dict[str, Any]:
        return queries.list_node_types()

    def get_subtypes(self, node_type: str = None) -> Dict[str, Any]:
        return self._read(
            "get_subtypes",
            lambda storage: queries.get_subtypes(
                storage, self._authorization_hook, node_type=node_type
            ),
        )

    def get_type_conventions(self, node_type: Optional[str] = None) -> Dict[str, Any]:
        from backend.config import config_loader

        schema = config_loader.get_schema()
        return self._read(
            type_conventions.TARGET,
            lambda storage: type_conventions.get_type_conventions(
                storage,
                self._authorization_hook,
                schema,
                node_type=node_type,
                cache=(
                    self._type_conventions_cache if storage is self._storage else None
                ),
            ),
        )

    def list_relationship_types(self) -> Dict[str, Any]:
        return queries.list_relationship_types()

    def audit_relationship_applicability(self) -> Dict[str, Any]:
        return self._read(
            "audit_relationship_applicability",
            lambda storage: queries.audit_relationship_applicability(
                storage, self._authorization_hook
            ),
        )

    def list_content_warnings(
        self, limit: int = content_warnings.DEFAULT_LIMIT
    ) -> Dict[str, Any]:
        schema = queries.get_schema()
        return self._read(
            content_warnings.TARGET,
            lambda storage: content_warnings.list_content_warnings(
                storage, self._authorization_hook, schema, limit=limit
            ),
        )

    def get_schema(self) -> Dict[str, Any]:
        return queries.get_schema()

    def get_presentation(self) -> Dict[str, Any]:
        return queries.get_presentation()

    def get_capabilities(self) -> Dict[str, Any]:
        return queries.get_capabilities()

    def get_runtime_info(self) -> Dict[str, Any]:
        return queries.get_runtime_info()

    def get_tenant_context(self) -> Dict[str, Any]:
        return queries.get_tenant_context()

    def get_config_context(self) -> Dict[str, Any]:
        return queries.get_config_context()

    def get_request_actor_info(
        self,
        *,
        headers: Optional[Dict[str, Any]] = None,
        actor_id: Optional[str] = None,
        actor_type: Optional[str] = None,
        auth_source: Optional[str] = None,
    ) -> Dict[str, Any]:
        return queries.get_request_actor_info(
            headers=headers,
            actor_id=actor_id,
            actor_type=actor_type,
            auth_source=auth_source,
        )

    def get_request_scope_info(
        self,
        *,
        headers: Optional[Dict[str, Any]] = None,
        workspace_id: Optional[str] = None,
        workspace_kind: Optional[str] = None,
        graph_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        return queries.get_request_scope_info(
            headers=headers,
            workspace_id=workspace_id,
            workspace_kind=workspace_kind,
            graph_id=graph_id,
        )

    def get_request_graph_selection_info(
        self,
        *,
        headers: Optional[Dict[str, Any]] = None,
        workspace_id: Optional[str] = None,
        workspace_kind: Optional[str] = None,
        graph_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        return queries.get_request_graph_selection_info(
            headers=headers,
            workspace_id=workspace_id,
            workspace_kind=workspace_kind,
            graph_id=graph_id,
        )

    # ==================== Saved Views ====================

    def resolve_session_nodes(self, node_ids: List[str]) -> Dict[str, Any]:
        return self._read(
            "resolve_session_nodes",
            lambda storage: views.resolve_session_nodes(
                storage, self._authorization_hook, node_ids
            ),
            nodes=[],
            edges=[],
        )

    def authorize_capture_refs(
        self,
        node_ids: List[str],
        edge_ids: List[str],
        *,
        target: str = "save_session_view",
    ) -> Dict[str, Any]:
        return self._read(
            target,
            lambda storage: views.authorize_capture_refs(
                storage, self._authorization_hook, node_ids, edge_ids, target=target
            ),
        )

    def resolve_session_node_semantics(
        self,
        node_ids: List[str],
        *,
        action: str = GRAPH_ACTION_READ,
        target: str = "resolve_session_node_semantics",
        with_edges: bool = False,
    ) -> Dict[str, Any]:
        """Resolve session node references to their type and status.

        ``action``/``target`` are required on the underlying helper, so that it
        can never pick a caller's authorization scope for it. They keep defaults
        *here* on purpose: this is a public method, and these two values are
        exactly what it evaluated before they were parameters, so an existing
        caller outside this repo is unaffected. Every caller in this repo passes
        both explicitly, and a new one should too.
        """
        return self._read(
            target,
            action=action,
            run=lambda storage: views.resolve_session_node_semantics(
                storage,
                self._authorization_hook,
                node_ids,
                action=action,
                target=target,
                with_edges=with_edges,
            ),
        )

    def get_saved_view(self, name: str) -> Dict[str, Any]:
        return self._read(
            "get_saved_view",
            lambda storage: views.get_saved_view(
                storage, self._authorization_hook, name
            ),
        )

    def list_saved_views(self) -> Dict[str, Any]:
        return self._read(
            "list_saved_views",
            lambda storage: views.list_saved_views(storage, self._authorization_hook),
        )

    # ==================== Export ====================

    def export_graph(self) -> Dict[str, Any]:
        return self._read(
            "export_graph",
            lambda storage: views.export_graph(
                storage,
                self._authorization_hook,
                requires_admin=self.export_requires_admin,
            ),
        )

    def export_graph_archive(self) -> Dict[str, Any]:
        """Build the vector-aware export archive (ZIP). See
        ``backend.service.graph_archive`` and
        docs/adr/0007-vector-aware-export-archive.md."""
        return views.export_graph_archive(
            self._storage,
            self._authorization_hook,
            requires_admin=self.export_requires_admin,
        )

    # ==================== Import ====================

    def import_graph(
        self,
        document: Any,
        execution_store: "ExecutionStore",
        event_origin: Optional[str] = None,
        event_session_id: Optional[str] = None,
        event_correlation_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        """
        Whole-graph REPLACE import. See ``backend.service.import_service`` for
        the full validate -> backup -> replace -> enqueue-embeddings sequence.

        ``execution_store`` is passed explicitly rather than owned by
        ``GraphService`` — the durable job queue backing import embeddings is
        wired up by the host application (see ``backend/api_host/server.py``),
        the same way ``session_manager`` is passed to ``create_rest_router``
        rather than constructed here.
        """
        return import_service.import_graph(
            self._storage,
            self._authorization_hook,
            execution_store,
            document,
            event_origin=event_origin,
            event_session_id=event_session_id,
            event_correlation_id=event_correlation_id,
        )

    def import_graph_archive(
        self,
        archive_bytes: bytes,
        execution_store: "ExecutionStore",
        event_origin: Optional[str] = None,
        event_session_id: Optional[str] = None,
        event_correlation_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        """
        Whole-graph REPLACE import from a vector-aware export archive (ZIP).
        See ``backend.service.import_service.import_graph_archive`` and
        docs/adr/0007-vector-aware-export-archive.md.
        """
        return import_service.import_graph_archive(
            self._storage,
            self._authorization_hook,
            execution_store,
            archive_bytes,
            event_origin=event_origin,
            event_session_id=event_session_id,
            event_correlation_id=event_correlation_id,
        )

    def preview_merge_import(
        self,
        body: Any,
        max_nodes: Optional[int] = None,
        max_edges: Optional[int] = None,
    ) -> Dict[str, Any]:
        """
        Read-only MERGE import plan and digest. See
        ``backend.service.import_service.preview_merge_import`` and
        docs/adr/0013-graph-import-merge-mode.md.
        """
        return import_service.preview_merge_import(
            self._storage,
            self._authorization_hook,
            body,
            attachment_settings=self._attachment_settings,
            max_nodes=max_nodes,
            max_edges=max_edges,
        )

    def commit_merge_import(
        self,
        body: Any,
        execution_store: "ExecutionStore",
        event_origin: Optional[str] = None,
        event_correlation_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        """
        Commit a MERGE import bound to a previewed plan. See
        ``backend.service.import_service.commit_merge_import`` and
        docs/adr/0013-graph-import-merge-mode.md.
        """
        return import_service.commit_merge_import(
            self._storage,
            self._authorization_hook,
            execution_store,
            body,
            attachment_settings=self._attachment_settings,
            event_origin=event_origin,
            event_correlation_id=event_correlation_id,
        )

    def get_import_job(
        self, execution_store: "ExecutionStore", job_id: str
    ) -> Optional[Dict[str, Any]]:
        return import_service.get_import_job(execution_store, job_id)

    def list_import_jobs(
        self, execution_store: "ExecutionStore", limit: int = 100
    ) -> List[Dict[str, Any]]:
        return import_service.list_import_jobs(execution_store, limit=limit)
