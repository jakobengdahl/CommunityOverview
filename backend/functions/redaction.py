"""Removes credentials from what a function leaves in its run record (§11).

A function is not given credentials, but one that runs below ``full`` isolation
can read the host's, and any function can be sent some in its input. Matching is
by value and by shape, so an encoded or split secret passes.

The function chooses the text, so every pattern here must take linear time.
"""

import json
import os
import re
from urllib.parse import quote, quote_plus, unquote

REDACTED = "[redacted]"
# Shorter values would blank out ordinary words.
MIN_SECRET_CHARS = 8
# The shortest start of a secret removed where text was cut off.
MIN_CUT_CHARS = 4

_SECRET_NAME = re.compile(
    r"(?:KEY|TOKEN|SECRET|PASSWORD|PASSWD|CREDENTIAL|DSN|(?:^|_)PASS|(?:^|_)PAT)S?(?:_|$)",
    re.IGNORECASE,
)
# The password of a URL, and of a libpq or similar connection string.
_URL_PASSWORD = re.compile(r"://[^:/@\s]*:([^\s/]*)@")
_FIELD_PASSWORD = re.compile(r"password\s*=\s*'?([^\s;&']+)", re.IGNORECASE)

# A token starts after a character it cannot hold, so that each stretch of text is
# scanned once, or after an escape in quoted text.
_START = r"(?:(?<![A-Za-z0-9_-])|(?<=\\[nrt]))"
# Credentials recognizable by shape; the named groups stay.
_SHAPES = re.compile(
    r"-----BEGIN [A-Z ]{0,40}PRIVATE KEY(?: BLOCK)?-----[\s\S]*?"
    r"(?:-----END [A-Z ]{0,40}PRIVATE KEY(?: BLOCK)?-----|\Z)"
    rf"|{_START}(?:gh[pousr]_[A-Za-z0-9]{{20,}}|github_pat_[A-Za-z0-9_]{{20,}}"
    r"|sk-[A-Za-z0-9_-]{16,}|xox[a-z]-[A-Za-z0-9-]{10,}"
    r"|A(?:KIA|SIA)[A-Z0-9]{16}|AIza[A-Za-z0-9_-]{30,}"
    r"|eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}(?:\.[A-Za-z0-9_-]*)?)"
    r"|(?P<header>(?i:authorization)[\"']?\s{0,3}[:=]\s{0,3}[\"']?[A-Za-z]{1,20}\s{1,3})"
    r"[^\s\"']+"
    # Without the header, a digit or padding tells a value from an ordinary word.
    rf"|(?P<scheme>{_START}(?i:bearer|basic)\s{{1,3}})"
    r"(?=[A-Za-z._~+/-]*[0-9=])[A-Za-z0-9._~+/=-]{8,}"
    r"|(?P<url>[A-Za-z0-9+.]://)[^\s/@\"'?#]{1,512}@"
)
_JSON_SCALAR = re.compile(r'"[^"\\]*(?:\\.[^"\\]*)*"|-?[0-9][0-9.eE+-]*')


def host_secrets(environ=None):
    """The credentials in the host's environment, longest first."""
    found = set()
    for name, value in (os.environ if environ is None else environ).items():
        if _SECRET_NAME.search(name):
            found.add(value.strip())
        for password in _URL_PASSWORD.findall(value):
            found |= {password, unquote(password)}
        found.update(_FIELD_PASSWORD.findall(value))
    found = {value for value in found if len(value) >= MIN_SECRET_CHARS}
    for value in tuple(found):  # As written in JSON and in a URL.
        found |= {json.dumps(value, ensure_ascii=ascii)[1:-1] for ascii in (0, 1)}
        found |= {
            encode(value, safe=safe, errors="surrogateescape")
            for encode in (quote, quote_plus)
            for safe in ("", "/")
        }
    return sorted(found, key=len, reverse=True)


class Redactor:
    def __init__(self, secrets):
        self._secrets = secrets
        # A pattern that never matches, when there is nothing to look for.
        self._values = re.compile("|".join(map(re.escape, secrets)) or r"(?!)")

    def text(self, text, *, cut=False):
        """``text`` without credentials; ``cut`` when its end was cut off, which
        can leave the start of one there."""
        known = self._cut_secret(text) if cut else self._values.sub(REDACTED, text)
        return _SHAPES.sub(
            lambda match: (
                (match["header"] or match["scheme"] or match["url"] or "")
                + REDACTED
                + ("@" if match["url"] else "")
            ),
            known,
        )

    def value(self, value):
        """JSON output without the host's credentials.

        Shapes are left alone: output is data, which may hold such text by right.
        """
        text = json.dumps(value, ensure_ascii=False)
        if not self._values.search(text):
            return value
        # By scalar and not by walking the value, which may be nested deeply.
        return json.loads(_JSON_SCALAR.sub(self._scalar, text))

    def _scalar(self, match):
        scalar = match[0]
        text = json.loads(scalar) if scalar[0] == '"' else scalar
        redacted = self._values.sub(REDACTED, text)
        return scalar if redacted == text else json.dumps(redacted)

    def _cut_secret(self, text):
        text = text.rstrip("\ufffd")
        end = len(text)
        start = min(
            (
                end - size
                for secret in self._secrets
                for size in range(MIN_CUT_CHARS, min(len(secret), end + 1))
                if text.endswith(secret[:size])
            ),
            default=end,
        )
        for match in self._values.finditer(text):
            if match.start() < start < match.end():
                start = match.start()
        tail = REDACTED if start < end else ""
        return self._values.sub(REDACTED, text[:start]) + tail
