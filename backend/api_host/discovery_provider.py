"""The ``DiscoveryProvider`` seam and core validation of what it returns.

A deployment registers a provider as ``RuntimeExtensions(discovery_provider=...)``
to adjust the manifest in ``public`` mode, for example to adjust tags. Core
calls it only in ``public``, once per build, and keeps only the entries that
pass every check below; anything that fails is dropped, and a provider that
raises or returns garbage leaves the core entries. See
docs/design/ard-discovery.md (``DiscoveryProvider`` seam).
"""

from __future__ import annotations

import copy
import json
import logging
import math
import re
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Dict, List, Mapping, Optional, Protocol, Sequence

from jsonschema import Draft202012Validator

from backend.config.discovery_config import (
    AGENT_SKILLS_JSON_MEDIA_TYPE,
    AGENT_SKILLS_MD_MEDIA_TYPE,
    AIR_URN_PREFIX,
    ARD_ENTRY_SCHEMA_FILE,
    MCP_SERVER_CARD_MEDIA_TYPE,
    SCHEMAS_DIR,
    SERVER_CARD_SCHEMA_FILE,
    SERVER_CARD_SCHEMA_URI,
    DiscoverySettings,
    air_urn_in_namespace,
    is_air_urn,
    names_foreign_air_urn,
)

logger = logging.getLogger(__name__)

MAX_ENTRIES = 100
MAX_MANIFEST_BYTES = 64 * 1024
# The ARD media types this design uses; any other ``type`` drops the entry.
ENTRY_MEDIA_TYPES = frozenset(
    {
        MCP_SERVER_CARD_MEDIA_TYPE,
        AGENT_SKILLS_MD_MEDIA_TYPE,
        AGENT_SKILLS_JSON_MEDIA_TYPE,
    }
)
# Provider output deeper than this is refused rather than walked.
_MAX_DEPTH = 32
_RFC3339_UTC_RE = re.compile(
    r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(\.[0-9]+)?Z", re.ASCII
)
# A token holding any of these is a URL candidate from the start of the match:
# a scheme and a slash or backslash, a WHATWG special scheme and a colon, or a
# doubled slash or backslash in any mix.
_URL_CANDIDATE_RE = re.compile(
    r"[A-Za-z][A-Za-z0-9+.-]*:[/\\]|(?:https?|wss?|ftp|file):|[/\\][/\\]",
    re.IGNORECASE | re.ASCII,
)
# ASCII TAB, LF and CR, which a WHATWG URL parser removes from anywhere.
_WHATWG_STRIPPED = dict.fromkeys(map(ord, "\t\n\r"))
_ABSOLUTE_HTTP_RE = re.compile(r"(https?)://([^/?#]*)", re.ASCII)
_SKILL_URL_PREFIX = "skill://"
_DEFAULT_PORTS = {"http": "80", "https": "443"}
# Values checked by their own rule, by exact path from the entry root.
_OWN_RULE_PATHS = frozenset(
    {("identifier",), ("type",), ("updatedAt",), ("metadata", "mcpServer")}
)
_URI_FORMATS = frozenset({"uri", "uri-reference", "iri", "iri-reference"})


def _declares_uri(node: Any) -> bool:
    """Whether a property schema allows a URI string, directly or in a branch."""
    if not isinstance(node, dict):
        return False
    if node.get("format") in _URI_FORMATS:
        return True
    branches = [
        *node.get("oneOf", []),
        *node.get("anyOf", []),
        *node.get("allOf", []),
    ]
    return any(_declares_uri(branch) for branch in [*branches, node.get("items")])


def _uri_keys(schema: Any) -> set:
    """Every property name a pinned schema declares as a URI, at any depth."""
    keys = set()
    if isinstance(schema, dict):
        for name, sub in (schema.get("properties") or {}).items():
            if _declares_uri(sub):
                keys.add(name)
        for sub in schema.values():
            keys |= _uri_keys(sub)
    elif isinstance(schema, list):
        for sub in schema:
            keys |= _uri_keys(sub)
    return keys


@dataclass(frozen=True)
class DiscoveryContext:
    """What a provider may know: no storage, request, principal or schema.

    ``schema_revision`` counts the schema changes applied since the process
    started; a build at startup sees 0.
    """

    settings: DiscoverySettings
    mode: str
    schema_revision: int = 0


class DiscoveryProvider(Protocol):
    def entries(
        self, core_entries: Sequence[Mapping[str, Any]], context: DiscoveryContext
    ) -> Sequence[Mapping[str, Any]]: ...


class DefaultDiscoveryProvider:
    """Publishes the core entries unchanged."""

    def entries(self, core_entries, context):
        return core_entries


class _Invalid(Exception):
    pass


def _plain_json(value: Any, depth: int = 0) -> Any:
    """Detach provider output into plain JSON types, or raise ``_Invalid``."""
    if depth > _MAX_DEPTH:
        raise _Invalid("too deep")
    if isinstance(value, Mapping):
        items = list(value.items())
        if not all(type(key) is str for key, _ in items):
            raise _Invalid("non-string key")
        return {key: _plain_json(item, depth + 1) for key, item in items}
    if isinstance(value, (list, tuple)):
        return [_plain_json(item, depth + 1) for item in value]
    # Exact types: a subclass could override the methods the checks call
    # while json.dumps writes its real content.
    if type(value) is float and not math.isfinite(value):
        raise _Invalid("non-finite number")
    if value is None or type(value) in (str, bool, int, float):
        return value
    raise _Invalid("not JSON")


def _air_urn_equivalent(token: Any, expected: str) -> bool:
    """RFC 8141 equivalence: prefix and publisher fold case, the rest is exact."""
    if not isinstance(token, str) or not is_air_urn(token):
        return False
    publisher, _, tail = token[len(AIR_URN_PREFIX) :].partition(":")
    want_publisher, _, want_tail = expected[len(AIR_URN_PREFIX) :].partition(":")
    return (
        publisher.isascii()
        and publisher.lower() == want_publisher.lower()
        and tail == want_tail
    )


def parse_rfc3339_utc(value: Any) -> Optional[datetime]:
    if not isinstance(value, str) or not _RFC3339_UTC_RE.fullmatch(value):
        return None
    try:
        return datetime.fromisoformat(value)
    except ValueError:
        return None


class _EntryValidator:
    """Applies the seam's checks to one entry; ``check`` raises ``_Invalid``."""

    def __init__(self, settings: DiscoverySettings, skill_urls: frozenset):
        self.publisher_domain = settings.publisher_domain
        self.slug = settings.entry.slug
        self.server_identifier = settings.server_identifier
        base = _ABSOLUTE_HTTP_RE.fullmatch(settings.public_base_url)
        self.base_scheme, self.base_netloc = base.group(1), base.group(2)
        self.skill_urls = skill_urls
        ard = json.loads((SCHEMAS_DIR / ARD_ENTRY_SCHEMA_FILE).read_bytes())
        card = json.loads((SCHEMAS_DIR / SERVER_CARD_SCHEMA_FILE).read_bytes())
        self.entry_schema = Draft202012Validator({**ard, "$ref": "#/$defs/ArdEntry"})
        self.card_schema = Draft202012Validator({**card, "$ref": "#/$defs/ServerCard"})
        # Clients render these as links or images whatever key path they sit
        # on, and the schemas' ``format`` is not enforced, so every string
        # under such a key is held to the URL rule rather than the text rule.
        self.uri_keys = frozenset({"url"} | _uri_keys(ard) | _uri_keys(card))

    def check(self, entry: Dict[str, Any]) -> None:
        if not self.entry_schema.is_valid(entry):
            raise _Invalid("ARD entry schema")
        # Fail closed until core checks trustManifest.identity against the
        # publisher domain (docs/design/ard-discovery.md, task 8). Any casing:
        # the pinned schema names it TrustManifest and allows extra keys.
        if any(
            isinstance(key, str) and key.casefold() == "trustmanifest" for key in entry
        ):
            raise _Invalid("trustManifest")
        if ("url" in entry) == ("data" in entry):
            raise _Invalid("needs exactly one of url and data")
        # The server identifier names the MCP server card; another type
        # under it would replace the card in the manifest.
        if (
            _air_urn_equivalent(entry["identifier"], self.server_identifier)
            and entry["type"] != MCP_SERVER_CARD_MEDIA_TYPE
        ):
            raise _Invalid("server identifier on a non-card entry")
        if not air_urn_in_namespace(
            entry["identifier"], self.publisher_domain, self.slug
        ):
            raise _Invalid("identifier outside the namespace")
        # The schema requires @id to denote the same resource as identifier;
        # only the identifier itself provably does.
        if "@id" in entry and not _air_urn_equivalent(
            entry["@id"], entry["identifier"]
        ):
            raise _Invalid("@id is not the identifier")
        if entry["type"] not in ENTRY_MEDIA_TYPES:
            raise _Invalid("media type")
        if entry["type"] == MCP_SERVER_CARD_MEDIA_TYPE and "data" in entry:
            if not self.card_schema.is_valid(entry["data"]):
                raise _Invalid("server card schema")
        if "updatedAt" in entry and parse_rfc3339_utc(entry["updatedAt"]) is None:
            raise _Invalid("updatedAt")
        metadata = entry.get("metadata")
        if isinstance(metadata, dict) and "mcpServer" in metadata:
            if not _air_urn_equivalent(metadata["mcpServer"], self.server_identifier):
                raise _Invalid("metadata.mcpServer")
        if entry["type"] == MCP_SERVER_CARD_MEDIA_TYPE and "data" in entry:
            # The card schema pins ``$schema`` to the published card schema
            # URI, a fixed foreign origin; only that exact value is exempt.
            entry = {**entry, "data": dict(entry["data"])}
            if entry["data"].pop("$schema", None) != SERVER_CARD_SCHEMA_URI:
                raise _Invalid("server card $schema")
        self._walk(entry, ())

    def _walk(self, value: Any, path: tuple) -> None:
        if isinstance(value, dict):
            for key, item in value.items():
                # Keys are never exempt; the key rules only select how the
                # value under them is checked.
                self._check_text(key)
                if key == "url" and not isinstance(item, str):
                    raise _Invalid("url is not a string")
                self._walk(item, (*path, key))
        elif isinstance(value, list):
            for item in value:
                self._walk(item, (*path, None))
        elif isinstance(value, str) and any(key in self.uri_keys for key in path):
            self._check_url(value)
            if names_foreign_air_urn(value, self.publisher_domain, self.slug):
                raise _Invalid("foreign urn:air in url")
        elif isinstance(value, str) and path not in _OWN_RULE_PATHS:
            self._check_text(value)

    def _check_text(self, text: str) -> None:
        if names_foreign_air_urn(text, self.publisher_domain, self.slug):
            raise _Invalid("foreign urn:air")
        # A client parsing the string as one URL drops TAB, LF and CR and
        # keeps a space in the user info, so the first token's authority may
        # not be the one it resolves. Clients trim more than WHATWG does (JS
        # trim() takes U+00A0 and U+FEFF), so leading blanks are skipped. Only
        # when that authority differs from the first token's is the string
        # one candidate as a whole; otherwise the split below sees it.
        unwrapped = _strip_leading_blank(text.translate(_WHATWG_STRIPPED))
        authority = _scheme_and_authority(unwrapped)
        if authority is not None and (
            not authority.isprintable()
            or any(char.isspace() for char in authority)
            or not _strip_leading_blank(text).startswith(authority)
        ):
            self._check_url(text)
        for token in text.split():
            if is_air_urn(token):
                if not air_urn_in_namespace(token, self.publisher_domain, self.slug):
                    raise _Invalid("urn:air token outside the namespace")
                continue
            match = _URL_CANDIDATE_RE.search(token)
            if match is not None:
                self._check_url(token[match.start() :])

    def _check_url(self, candidate: str) -> None:
        """Own-origin absolute http(s), or a ``skill://`` in this build.

        The authority must be spelled as the base's, so no parser difference
        (backslashes, percent-encoded or non-ASCII hosts, user info, odd
        ports) can resolve it elsewhere.
        """
        if candidate.startswith(_SKILL_URL_PREFIX):
            if candidate not in self.skill_urls:
                raise _Invalid("skill:// not in the build")
            return
        if "\\" in candidate or not candidate.isprintable() or " " in candidate:
            raise _Invalid("url spelling")
        match = _ABSOLUTE_HTTP_RE.match(candidate)
        if match is None or match.group(1) != self.base_scheme:
            raise _Invalid("not an absolute own-scheme URL")
        netloc = match.group(2)
        if not netloc.isascii():
            raise _Invalid("non-ASCII host")
        netloc = netloc.lower()
        own = {
            self.base_netloc,
            f"{self.base_netloc}:{_DEFAULT_PORTS[self.base_scheme]}",
        }
        if ":" in self.base_netloc:
            own = {self.base_netloc}
        if netloc not in own:
            raise _Invalid("foreign origin")


def _scheme_and_authority(text: str) -> Optional[str]:
    """The leading URL candidate's scheme, slashes and authority, if any."""
    match = _URL_CANDIDATE_RE.match(text)
    if match is None:
        return None
    start = match.end()
    while start < len(text) and text[start] in "/\\":
        start += 1
    end = re.search(r"[/\\?#]|$", text[start:]).start() + start
    return text[:end]


def _strip_leading_blank(text: str) -> str:
    for index, char in enumerate(text):
        if char.isprintable() and not char.isspace():
            return text[index:]
    return ""


def _identifier_for_log(entry: Any) -> str:
    # Runs inside the drop handler: a provider object whose get, slicing or
    # repr raises must not escape it and fail startup.
    try:
        identifier = entry.get("identifier") if isinstance(entry, Mapping) else None
        return repr(identifier[:200]) if isinstance(identifier, str) else "<none>"
    except Exception:
        return "<unreadable>"


def _serialised_size(entries: List[Dict[str, Any]]) -> int:
    return len(
        json.dumps(
            {"entries": entries}, ensure_ascii=False, separators=(",", ":")
        ).encode("utf-8")
    )


def apply_discovery_provider(
    provider: Optional[DiscoveryProvider],
    core_entries: List[Dict[str, Any]],
    settings: DiscoverySettings,
    *,
    schema_revision: int = 0,
) -> List[Dict[str, Any]]:
    """The manifest entries: the core entries in ``listed``, checked output in ``public``.

    ``listed`` never calls the provider. In ``public`` every returned entry is
    validated and dropped on failure; the core server entry is restored when
    no valid entry carries its identifier or the provider's one alone breaks
    the size limits, which then drop entries from the end, never the server
    entry.
    """
    if settings.mode != "public":
        return core_entries
    provider = provider if provider is not None else DefaultDiscoveryProvider()
    context = DiscoveryContext(
        settings=settings.model_copy(deep=True),
        mode=settings.mode,
        schema_revision=schema_revision,
    )
    try:
        returned = provider.entries(copy.deepcopy(core_entries), context)
        if isinstance(returned, (str, bytes, Mapping)):
            raise TypeError("a provider returns a sequence of entries")
        returned = list(returned)
    except Exception:
        logger.warning(
            "Discovery provider failed; publishing core entries", exc_info=True
        )
        return core_entries

    skill_urls = _skill_urls(core_entries)
    kept = _valid_entries(returned, settings, skill_urls, "Discovery provider entry")

    server_identifier = settings.server_identifier
    core_server = next(e for e in core_entries if e["identifier"] == server_identifier)
    server_index = next(
        (
            index
            for index, entry in enumerate(kept)
            if _air_urn_equivalent(entry["identifier"], server_identifier)
        ),
        None,
    )
    if server_index is None:
        kept.insert(0, copy.deepcopy(core_server))
    elif _serialised_size([kept[server_index]]) > MAX_MANIFEST_BYTES:
        # Checked alone first, so the size loop never drops valid entries
        # that would fit beside the core server entry.
        logger.warning("Discovery provider server entry exceeds the size limits")
        kept[server_index] = copy.deepcopy(core_server)
    _fit_size_limits(kept, server_identifier)
    return kept


def checked_core_entries(
    server_entry: Dict[str, Any],
    skill_entries: Sequence[Mapping[str, Any]],
    settings: DiscoverySettings,
) -> List[Dict[str, Any]]:
    """The server entry and the skill entries that pass the provider checks.

    Skill text comes from the graph, so core holds its own skill entries to
    the rules it applies to provider output; an entry that fails is dropped
    whole, and the size limits drop skill entries from the end.
    """
    candidates: Sequence[Any] = skill_entries
    while True:
        # A description may name only the skill:// URI of a published skill,
        # so the checks rerun on the survivors until no entry drops.
        skill_urls = _skill_urls(candidates)
        kept = [
            server_entry,
            *_valid_entries(candidates, settings, skill_urls, "Discovery skill entry"),
        ]
        _fit_size_limits(kept, settings.server_identifier)
        if _skill_urls(kept) == skill_urls:
            return kept
        candidates = kept[1:]


def _skill_urls(entries: Sequence[Any]) -> frozenset:
    return frozenset(
        entry["url"]
        for entry in entries
        if isinstance(entry, Mapping)
        and isinstance(entry.get("url"), str)
        and entry["url"].startswith(_SKILL_URL_PREFIX)
    )


def _valid_entries(
    raw_entries: Sequence[Any],
    settings: DiscoverySettings,
    skill_urls: frozenset,
    label: str,
) -> List[Dict[str, Any]]:
    """Detached copies of the entries that pass every check, first one per identifier."""
    validator = _EntryValidator(settings, skill_urls)
    kept: List[Dict[str, Any]] = []
    seen = set()
    for raw in raw_entries:
        try:
            if not isinstance(raw, Mapping):
                raise _Invalid("not a mapping")
            entry = _plain_json(raw)
            validator.check(entry)
            # Also refuses what json.dumps cannot write, such as an int past
            # the interpreter's digit limit.
            _serialised_size([entry])
            # RFC 8141 equivalence: the checked prefix folds, the rest is exact.
            prefix = len(AIR_URN_PREFIX) + len(settings.publisher_domain) + 1
            identifier = entry["identifier"]
            key = identifier[:prefix].lower() + identifier[prefix:]
            if key in seen:
                raise _Invalid("duplicate identifier")
            seen.add(key)
        except Exception:
            # Includes a provider Mapping or list whose methods raise.
            logger.warning("%s dropped: %s", label, _identifier_for_log(raw))
            continue
        kept.append(entry)
    return kept


def _fit_size_limits(kept: List[Dict[str, Any]], server_identifier: str) -> None:
    """Drop entries from the end, never the server entry, until the limits hold."""
    while len(kept) > MAX_ENTRIES or _serialised_size(kept) > MAX_MANIFEST_BYTES:
        for index in range(len(kept) - 1, -1, -1):
            if not _air_urn_equivalent(kept[index]["identifier"], server_identifier):
                logger.warning(
                    "Discovery entry dropped by the size limits: %s",
                    _identifier_for_log(kept[index]),
                )
                del kept[index]
                break
        else:
            break
