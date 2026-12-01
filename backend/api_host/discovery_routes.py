"""The ARD discovery manifest at ``/.well-known/ard.json``: builder and route.

The manifest is assembled field by field from the validated discovery
configuration and fixed core strings, built once at app construction and
served from memory, so a request never touches storage. With ``mode: off``
nothing is built and the route does not exist. See
docs/design/ard-discovery.md (Manifests, HTTP behaviour).
"""

import hashlib
import json
from dataclasses import dataclass
from datetime import datetime, timezone
from email.utils import format_datetime
from pathlib import Path
from typing import Any, Dict, List, Optional

from fastapi import FastAPI
from jsonschema import Draft202012Validator
from jsonschema.exceptions import ValidationError
from starlette.requests import Request
from starlette.responses import Response

from backend.config.discovery_config import (
    ARD_ENTRY_SCHEMA_FILE,
    MCP_SERVER_CARD_MEDIA_TYPE,
    SCHEMAS_DIR,
    SERVER_CARD_SCHEMA_FILE,
    SERVER_CARD_SCHEMA_URI,
    DiscoveryConfigError,
    DiscoverySettings,
)

from .discovery_provider import (
    DiscoveryProvider,
    apply_discovery_provider,
    parse_rfc3339_utc,
)

ARD_MANIFEST_PATH = "/.well-known/ard.json"
# The inline server card's required ``version``: a fixed core string.
SERVER_CARD_VERSION = "1.0.0"


@dataclass(frozen=True)
class DiscoveryManifest:
    """A serialised manifest and the response headers derived from it."""

    body: bytes
    etag: str
    last_modified: str
    max_age: int

    def headers(self) -> Dict[str, str]:
        return {
            "Cache-Control": f"public, max-age={self.max_age}",
            "ETag": self.etag,
            "Last-Modified": self.last_modified,
            "X-Content-Type-Options": "nosniff",
        }


def _rfc3339(moment: datetime) -> str:
    return moment.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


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


def build_discovery_manifest(
    settings: DiscoverySettings,
    updated_at: datetime,
    provider: Optional[DiscoveryProvider] = None,
) -> DiscoveryManifest:
    """Serialise the manifest once; the ETag is the SHA-256 of these bytes.

    Skill entries in ``public`` are not built yet, so the core entries are the
    server entry only. ``provider`` is consulted in ``public`` only.
    """
    core_entries = [build_server_entry(settings, updated_at)]
    entries = apply_discovery_provider(provider, core_entries, settings)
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
    )


def load_discovery_manifest(
    settings: DiscoverySettings,
    config_path: Path,
    provider: Optional[DiscoveryProvider] = None,
) -> Optional[DiscoveryManifest]:
    """Build the manifest, or None for ``mode: off``.

    The server entry's ``updatedAt`` is the modification time of the
    discovery file, so a restart with an unchanged file keeps it and the ETag.
    """
    if settings.mode == "off":
        return None
    try:
        mtime = config_path.stat().st_mtime
    except OSError:
        raise DiscoveryConfigError(
            "discovery_config.json disappeared while it was loaded",
            rule="unreadable",
        ) from None
    updated_at = datetime.fromtimestamp(int(mtime), tz=timezone.utc)
    return build_discovery_manifest(settings, updated_at, provider)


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
    app: FastAPI, manifest: Optional[DiscoveryManifest]
) -> None:
    """Serve the prebuilt manifest; without one the path stays unregistered.

    The response depends on nothing in the request but ``If-None-Match``:
    credentials, cookies, actor and ``Host`` headers are never read.
    """
    if manifest is None:
        return

    @app.api_route(ARD_MANIFEST_PATH, methods=["GET", "HEAD"], include_in_schema=False)
    async def ard_manifest(request: Request) -> Response:
        if _etag_matches(request.headers.get("if-none-match"), manifest.etag):
            return Response(status_code=304, headers=manifest.headers())
        return Response(
            content=manifest.body,
            media_type="application/json",
            headers=manifest.headers(),
        )
