"""ARD discovery configuration: model, loader and startup validation.

``discovery_config.json`` sits in the profile directory, next to the selected
``schema_config.json`` (``SCHEMA_FILE`` or the tenant directory). A missing
file means ``mode: off``; any invalid file, value or auth combination raises
``DiscoveryConfigError`` so the app refuses to start rather than downgrade.
See docs/design/ard-discovery.md (Configuration, Validation matrix).
"""

from __future__ import annotations

import json
import re
import unicodedata
from dataclasses import dataclass
from pathlib import Path
from typing import Any, List, Literal, Optional
from urllib.parse import urlsplit

import idna
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StrictInt,
    ValidationError,
    field_validator,
    model_validator,
)

from backend.config.config_loader import DEFAULT_CONFIG_PATH
from backend.runtime.config_context import resolve_schema_config_path_info
from backend.skills.loader import _INJECTION_RE

DISCOVERY_CONFIG_FILENAME = "discovery_config.json"

# Pinned published schemas, vendored byte-exact under discovery_schemas/ and
# fetched on 2026-11-30. The sha256 values let tests detect a changed copy.
SCHEMAS_DIR = Path(__file__).resolve().parent / "discovery_schemas"
ARD_ENTRY_SCHEMA_FILE = "ard-entry.schema.json"
ARD_ENTRY_SCHEMA_SOURCE = (
    "https://github.com/ards-project/ard-spec/blob/"
    "41c8712de45185e501b1828d0de90ba1e4514759/spec/schemas/ard-entry.schema.json"
)
ARD_ENTRY_SCHEMA_SHA256 = (
    "b97545500e1d4f2771ac71e7d00b5065d66b552e688c68788fac8bb1692f4109"
)
SERVER_CARD_SCHEMA_FILE = "mcp-server-card.schema.json"
SERVER_CARD_SCHEMA_SOURCE = (
    "https://github.com/modelcontextprotocol/ext-server-card/blob/"
    "28db12c9b4a379489d46e49bf1bd4a991f05c9b7/schema.json"
)
SERVER_CARD_SCHEMA_SHA256 = (
    "8d17e2236f975a55d06ec2e6ff38f888fe656d51550e0ee4714ead8c3f610128"
)
# ServerCard.$schema must equal this URI (pattern in the pinned schema).
SERVER_CARD_SCHEMA_URI = (
    "https://static.modelcontextprotocol.io/schemas/v1/server-card.schema.json"
)
MCP_SERVER_CARD_MEDIA_TYPE = "application/mcp-server-card+json"
AGENT_SKILLS_MD_MEDIA_TYPE = "application/agent-skills+md"
AGENT_SKILLS_JSON_MEDIA_TYPE = "application/agent-skills+json"

AIR_URN_PREFIX = "urn:air:"
# Limits of the inline server card (pinned schema): ``name`` is
# ``<publisher_domain>/<slug>``, ``description`` is ``entry.description``.
SERVER_CARD_NAME_MAX_LENGTH = 200
SERVER_CARD_DESCRIPTION_MAX_LENGTH = 100

_SLUG_RE = re.compile(r"^[a-z0-9]+(-[a-z0-9]+)*$")
_DNS_LABEL_RE = re.compile(r"^[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?$")
# A last label the WHATWG host parser reads as an IPv4 number (decimal, octal
# or 0x-hex), which turns the whole host into an IPv4 address.
_WHATWG_NUMERIC_LABEL_RE = re.compile(r"[0-9]+|0x[0-9a-f]*")
_AIR_URN_TAIL_RE = re.compile(r"[A-Za-z0-9._:-]+")
# Every urn:air: occurrence, wherever it starts (also inside punctuation or
# another word), with the URN characters that follow it. The lookahead makes
# matches overlap, so one URN cannot swallow the next.
_AIR_URN_ANYWHERE_RE = re.compile(
    r"(?=(urn:air:[A-Za-z0-9._:-]*))", re.IGNORECASE | re.ASCII
)
# Entry text: letters, numbers, punctuation, symbols, combining marks and
# U+0020 as the only whitespace.
_TEXT_CATEGORIES = ("L", "N", "P", "S", "Mn", "Mc")
# Unicode Default_Ignorable_Code_Point (absent from unicodedata), refused even
# where the category is allowed: variation selectors and Hangul fillers render
# invisibly and can carry a payload aimed at agents.
_DEFAULT_IGNORABLE_RE = re.compile(
    "[\u00ad\u034f\u061c\u115f\u1160\u17b4\u17b5\u180b-\u180f\u200b-\u200f"
    "\u202a-\u202e\u2060-\u206f\u3164\ufe00-\ufe0f\ufeff\uffa0\ufff0-\ufff8"
    "\U0001bca0-\U0001bca3\U0001d173-\U0001d17a\U000e0000-\U000e0fff]"
)
# The whole raw public_base_url: lower-case scheme, LDH host, optional port
# without leading zeros, so port 0 (``:0``, ``:00``) never matches.
_BASE_URL_RE = re.compile(r"https?://[a-z0-9-]+(\.[a-z0-9-]+)*(:[1-9][0-9]{0,4})?")


class DiscoveryConfigError(ValueError):
    """Discovery configuration that must stop the app from starting.

    ``rule`` names the failed rule; ``fields`` the offending config keys.
    """

    def __init__(self, message: str, *, rule: str, fields: tuple = ()):
        super().__init__(message)
        self.rule = rule
        self.fields = fields


def is_air_urn(token: str) -> bool:
    """True when ``token`` starts with ``urn:air:`` in any ASCII casing.

    RFC 8141: the ``urn`` scheme and the ``air`` NID are case-insensitive.
    Only ASCII folds, so a Unicode look-alike is not an ``urn:air`` token.
    """
    head = token[: len(AIR_URN_PREFIX)]
    return head.isascii() and head.lower() == AIR_URN_PREFIX


def air_urn_in_namespace(token: str, publisher_domain: str, slug: str) -> bool:
    """True when ``token`` is ``urn:air:<publisher_domain>:<slug>:<rest>``.

    The prefix and publisher compare ASCII case-insensitively; the slug and
    the rest compare exactly, as RFC 8141 leaves the namespace-specific string.
    """
    if not is_air_urn(token):
        return False
    publisher, sep, tail = token[len(AIR_URN_PREFIX) :].partition(":")
    if not sep or not publisher.isascii():
        return False
    if publisher.lower() != publisher_domain.lower():
        return False
    name, sep, rest = tail.partition(":")
    return sep == ":" and name == slug and _AIR_URN_TAIL_RE.fullmatch(rest) is not None


def names_foreign_air_urn(text: str, publisher_domain: str, slug: str) -> bool:
    """True when any ``urn:air:`` occurrence in ``text`` is outside the namespace.

    Occurrences are found anywhere, in any casing, after NFKC, which folds
    compatibility look-alikes (fullwidth ``ｕｒｎ：ａｉｒ：``) that a consumer
    may normalise into an urn:air token.
    """
    normalized = unicodedata.normalize("NFKC", text)
    return any(
        not air_urn_in_namespace(match.group(1), publisher_domain, slug)
        for match in _AIR_URN_ANYWHERE_RE.finditer(normalized)
    )


def _is_valid_a_label(label: str) -> bool:
    """True when ``label`` is an NR-LDH label or a valid IDNA 2008 A-label.

    RFC 5890: "--" in positions 3-4 makes a reserved (R-LDH) label, of which
    only valid ``xn--`` A-labels are allowed. IDNA 2008 via ``idna``: the
    stdlib codec is IDNA 2003, whose nameprep refuses valid A-labels such as
    ``xn--fa-hia`` (``faß``).
    """
    if label[2:4] != "--":
        return True
    if not label.startswith("xn--"):
        return False
    try:
        return idna.encode(idna.decode(label)) == label.encode()
    except (idna.IDNAError, UnicodeError):
        return False


def _is_fqdn(value: str) -> bool:
    if value == "localhost":
        return True
    labels = value.split(".")
    if len(value) > 253 or len(labels) < 2:
        return False
    if not all(
        _DNS_LABEL_RE.fullmatch(label) and _is_valid_a_label(label) for label in labels
    ):
        return False
    return _WHATWG_NUMERIC_LABEL_RE.fullmatch(labels[-1]) is None


def _check_plain_text(value: str) -> str:
    """Reject, never clean, text the skills sanitiser would alter."""
    if not value.strip():
        raise ValueError("must not be blank")
    if value != value.strip():
        raise ValueError("must not have leading or trailing whitespace")
    if _DEFAULT_IGNORABLE_RE.search(value) or not all(
        ch == " " or unicodedata.category(ch).startswith(_TEXT_CATEGORIES)
        for ch in value
    ):
        raise ValueError("contains a character outside the plain-text allowlist")
    if _INJECTION_RE.search(value):
        raise ValueError("matches a prompt-injection pattern")
    # Plain text per the spec; registries may render it as HTML.
    if "<" in value or ">" in value:
        raise ValueError("must not contain < or >")
    return value


class DiscoveryEntryConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    slug: str = Field(max_length=63)
    display_name: str = Field(min_length=1, max_length=100)
    description: str = Field(
        min_length=1, max_length=SERVER_CARD_DESCRIPTION_MAX_LENGTH
    )
    representative_queries: List[str] = Field(min_length=2, max_length=5)
    tags: List[str] = Field(default_factory=list, max_length=10)

    @field_validator("slug")
    @classmethod
    def _slug_pattern(cls, value: str) -> str:
        if not _SLUG_RE.fullmatch(value):
            raise ValueError("must match ^[a-z0-9]+(-[a-z0-9]+)*$")
        return value

    @field_validator("display_name", "description")
    @classmethod
    def _text(cls, value: str) -> str:
        return _check_plain_text(value)

    @field_validator("representative_queries")
    @classmethod
    def _queries(cls, value: List[str]) -> List[str]:
        for query in value:
            if not 1 <= len(query) <= 200:
                raise ValueError("each query must be 1-200 characters")
            _check_plain_text(query)
        return value

    @field_validator("tags")
    @classmethod
    def _tags(cls, value: List[str]) -> List[str]:
        for tag in value:
            if len(tag) > 40 or not _SLUG_RE.fullmatch(tag):
                raise ValueError("each tag must match the slug pattern, max 40")
        return value

    def texts(self) -> List[str]:
        return [
            self.display_name,
            self.description,
            *self.representative_queries,
            *self.tags,
        ]


class DiscoverySettings(BaseModel):
    model_config = ConfigDict(extra="forbid")

    mode: Literal["off", "listed", "public"] = "off"
    mcp_front: Optional[Literal["direct", "oauth_gateway"]] = None
    public_base_url: Optional[str] = None
    publisher_domain: Optional[str] = None
    entry: Optional[DiscoveryEntryConfig] = None
    cache_max_age_seconds: StrictInt = Field(default=300, ge=0, le=86400)

    @field_validator("public_base_url")
    @classmethod
    def _base_url(cls, value: Optional[str]) -> Optional[str]:
        """Accept only ``http[s]://<host>[:<port>]`` as the full raw string.

        The value is returned verbatim into card URLs, whose pinned pattern is
        ``^https?://``, so it is matched against an ASCII allowlist before
        ``urlsplit``, which silently strips leading C0 controls and spaces: a
        lower-case scheme, a host of lower-case LDH labels and an optional
        port 1-65535 without leading zeros, with no path, query, fragment, user info, whitespace or
        control character.
        """
        if value is None:
            return value
        if _BASE_URL_RE.fullmatch(value) is None:
            raise ValueError(
                "must be a lower-case http(s) origin: scheme, DNS host and optional port"
            )
        try:
            parts = urlsplit(value)
            parts.port  # noqa: B018 - raises on a malformed port
        except ValueError:
            raise ValueError("is not a valid URL") from None
        host = parts.hostname or ""
        if parts.scheme == "http" and host != "localhost":
            raise ValueError("may use http only for localhost")
        if not _is_fqdn(host):
            raise ValueError("host must be a DNS name (IDNA A-labels)")
        return value

    @field_validator("publisher_domain")
    @classmethod
    def _publisher(cls, value: Optional[str]) -> Optional[str]:
        if value is not None and not _is_fqdn(value):
            raise ValueError("must be a lower-case FQDN (IDNA A-labels, no port)")
        return value

    @model_validator(mode="after")
    def _required_unless_off(self) -> "DiscoverySettings":
        if self.mode == "off":
            return self
        missing = [
            key
            for key in ("mcp_front", "public_base_url", "publisher_domain", "entry")
            if getattr(self, key) is None
        ]
        if missing:
            raise ValueError(f"mode {self.mode!r} requires {', '.join(missing)}")
        if urlsplit(self.public_base_url).hostname != self.publisher_domain:
            raise ValueError("publisher_domain must equal the public_base_url host")
        if len(self.server_card_name) > SERVER_CARD_NAME_MAX_LENGTH:
            raise ValueError(
                "publisher_domain and entry.slug together exceed the server card "
                f"name limit of {SERVER_CARD_NAME_MAX_LENGTH} characters"
            )
        for text in self.entry.texts():
            if names_foreign_air_urn(text, self.publisher_domain, self.entry.slug):
                raise ValueError(
                    "entry text names an urn:air identifier outside "
                    "urn:air:<publisher_domain>:<slug>:"
                )
        return self

    @property
    def mcp_url(self) -> str:
        return f"{self.public_base_url}/mcp"

    @property
    def server_card_name(self) -> str:
        return f"{self.publisher_domain}/{self.entry.slug}"

    @property
    def server_identifier(self) -> str:
        return f"{AIR_URN_PREFIX}{self.publisher_domain}:{self.entry.slug}:mcp"

    def skill_identifier(self, skill_name: str) -> str:
        # The pinned ARD schema's identifier pattern allows at most two
        # segments after the publisher, so not the spec's ``:skill:<name>``.
        return (
            f"{AIR_URN_PREFIX}{self.publisher_domain}:{self.entry.slug}:skill."
            f"{skill_name}"
        )


class DiscoveryFileConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    discovery: DiscoverySettings = Field(default_factory=DiscoverySettings)


def resolve_discovery_config_path() -> Path:
    """``discovery_config.json`` in the directory of the selected profile schema.

    A profile is chosen by ``SCHEMA_FILE``; the federation config stays in
    ``config/default`` for every profile, so it cannot locate the profile.
    """
    schema_path = resolve_schema_config_path_info(DEFAULT_CONFIG_PATH)["path"]
    return Path(schema_path).parent / DISCOVERY_CONFIG_FILENAME


def parse_discovery_config(payload: Any) -> DiscoverySettings:
    try:
        return DiscoveryFileConfig.model_validate(payload).discovery
    except ValidationError as exc:
        # Field locations and rule messages only; input values are never echoed.
        errors = exc.errors(include_input=False, include_url=False)
        fields = tuple(".".join(str(part) for part in err["loc"]) for err in errors)
        detail = "; ".join(
            f"{field or 'discovery'}: {err['msg']}"
            for field, err in zip(fields, errors)
        )
        raise DiscoveryConfigError(
            f"Invalid {DISCOVERY_CONFIG_FILENAME}: {detail}",
            rule="config",
            fields=fields,
        ) from None


def load_discovery_config(path: Optional[Path] = None) -> DiscoverySettings:
    """Read the discovery file once; missing means off, invalid raises."""
    path = path if path is not None else resolve_discovery_config_path()
    try:
        with open(path, "r", encoding="utf-8") as handle:
            payload = json.load(handle)
    except FileNotFoundError:
        return DiscoverySettings()
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        raise DiscoveryConfigError(
            f"{DISCOVERY_CONFIG_FILENAME} is unreadable or not valid JSON",
            rule="unreadable",
        ) from None
    return parse_discovery_config(payload)


@dataclass(frozen=True)
class McpAuthFlags:
    """The configured auth flags the validation matrix reads."""

    auth_enabled: bool
    mcp_basic_auth: bool
    mcp_auth_enabled: Optional[bool]
    trust_front_layer_actor: bool


def mcp_open_by_configuration(flags: McpAuthFlags) -> bool:
    """MCP accepts calls without credentials, judged by flags, not by secrets.

    ``AUTH_ENABLED=true`` without a password still counts as protected, so a
    misconfigured instance is never treated as open.
    """
    if flags.mcp_auth_enabled is False:
        return True
    return not flags.auth_enabled and not flags.mcp_basic_auth


def check_discovery_mode(settings: DiscoverySettings, flags: McpAuthFlags) -> List[str]:
    """Apply the validation matrix; return startup warnings or raise."""
    if settings.mode == "off":
        return []
    if settings.mode == "public":
        if settings.mcp_front == "oauth_gateway":
            raise DiscoveryConfigError(
                "discovery.mode 'public' is refused: mcp_front is oauth_gateway, "
                "so MCP requires gateway credentials",
                rule="oauth_gateway",
            )
        if flags.trust_front_layer_actor:
            raise DiscoveryConfigError(
                "discovery.mode 'public' is refused: TRUST_FRONT_LAYER_ACTOR=true "
                "means a front layer authenticates callers",
                rule="trust_front_layer_actor",
            )
        if not mcp_open_by_configuration(flags):
            raise DiscoveryConfigError(
                "discovery.mode 'public' is refused: MCP is not open by "
                "configuration (needs MCP_AUTH_ENABLED=false, or AUTH_ENABLED "
                "and MCP_BASIC_AUTH both false)",
                rule="mcp_not_open",
            )
        return []
    if (
        settings.mcp_front == "direct"
        and not flags.trust_front_layer_actor
        and mcp_open_by_configuration(flags)
    ):
        return [
            "discovery.mode is 'listed' but MCP is open by configuration; "
            "'public' would describe this instance more fully"
        ]
    return []
