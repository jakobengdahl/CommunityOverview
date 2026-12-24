"""Removes credentials from what a function leaves in its run record (§11).

A function is not given credentials, but one that runs below ``full`` isolation
can read the host's, and any function can be sent some in its input. Matching is
by value and by shape, so an encoded or split secret passes.
"""

import json
import os
import re
from urllib.parse import quote, unquote, urlsplit

REDACTED = "[redacted]"
# Shorter values would blank out ordinary words.
MIN_SECRET_CHARS = 8

_SECRET_NAME = re.compile(
    r"(?:KEY|TOKEN|SECRET|PASSWORD|PASSWD|PASS|PAT|CREDENTIALS?|DSN)(?:_\w+)?$",
    re.IGNORECASE,
)
# Credentials recognizable by shape; a group named ``keep`` stays.
_SHAPES = re.compile(
    r"-----BEGIN [A-Z ]*PRIVATE KEY-----[\s\S]*?(?:-----END [A-Z ]*PRIVATE KEY-----|\Z)"
    r"|\bgh[pousr]_[A-Za-z0-9]{20,}|\bgithub_pat_\w{20,}"
    r"|\bsk-[A-Za-z0-9_-]{16,}|\bxox[a-z]-[A-Za-z0-9-]{10,}"
    r"|\bA(?:KIA|SIA)[A-Z0-9]{16}\b|\bAIza[A-Za-z0-9_-]{30,}"
    r"|\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]*"
    r"|(?P<scheme>\b(?:Bearer|Basic)\s+)[A-Za-z0-9._~+/=-]{8,}"
    r"|(?P<url>\b[a-z][a-z0-9+.-]{0,30}://)[^\s/@\"']{1,512}@",
    re.IGNORECASE,
)


def host_secrets(environ=None):
    """The credentials in the host's environment, longest first."""
    found = set()
    for name, value in (os.environ if environ is None else environ).items():
        if _SECRET_NAME.search(name):
            found.add(value.strip())
        try:
            password = urlsplit(value).password if "@" in value else None
        except ValueError:
            password = None
        if password:
            found |= {password, unquote(password)}
    found = {value for value in found if len(value) >= MIN_SECRET_CHARS}
    # As they look inside a JSON string and a URL.
    found |= {json.dumps(value)[1:-1] for value in found}
    found |= {quote(value, safe="") for value in found}
    return sorted(found, key=len, reverse=True)


class Redactor:
    def __init__(self, secrets):
        self._secrets = secrets
        self._values = (
            re.compile("|".join(re.escape(value) for value in secrets))
            if secrets
            else None
        )

    def text(self, text, *, cut=False):
        """``text`` without credentials; ``cut`` when its end was cut off, which
        can leave the start of one there."""
        text = self._known(text)
        if cut:
            text = text.rstrip("\ufffd")
            tail = max(
                (
                    size
                    for value in self._secrets
                    for size in range(4, len(value))
                    if text.endswith(value[:size])
                ),
                default=0,
            )
            if tail:
                text = text[:-tail] + REDACTED
        return _SHAPES.sub(
            lambda match: (
                (match["scheme"] or match["url"] or "")
                + REDACTED
                + ("@" if match["url"] else "")
            ),
            text,
        )

    def value(self, value):
        """JSON output without the host's credentials.

        Shapes are left alone: output is data, which may hold such text by right.
        """
        found = self._values and self._values.search(
            json.dumps(value, ensure_ascii=False)
        )
        return self._replace(value) if found else value

    def _replace(self, value):
        if isinstance(value, str):
            return self._known(value)
        if isinstance(value, dict):
            return {
                self._known(key): self._replace(item) for key, item in value.items()
            }
        if isinstance(value, list):
            return [self._replace(item) for item in value]
        return value

    def _known(self, text):
        return self._values.sub(REDACTED, text) if self._values else text
