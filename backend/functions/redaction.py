"""Removes credentials from what a function leaves in its run record (§11).

A function is not given credentials, but one that runs below ``full`` isolation
can read the host's, and any function can be sent some in its input. Matching is
by value and by shape, so an encoded or split secret passes.

The function chooses the text, so every pattern here must take linear time.
"""

import json
import os
import re
from functools import lru_cache
from urllib.parse import unquote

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
_URL_PASSWORD = re.compile(r"://[^:/\s]*:([^\s/]*)@")
_FIELD_PASSWORD = re.compile(
    r"password\s*=\s*(?:'([^'\\]*(?:\\.[^'\\]*)*)'|((?:\\.|[^\s\\])+))",
    re.IGNORECASE,
)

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
    # A digit or padding tells a value from ordinary words, or nothing after it.
    r"|(?P<header>(?i:authorization)[\"']?[ \t]{0,3}[:=][ \t]{0,3})"
    r"(?=[^\r\n0-9=]{0,512}[0-9=]"
    r"|[\"']?(?i:bearer|basic) \S{8,}[ \t]*(?:[\r\n]|\Z))"
    r"(?:(?!-----BEGIN [A-Z ]{0,40}PRIVATE KEY)[^\r\n])+"
    rf"|(?P<scheme>{_START}(?i:bearer|basic)\s{{1,3}})"
    r"(?=[A-Za-z._~+/-]*[0-9=])[A-Za-z0-9._~+/=-]{8,}"
    # A password, or a user name too long to be one.
    r"|(?P<url>[A-Za-z0-9+.]://)"
    r"(?:[^\s/\"'?#:]*:[^\s/\"'?#]*|[^\s/@\"'?#:]{16,})@"
)
_JSON_SCALAR = re.compile(r'"[^"\\]*(?:\\.[^"\\]*)*"|-?[0-9][0-9.eE+-]*')


def host_secrets(environ=None):
    """The credentials in the host's environment, longest first."""
    found = set()
    for name, value in (os.environ if environ is None else environ).items():
        if _SECRET_NAME.search(name):
            found.add(value.strip())
        for password in _URL_PASSWORD.findall(value):
            # Another "@" may be part of it, or come later in the value.
            first = password.split("@")[0]
            found |= {password, unquote(password), first, unquote(first)}
        for fields in _FIELD_PASSWORD.findall(value):
            password = "".join(fields)
            # A separator may be part of it, or end it.
            first = re.split("[&;,]", password)[0]
            found |= {
                password,
                re.sub(r"\\(.)", r"\1", password),
                first,
                unquote(first),
            }
    found = {value for value in found if len(value) >= MIN_SECRET_CHARS}
    return sorted(found, key=len, reverse=True)


@lru_cache(maxsize=4096)
def _written(char):
    """The ways ``char`` is written in plain text, JSON and a URL, longest first."""
    if char.isascii() and (char.isalnum() or char in "-._~"):
        return (char,)
    escaped = "".join(f"%{byte:02X}" for byte in char.encode(errors="surrogateescape"))
    ways = {char, json.dumps(char)[1:-1], escaped, escaped.lower()}
    if char == " ":
        ways.add("+")
    return tuple(sorted(ways, key=len, reverse=True))


def _ways(char):
    return "(?:" + "|".join(map(re.escape, _written(char))) + ")"


def _backslashes(run):
    """A run of backslashes, and a quote after it, as one piece.

    A backslash is written as one or two, and an escaped quote starts with one, so
    a piece per character would match the same text in exponentially many ways.
    A run is written either with backslashes or percent-encoded throughout.
    """
    count = run.count("\\")
    encoded = f"(?:%5[Cc]){{{count}}}"
    if not run.endswith('"'):
        return rf"(?:\\{{{count},{2 * count}}}|{encoded})"
    quote = _ways('"')
    return (
        rf'(?:\\{{{count},{2 * count + 1}}}"|\\{{{count},{2 * count}}}%22'
        rf"|{encoded}{quote})"
    )


def _pattern(secret):
    return "".join(
        _backslashes(piece) if piece[0] == "\\" else _ways(piece)
        for piece in re.findall(r'\\+"?|[\s\S]', secret)
    )


class Redactor:
    def __init__(self, secrets):
        self._secrets = secrets
        # A pattern that never matches, when there is nothing to look for.
        self._values = re.compile("|".join(map(_pattern, secrets)) or r"(?!)")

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
        if not self._secrets:
            return value
        # By scalar and not by walking the value, which may be nested deeply.
        text = json.dumps(value, ensure_ascii=False)
        redacted = _JSON_SCALAR.sub(self._scalar, text)
        return value if redacted == text else json.loads(redacted)

    def _scalar(self, match):
        scalar = match[0]
        text = json.loads(scalar) if scalar[0] == '"' else scalar
        redacted = self._values.sub(REDACTED, text)
        return scalar if redacted == text else json.dumps(redacted)

    def _cut_secret(self, text):
        whole = text
        # The cut may have split a character.
        text = text.rstrip("\ufffd")
        end = len(text)
        start = min(
            (self._cut_start(text, secret) for secret in self._secrets), default=end
        )
        for match in self._values.finditer(text):
            if match.start() < start < match.end():
                start = match.start()
        if start == end:
            return self._values.sub(REDACTED, whole)
        return self._values.sub(REDACTED, text[:start]) + REDACTED

    @staticmethod
    def _cut_start(text, secret):
        """Where the start of ``secret`` that ends ``text`` begins, or its end."""
        end = len(text)
        first = re.compile(_pattern(secret[0]))
        longest = sum(len(_written(char)[0]) for char in secret)
        for match in first.finditer(text, max(0, end - longest)):
            if end - match.start() < MIN_CUT_CHARS:
                break
            reached = {match.start()}
            for char in secret:
                reached = {
                    at + len(way)
                    for at in reached
                    for way in _written(char)
                    if text.startswith(way, at) or way.startswith(text[at:end])
                }
                if not reached or max(reached) >= end:
                    break
            if reached and max(reached) >= end:
                return match.start()
        return end
