"""The ARD discovery manifest at ``/.well-known/ard.json``: builder and route.

The manifest is assembled field by field from the validated discovery
configuration, fixed core strings and, in ``public`` only, the skills an
anonymous caller can read. It is built at app construction and served from
memory, so a request never touches storage; in ``public`` it is rebuilt off
the request path after the changes it is built from. With ``mode: off``
nothing is built and the route does not exist. See docs/design/ard-discovery.md
(Manifests, HTTP behaviour, The ``discoverable`` flag on Skill nodes,
``updatedAt``, ETag and rebuilds).
"""

import asyncio
import hashlib
import inspect
import json
import logging
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import datetime, timezone
from email.utils import format_datetime
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

from fastapi import FastAPI
from jsonschema import Draft202012Validator
from jsonschema.exceptions import ValidationError
from starlette.requests import Request
from starlette.responses import Response

from backend.config.discovery_config import (
    AGENT_SKILLS_MD_MEDIA_TYPE,
    ARD_ENTRY_SCHEMA_FILE,
    MCP_SERVER_CARD_MEDIA_TYPE,
    SCHEMAS_DIR,
    SERVER_CARD_SCHEMA_FILE,
    SERVER_CARD_SCHEMA_URI,
    DiscoveryConfigError,
    DiscoverySettings,
    _check_plain_text,
)

from .discovery_provider import (
    DiscoveryProvider,
    apply_discovery_provider,
    checked_core_entries,
    parse_rfc3339_utc,
)

logger = logging.getLogger(__name__)

ARD_MANIFEST_PATH = "/.well-known/ard.json"
# A burst of source changes within this window costs one rebuild.
REBUILD_DEBOUNCE_SECONDS = 1.0
# A failed rebuild is retried, waiting twice as long after each further
# failure up to this bound, so a lasting failure costs one build a minute.
REBUILD_RETRY_MAX_SECONDS = 60.0
# The inline server card's required ``version``: a fixed core string.
SERVER_CARD_VERSION = "1.0.0"
# Skill entry text: displayName as entry.display_name, description as the
# skill frontmatter's description.
SKILL_DISPLAY_NAME_MAX_LENGTH = 100
SKILL_DESCRIPTION_MAX_LENGTH = 1024
# Fixed core text for the built-in skills (layers 1 and 2), so no schema or
# graph text reaches their entries.
BUILTIN_SKILL_TEXT = {
    "graph-working-method": (
        "Graph working method",
        "How to search, inspect and change this knowledge graph with its MCP tools.",
    ),
    "graph-semantics": (
        "Graph semantics",
        "The types and vocabularies this knowledge graph uses, for its MCP tools.",
    ),
}


@dataclass(frozen=True)
class DiscoveryManifest:
    """A serialised manifest and the response headers derived from it."""

    body: bytes
    etag: str
    last_modified: str
    max_age: int
    # The core entries before the provider, for the next build's updatedAt.
    core_entries: Tuple[Dict[str, Any], ...] = field(default=(), compare=False)

    def headers(self) -> Dict[str, str]:
        return {
            "Cache-Control": f"public, max-age={self.max_age}",
            "ETag": self.etag,
            "Last-Modified": self.last_modified,
            "X-Content-Type-Options": "nosniff",
        }


def _rfc3339(moment: datetime) -> str:
    return moment.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _mtime(path: Path) -> datetime:
    return datetime.fromtimestamp(int(path.stat().st_mtime), tz=timezone.utc)


def _builtin_updated_at(name: str) -> Optional[datetime]:
    """When a built-in skill's content source last changed, or None if unknown.

    Layer 1 is written in the core skill module; layer 2 is the schema and
    presentation the ``SchemaSource`` supplies.
    """
    from backend.config.config_loader import get_schema_source
    from backend.skills.mcp import CoreSkillProvider

    try:
        if name == "graph-working-method":
            return _mtime(Path(inspect.getsourcefile(CoreSkillProvider)))
        modified_at = getattr(get_schema_source(), "modified_at", None)
        moment = modified_at() if modified_at is not None else None
        return moment.astimezone(timezone.utc) if moment is not None else None
    except Exception:
        return None


def build_server_entry(
    settings: DiscoverySettings, updated_at: datetime
) -> Dict[str, Any]:
    """The MCP server entry, identical in ``listed`` and ``public``.

    Every value comes from the validated configuration or a core constant;
    the card carries no tools, resources, prompts or instructions.
    """
    entry = settings.entry
    return {
        "identifier": settings.server_identifier,
        "displayName": entry.display_name,
        "type": MCP_SERVER_CARD_MEDIA_TYPE,
        "data": {
            "$schema": SERVER_CARD_SCHEMA_URI,
            "name": settings.server_card_name,
            "version": SERVER_CARD_VERSION,
            "title": entry.display_name,
            "description": entry.description,
            "remotes": [{"type": "streamable-http", "url": settings.mcp_url}],
        },
        "description": entry.description,
        "representativeQueries": list(entry.representative_queries),
        "tags": list(entry.tags),
        "updatedAt": _rfc3339(updated_at),
    }


def _skill_node_text(provider, name: str):
    """(displayName, description, updated_at) of a discoverable Skill node, or None.

    The text is the node's name and ``when_to_use`` after the skill
    sanitisation, with whitespace runs folded to one space; text that would
    still fail the discovery plain-text rules drops the skill, never cleaned.
    """
    node_id = provider.node_ids.get(name)
    node = provider.storage.get_node(node_id) if node_id else None
    if node is None or (node.metadata or {}).get("discoverable") is not True:
        return None
    definition = provider.skill_definition(node_id)
    if definition is None:
        return None
    display_name = " ".join(definition.name.split())
    description = " ".join((definition.when_to_use or "").split()) or None
    for text, limit in (
        (display_name, SKILL_DISPLAY_NAME_MAX_LENGTH),
        (description, SKILL_DESCRIPTION_MAX_LENGTH),
    ):
        if text is None:
            continue
        try:
            _check_plain_text(text)
        except ValueError:
            return None
        if len(text) > limit:
            return None
    updated_at = node.updated_at
    if updated_at.tzinfo is None:
        updated_at = updated_at.replace(tzinfo=timezone.utc)
    try:
        # A stored offset can push a moment near the calendar edges past it.
        updated_at = updated_at.astimezone(timezone.utc)
    except (OverflowError, ValueError):
        return None
    return display_name, description, updated_at


async def _anonymous_skill_entries(extension, settings: DiscoverySettings):
    from backend.runtime.authorization import use_request_authorization
    from backend.skills.graph import GraphSkillProvider
    from backend.skills.mcp import CoreSkillProvider, GraphSemanticsProvider

    builtin = {
        "graph-working-method": CoreSkillProvider,
        "graph-semantics": GraphSemanticsProvider,
    }
    entries = []
    # apply_catalog swaps entries and owners in two steps; a build that sees
    # them apart fails, and the catalogue change it raced rebuilds again.
    catalog, owners = extension.entries, extension.owners
    if not catalog.keys() <= owners.keys():
        raise RuntimeError("skill catalogue changed during the build")
    # No headers, actor, principal or scope: the read check sees no identity.
    with use_request_authorization():
        for uri, item in list(catalog.items()):
            provider, name = owners[uri]
            # Exact types: only core providers and Skill nodes are listed.
            if type(provider) is builtin.get(name):
                display_name, description = BUILTIN_SKILL_TEXT[name]
                updated_at = _builtin_updated_at(name)
            elif type(provider) is GraphSkillProvider:
                text = _skill_node_text(provider, name)
                if text is None:
                    continue
                display_name, description, updated_at = text
            else:
                continue
            try:
                readable = await extension.allowed(None, uri) is True
            except Exception:
                readable = False
            if not readable:
                continue
            digest = next(
                (f["digest"] for f in item["resources"] if f["uri"] == uri), ""
            )
            entry = {
                "identifier": settings.skill_identifier(name),
                "displayName": display_name,
                "type": AGENT_SKILLS_MD_MEDIA_TYPE,
                "url": uri,
                **({"description": description} if description else {}),
                "metadata": {
                    "mcpServer": settings.server_identifier,
                    "sha256": digest.removeprefix("sha256:"),
                },
                **({"updatedAt": _rfc3339(updated_at)} if updated_at else {}),
            }
            entries.append(entry)
    return entries


def build_skill_entries(extension, settings: DiscoverySettings) -> List[Dict[str, Any]]:
    """Skill entries for ``public``, in catalogue order, before core validation.

    Lists the built-in skills and the Skill nodes flagged ``discoverable``,
    each only when the MCP skill read check (``SkillsExtension.allowed``,
    which ends in ``SkillProvider.can_read``) allows a caller with no
    identity. Runs in a fresh thread, so no request's context reaches it and
    it works whether or not an event loop is running.
    """
    if settings.mode != "public" or extension is None:
        return []
    with ThreadPoolExecutor(max_workers=1) as pool:
        return pool.submit(
            asyncio.run, _anonymous_skill_entries(extension, settings)
        ).result()


def _validate_against_pinned_schemas(manifest: Dict[str, Any]) -> None:
    ard = json.loads((SCHEMAS_DIR / ARD_ENTRY_SCHEMA_FILE).read_bytes())
    card = json.loads((SCHEMAS_DIR / SERVER_CARD_SCHEMA_FILE).read_bytes())
    card_validator = Draft202012Validator({**card, "$ref": "#/$defs/ServerCard"})
    try:
        Draft202012Validator({**ard, "$ref": "#/$defs/ArdManifest"}).validate(manifest)
        for entry in manifest["entries"]:
            # A card may also be given by ``url``, which core does not fetch.
            if entry["type"] == MCP_SERVER_CARD_MEDIA_TYPE and "data" in entry:
                card_validator.validate(entry["data"])
    except ValidationError:
        raise DiscoveryConfigError(
            "The ARD manifest built from discovery_config.json does not "
            "validate against the pinned schemas",
            rule="manifest",
        ) from None


def _latest_updated_at(entries: List[Dict[str, Any]], default: datetime) -> datetime:
    moments = [parse_rfc3339_utc(entry.get("updatedAt")) for entry in entries]
    return max([default, *(moment for moment in moments if moment is not None)])


def _carry_updated_at(
    entries: List[Dict[str, Any]],
    previous: Optional[DiscoveryManifest],
    changed_at: Optional[datetime],
) -> List[Dict[str, Any]]:
    """Keep an entry's earlier ``updatedAt`` when nothing else in it differs.

    Without a previous build each entry keeps the time of its source; after
    one, a new or changed entry takes ``changed_at``, the time of the change.
    """
    if previous is None or changed_at is None:
        return entries

    def content(entry):
        return {key: value for key, value in entry.items() if key != "updatedAt"}

    before = {entry["identifier"]: entry for entry in previous.core_entries}
    carried = []
    for entry in entries:
        old = before.get(entry["identifier"])
        if old is None or content(old) != content(entry):
            carried.append({**entry, "updatedAt": _rfc3339(changed_at)})
        elif "updatedAt" in old:
            carried.append({**entry, "updatedAt": old["updatedAt"]})
        else:
            carried.append(content(entry))
    return carried


def build_discovery_manifest(
    settings: DiscoverySettings,
    updated_at: datetime,
    provider: Optional[DiscoveryProvider] = None,
    skill_entries: Sequence[Dict[str, Any]] = (),
    *,
    previous: Optional[DiscoveryManifest] = None,
    changed_at: Optional[datetime] = None,
    schema_revision: int = 0,
) -> DiscoveryManifest:
    """Serialise the manifest once; the ETag is the SHA-256 of these bytes.

    ``skill_entries`` and ``provider`` are used in ``public`` only; skill
    entries that fail core validation are dropped there. A rebuild passes the
    ``previous`` build and the time of the change that caused it.
    """
    server_entry = build_server_entry(settings, updated_at)
    core_entries = [server_entry]
    if settings.mode == "public":
        core_entries = checked_core_entries(server_entry, skill_entries, settings)
    core_entries = _carry_updated_at(core_entries, previous, changed_at)
    entries = apply_discovery_provider(
        provider, core_entries, settings, schema_revision=schema_revision
    )
    manifest = {"entries": entries}
    _validate_against_pinned_schemas(manifest)
    body = json.dumps(manifest, ensure_ascii=False, separators=(",", ":")).encode(
        "utf-8"
    )
    last_modified = _latest_updated_at(entries, updated_at)
    return DiscoveryManifest(
        body=body,
        etag=f'"{hashlib.sha256(body).hexdigest()}"',
        last_modified=format_datetime(
            last_modified.astimezone(timezone.utc), usegmt=True
        ),
        max_age=settings.cache_max_age_seconds,
        core_entries=tuple(core_entries),
    )


def _config_updated_at(config_path: Path) -> datetime:
    try:
        return _mtime(config_path)
    except OSError:
        raise DiscoveryConfigError(
            "discovery_config.json disappeared while it was loaded",
            rule="unreadable",
        ) from None


def load_discovery_manifest(
    settings: DiscoverySettings,
    config_path: Path,
    provider: Optional[DiscoveryProvider] = None,
    skill_entries: Sequence[Dict[str, Any]] = (),
) -> Optional[DiscoveryManifest]:
    """Build the manifest, or None for ``mode: off``.

    The server entry's ``updatedAt`` is the modification time of the
    discovery file, so a restart with an unchanged file keeps it and the ETag.
    """
    if settings.mode == "off":
        return None
    updated_at = _config_updated_at(config_path)
    return build_discovery_manifest(settings, updated_at, provider, skill_entries)


class DiscoveryManifestCache:
    """The served manifest, replaced whole by rebuilds off the request path.

    ``changed()`` only records that a source changed. One worker thread,
    started on demand and gone when idle, waits ``REBUILD_DEBOUNCE_SECONDS``
    before each rebuild, so a burst of changes costs one build and rebuilds
    never run more often than that; a failed rebuild is retried with backoff.
    A request reads ``manifest`` once, so body, ETag and headers always come
    from the same build.
    """

    def __init__(
        self,
        manifest: DiscoveryManifest,
        build: Optional[Callable[..., DiscoveryManifest]] = None,
    ):
        self.manifest = manifest
        self._build = build
        self._debounce = REBUILD_DEBOUNCE_SECONDS
        self._lock = threading.Lock()
        self._changed_at: Optional[datetime] = None
        self._schema_revision = 0
        self._worker: Optional[threading.Thread] = None

    def changed(self, at: Optional[datetime] = None, *, schema: bool = False) -> None:
        """Note a source change at ``at`` (default now); never blocks on a build."""
        if self._build is None:
            return
        at = at or datetime.now(timezone.utc)
        with self._lock:
            self._schema_revision += schema
            self._changed_at = max(self._changed_at or at, at)
            if self._worker is None:
                self._worker = threading.Thread(
                    target=self._run, name="ard-manifest-rebuild", daemon=True
                )
                self._worker.start()

    def _run(self) -> None:
        delay = self._debounce
        while True:
            time.sleep(delay)
            with self._lock:
                changed_at, self._changed_at = self._changed_at, None
                schema_revision = self._schema_revision
                if changed_at is None:
                    self._worker = None
                    return
            if self.rebuild(changed_at, schema_revision):
                delay = self._debounce
                continue
            # Keep the change pending: the build may have been dropping a
            # revoked listing, which must not wait for an unrelated change.
            with self._lock:
                self._changed_at = max(self._changed_at or changed_at, changed_at)
            delay = min(max(delay, self._debounce) * 2, REBUILD_RETRY_MAX_SECONDS)

    def rebuild(self, changed_at: datetime, schema_revision: int = 0) -> bool:
        """Build and swap in a new manifest; on failure keep serving the last."""
        try:
            manifest = self._build(
                previous=self.manifest,
                changed_at=changed_at,
                schema_revision=schema_revision,
            )
        except Exception as exc:
            # The type only: a message could quote graph or schema text.
            logger.warning(
                "ARD manifest rebuild failed (%s); serving the previous manifest",
                type(exc).__name__,
            )
            return False
        self.manifest = manifest
        return True


def public_manifest_cache(
    settings: DiscoverySettings,
    config_path: Path,
    extension,
    provider: Optional[DiscoveryProvider] = None,
) -> DiscoveryManifestCache:
    """Build the ``public`` manifest and a cache that rebuilds it the same way.

    The configuration is read once at startup, so the server entry's source
    time is fixed here.
    """
    updated_at = _config_updated_at(config_path)

    def build(**rebuild) -> DiscoveryManifest:
        return build_discovery_manifest(
            settings,
            updated_at,
            provider,
            build_skill_entries(extension, settings),
            **rebuild,
        )

    return DiscoveryManifestCache(build(), build)


def _is_skill_node_event(event) -> bool:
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


def follow_discovery_sources(
    cache: DiscoveryManifestCache, storage, schema_changes, extension
) -> None:
    """Rebuild after the changes the ``public`` manifest is built from.

    Skill node writes, whole-graph reloads, applied schema changes and swaps
    of the skills catalogue. Each hook only marks the cache changed; none
    builds on the writer's thread or under a storage lock.
    """

    def on_graph_event(event) -> None:
        if _is_skill_node_event(event):
            cache.changed(event.occurred_at)

    def on_schema_change(config):
        async def commit():
            cache.changed(schema=True)

        return commit

    storage.add_system_listener(on_graph_event)
    storage.add_reload_listener(cache.changed)
    schema_changes.add_listener(on_schema_change)
    if extension is not None:
        extension.catalog_listeners.append(cache.changed)


def _etag_matches(if_none_match: Optional[str], etag: str) -> bool:
    """RFC 9110 If-None-Match: weak comparison against a list or ``*``."""
    if if_none_match is None:
        return False
    for candidate in if_none_match.split(","):
        candidate = candidate.strip()
        if candidate == "*" or candidate.removeprefix("W/") == etag:
            return True
    return False


def register_discovery_routes(
    app: FastAPI, cache: Optional[DiscoveryManifestCache]
) -> None:
    """Serve the cached manifest; without one the path stays unregistered.

    The response depends on nothing in the request but ``If-None-Match``:
    credentials, cookies, actor and ``Host`` headers are never read.
    """
    if cache is None:
        return

    @app.api_route(ARD_MANIFEST_PATH, methods=["GET", "HEAD"], include_in_schema=False)
    async def ard_manifest(request: Request) -> Response:
        manifest = cache.manifest
        if _etag_matches(request.headers.get("if-none-match"), manifest.etag):
            return Response(status_code=304, headers=manifest.headers())
        return Response(
            content=manifest.body,
            media_type="application/json",
            headers=manifest.headers(),
        )
