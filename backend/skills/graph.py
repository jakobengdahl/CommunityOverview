"""Serve Skill nodes from the graph as skills.

The MCP catalog, the agent worker and the built-in assistant's expert agents
all read Skill nodes through one ``GraphSkillProvider``, so every surface
applies the same sanitisation to the same node content.
"""

import asyncio
import itertools
import logging
import re
import threading
from types import SimpleNamespace
from typing import Optional, Sequence

import yaml

from backend.skills.loader import SkillDefinition, SkillsLoader
from backend.skills.lock import is_locked
from backend.skills.mcp import (
    MAX_BYTES,
    MAX_FILES,
    InProcessSkillChangePublisher,
    SkillFiles,
    SkillsExtension,
    apply_catalog,
)

logger = logging.getLogger(__name__)

_RESERVED_ROOTS = ("graph-working-method", "graph-semantics")
_FRONTMATTER = re.compile(r"\A---[ \t]*\r?\n.*?^---[ \t]*(?:\r?\n|\Z)", re.M | re.S)
_PATH_CHARS = re.compile(r"[^A-Za-z0-9_.-]+")
_GENERATIONS = itertools.count(1)


def _is_skill(node) -> bool:
    return getattr(node.type, "value", node.type) == "Skill"


def is_skill_node_event(event) -> bool:
    """Whether a graph event can change which Skill nodes are served."""
    from backend.core.events.models import EntityKind

    entity = event.entity
    if entity.kind is not EntityKind.NODE:
        return False
    # A type change away from Skill must revoke the listing too.
    types = {
        entity.type,
        *((side or {}).get("type") for side in (entity.before, entity.after)),
    }
    return "Skill" in types


def _allowed_tools(meta) -> list:
    tools = meta.get("allowed_tools")
    return [str(t) for t in tools] if isinstance(tools, list) else []


def _slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")[:64].strip("-")


class GraphSkillProvider:
    """Supply readable Skill nodes; one snapshot per ``skills()`` call."""

    def __init__(
        self,
        storage,
        authorization_hook=None,
        attachment_settings=None,
        ttl_ms: int = 0,
    ):
        self.storage = storage
        self.authorization_hook = authorization_hook
        # None when attachment content may not be served to MCP callers.
        self.attachment_settings = attachment_settings
        self.ttl_ms = ttl_ms
        # Access varies per node, so a shared cache would leak skills.
        self.cache_scope = "private"
        self.node_ids: dict = {}
        self.with_attachments: set = set()
        # Served attachment file URI -> (node id, attachment record), for audit.
        self.attachment_records: dict = {}
        # Node id -> root it was last served under; incumbents win clashes.
        self._roots: dict = {}
        self._sanitizer = SkillsLoader()
        # Creation order, so a catalogue built from an older copy is detectable.
        self.generation = next(_GENERATIONS)

    def fresh(self) -> "GraphSkillProvider":
        """A copy to build a catalogue with off the request path.

        ``skills()`` replaces the state ``can_read`` checks the served
        catalogue against, so a build that may yield or fail before its swap
        uses a copy; the copy serves its catalogue once that is swapped in.
        """
        copy = GraphSkillProvider(
            self.storage, self.authorization_hook, self.attachment_settings, self.ttl_ms
        )
        copy._roots = dict(self._roots)
        return copy

    def _body(self, node) -> str:
        content = (node.metadata or {}).get("content")
        if not isinstance(content, str):
            return ""
        return self._sanitizer._sanitize(_FRONTMATTER.sub("", content, count=1))

    def _optional_text(self, value) -> Optional[str]:
        if not isinstance(value, str):
            return None
        return self._sanitizer._sanitize(value) or None

    def skill_definition(
        self, node_id: str, max_chars: Optional[int] = None
    ) -> Optional[SkillDefinition]:
        """The node as a prompt skill, or None when it is no usable Skill node."""
        node = self.storage.get_node(node_id)
        if node is None or not _is_skill(node):
            return None
        body = self._body(node)
        if not body:
            return None
        meta = node.metadata or {}
        name, description = node.name or "", node.description or ""
        tools = _allowed_tools(meta)
        # Like the served frontmatter: a name, description or allowed-tools the
        # sanitizer would change rejects the skill rather than being rewritten.
        if any(
            self._sanitizer._sanitize(v) != v.strip()
            for v in (name, description, " ".join(tools))
        ):
            return None
        return SkillDefinition(
            id=node.id,
            name=name.strip(),
            description=description.strip(),
            content=body[:max_chars] if max_chars else body,
            allowed_tools=tools,
            when_to_use=self._optional_text(meta.get("when_to_use")),
            effort=self._optional_text(meta.get("effort")),
            source_url=meta.get("source_url") or f"graph://skill/{node.id}",
        )

    def _attachments(self, node, records_out: dict) -> dict:
        settings = self.attachment_settings
        if settings is None:
            return {}
        records = sorted(
            settings.store.list(settings.namespace, node.id), key=lambda r: r.id
        )
        # SKILL.md takes one of the file slots.
        if len(records) >= MAX_FILES or sum(r.size for r in records) > MAX_BYTES:
            raise ValueError("Skill exceeds size limit")
        files = {}
        for record in records:
            path = "references/" + (
                _PATH_CHARS.sub("-", record.filename).strip(".-") or record.id
            )
            with settings.store.open_read(
                settings.namespace, node.id, record.id
            ) as stream:
                data = stream.read(MAX_BYTES + 1)
            try:
                text = data.decode("utf-8")
            except UnicodeDecodeError:
                continue  # Skill files are text; binary attachments are not served.
            if path not in files:
                files[path] = text
                records_out[path] = record
        return files

    def _files(self, node, records_out: dict) -> SkillFiles:
        meta = node.metadata or {}
        path = meta.get("skill_path")
        path = path.strip("/") if isinstance(path, str) and path.strip("/") else ""
        name = path.rsplit("/", 1)[-1] if path else _slug(node.name or "")
        description = node.description or meta.get("when_to_use") or ""
        frontmatter = {"name": name, "description": description[:1024].strip()}
        tools = _allowed_tools(meta)
        if tools:
            frontmatter["allowed-tools"] = " ".join(tools)
        metadata = {"node-id": node.id, "revision": str(node.revision)}
        if meta.get("version"):
            metadata["version"] = str(meta["version"])
        frontmatter["metadata"] = metadata
        body = self._body(node)
        if not body:
            raise ValueError("Skill content rejected")
        dumped = yaml.safe_dump(frontmatter, sort_keys=False, allow_unicode=True)
        text = f"---\n{dumped}---\n{body}"
        files = self._attachments(node, records_out)
        return SkillFiles(name, {**files, "SKILL.md": text}, path)

    def skills(self) -> Sequence[SkillFiles]:
        candidates = []
        for node in sorted(self.storage.get_all_nodes(), key=lambda n: n.id):
            if not _is_skill(node) or node.archived:
                continue
            if not (node.metadata or {}).get("content"):
                continue
            records = {}
            try:
                skill = self._files(node, records)
                # The catalog's own validation, one skill at a time, so one bad
                # node cannot take every other skill down with it.
                SkillsExtension([SimpleNamespace(skills=lambda: [skill])], 0, "private")
            except Exception as exc:
                logger.warning("Skill node %s not served: %s", node.id, exc)
                continue
            candidates.append((node, skill, skill.path or skill.name, records))

        def clash(a, b) -> bool:
            return (
                a[1].name == b[1].name
                or a[2] == b[2]
                or a[2].startswith(b[2] + "/")
                or b[2].startswith(a[2] + "/")
            )

        # On a name or path clash a locked node beats an unlocked one, as only
        # a person can lock; otherwise the skill already served under that
        # root keeps it, since node fields such as created_at are
        # caller-supplied and no newcomer can claim precedence. Clashing
        # newcomers of the same rank are all withheld.
        incumbents = [c for c in candidates if self._roots.get(c[0].id) == c[2]]
        newcomers = [c for c in candidates if self._roots.get(c[0].id) != c[2]]
        locked = [c for c in candidates if is_locked(c[0])]
        reserved = [(None, SimpleNamespace(name=r), r) for r in _RESERVED_ROOTS]
        served = []
        ordered = sorted(incumbents + newcomers, key=lambda c: not is_locked(c[0]))
        for candidate in ordered:
            rank = is_locked(candidate[0])
            rivals = reserved + served
            if candidate in newcomers:
                rivals += [
                    c
                    for c in newcomers
                    if c is not candidate and is_locked(c[0]) == rank
                ]
            if not rank:
                rivals += locked
            if any(clash(candidate, other) for other in rivals):
                logger.warning("Skill node %s not served: path in use", candidate[0].id)
                continue
            served.append(candidate)

        node_ids, with_attachments, attachment_records = {}, set(), {}
        for node, skill, root, records in served:
            node_ids[skill.name] = node.id
            if len(skill.files) > 1:
                with_attachments.add(skill.name)
            for path, record in records.items():
                attachment_records[f"skill://{root}/{path}"] = (node.id, record)
        self.node_ids, self.with_attachments = node_ids, with_attachments
        self.attachment_records = attachment_records
        self._roots = {node.id: root for node, _, root, _ in served}
        return [skill for _, skill, _, _ in served]

    def file_available(self, uri: str) -> bool:
        """Whether a served attachment file still exists and opens now."""
        found = self.attachment_records.get(uri)
        if found is None:
            return True
        from backend.core.attachment_store import AttachmentNotFound

        settings = self.attachment_settings
        try:
            settings.store.open_read(settings.namespace, found[0], found[1].id).close()
        except (AttachmentNotFound, OSError):
            return False
        return True

    def audit_read(self, uri: str, text: str) -> None:
        """Record a served attachment file like an attachment content read."""
        found = self.attachment_records.get(uri)
        if found is not None:
            from backend.service.attachment_tools import AttachmentReadTools

            AttachmentReadTools.audit("read", *found, len(text))

    def audit_refusal(self, uri: str, outcome: Optional[str] = None) -> None:
        """Record a refused attachment file read with read_node_attachment's outcome."""
        found = self.attachment_records.get(uri)
        if found is not None:
            from backend.service.attachment_tools import audit_attachment_refusal

            outcome = outcome or self._refusal(found[0], True) or "access_denied"
            audit_attachment_refusal("read_node_attachment", outcome)

    async def can_read(self, ctx, skill_name: str) -> bool:
        node_id = self.node_ids.get(skill_name, "")
        return self._refusal(node_id, skill_name in self.with_attachments) is None

    def _refusal(self, node_id: str, attachments: bool) -> Optional[str]:
        """None when the node may be read, else read_node_attachment's outcome."""
        from backend.runtime.authorization import GRAPH_ACTION_READ
        from backend.service.access import evaluate_graph_access, is_node_visible

        node = self.storage.get_node(node_id)
        if node is None or not _is_skill(node) or node.archived:
            return "not_found"
        if self.authorization_hook is None:
            return None
        try:
            # Attachment files also need read_node_attachment's grants and
            # narrowing (AttachmentReadTools.authorize, then resolve).
            targets = ["get_node_details"]
            if attachments:
                targets += ["get_node_attachment", "read_node_attachment_content"]
            decisions = [
                evaluate_graph_access(
                    self.authorization_hook, action=GRAPH_ACTION_READ, target=target
                )
                for target in targets
            ]
            if not all(d.allowed for d in decisions):
                return "access_denied"
            if not all(is_node_visible(node, d.graph_access) for d in decisions):
                return "not_found"
            return None
        except Exception:
            return "failed"


class SkillCatalogRefresher:
    """Rebuild the MCP skills catalogue after Skill node changes.

    ``changed()`` only records that the catalogue is stale; it is safe on any
    thread, under the storage lock. As for the ARD manifest, one worker (a
    task on the server's loop, started on demand and gone when idle) waits
    ``debounce`` seconds before each rebuild, so a burst of changes costs one
    rebuild and rebuilds never run more often than that; a failed rebuild
    keeps the served catalogue and is retried with backoff.
    """

    debounce = 1.0
    retry_max = 60.0

    def __init__(self, mcp, extension):
        self.mcp, self.extension = mcp, extension
        self.publisher = InProcessSkillChangePublisher(mcp._subscriptions)
        self.loop = None
        self._lock = threading.Lock()
        self._pending = False
        self._worker = None
        # Notifications a failed publish did not deliver; a retry would find
        # the catalogue already swapped and announce nothing.
        self._owed_list, self._owed_uris = False, set()
        # Generation of the provider copy the last rebuild swapped in.
        self._generation = 0
        extension.catalog_listeners.append(self._swapped)

    def _swapped(self) -> None:
        # A schema change builds its catalogue before taking refresh_lock, so
        # it can swap in one older than a rebuild that landed in between.
        built = [
            p.generation
            for p in self.extension.providers
            if isinstance(p, GraphSkillProvider)
        ]
        if built and min(built) < self._generation:
            self.changed()

    def follow(self, storage) -> None:
        """Mark the catalogue stale on Skill node events and whole reloads."""

        def on_graph_event(event) -> None:
            if is_skill_node_event(event):
                self.changed()

        storage.add_system_listener(on_graph_event)
        storage.add_reload_listener(self.changed)

    def start(self, loop) -> None:
        with self._lock:
            self.loop = loop
            self._schedule()

    def stop(self) -> None:
        with self._lock:
            self.loop = None
            if self._worker is not None:
                self._worker.cancel()
                self._worker = None

    def changed(self) -> None:
        with self._lock:
            self._pending = True
            self._schedule()

    def _schedule(self) -> None:
        loop = self.loop
        if not self._pending or self._worker is not None:
            return
        if loop is None or loop.is_closed():
            return
        self._worker = asyncio.run_coroutine_threadsafe(self._run(), loop)

    async def _run(self) -> None:
        delay = self.debounce
        try:
            while True:
                await asyncio.sleep(delay)
                with self._lock:
                    if not self._pending:
                        self._worker = None
                        return
                    self._pending = False
                if await self.rebuild():
                    delay = self.debounce
                    continue
                with self._lock:
                    self._pending = True
                delay = min(max(delay, self.debounce) * 2, self.retry_max)
        except BaseException:
            with self._lock:
                self._worker = None
            raise

    async def rebuild(self) -> bool:
        """Swap in a fresh catalogue; on failure keep serving the last one."""
        from mcp.shared.subscriptions import ResourceUpdated

        extension = self.extension
        refresher = self

        class OwedResourceList:
            async def publish(self):
                refresher._owed_list = True

        try:
            # Built under the lock, so the providers a schema change swapped
            # in are the ones used; built off the loop, as it reads storage.
            async with extension.refresh_lock:
                providers = [
                    p.fresh() if isinstance(p, GraphSkillProvider) else p
                    for p in extension.providers
                ]
                updated = await asyncio.to_thread(
                    SkillsExtension, providers, extension.ttl_ms, extension.cache_scope
                )
                self._generation = max(
                    [self._generation]
                    + [
                        p.generation
                        for p in providers
                        if isinstance(p, GraphSkillProvider)
                    ]
                )
                changed = await apply_catalog(
                    self.mcp, extension, updated, OwedResourceList()
                )
            self._owed_uris.update(changed)
            if self._owed_list:
                await self.publisher.publish()
                self._owed_list = False
            bus = self.mcp._subscriptions
            for uri in sorted(self._owed_uris):
                await bus.publish(ResourceUpdated(uri=uri))
                self._owed_uris.discard(uri)
        except Exception as exc:
            # The type only: a message could quote skill content.
            logger.warning(
                "Skill catalog rebuild failed (%s); serving the previous catalog",
                type(exc).__name__,
            )
            return False
        return True
