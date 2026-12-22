"""Process-local, single-use chat confirmations (ADR 0010 §5).

Two reasons record a pending action: a write after file content entered the
turn (ADR 0010 §5), and a call that would clear or replace a view that has
content, which the user confirms before the view changes.
"""

from collections import OrderedDict
from copy import deepcopy
import secrets
import threading
import time

from backend.agents.governance.gate import (
    ATTACHMENT_TAINT_PERMITTED_TOOLS as ATTACHMENT_TAINT_PERMITTED_TOOLS,
)
from backend.llm.llm_providers import positive_int_setting
from backend.runtime.authorization import build_graph_authorization_context


def request_actor():
    actor = build_graph_authorization_context(action="read", target="chat").actor
    return {"type": actor["actor_type"], "id": actor["actor_id"]}


REASON_ATTACHMENT = "attachment"
REASON_VIEW_REPLACE = "view_replace"
VIEW_CONFIRMATION_REQUIRED = "view_confirmation_required"

_NOTICES = {
    REASON_ATTACHMENT: "File content was in this turn.",
    REASON_VIEW_REPLACE: "This replaces everything in the view.",
}


def refusal(code):
    return {
        "error_code": code,
        "error": {
            "confirmation_required": "File content was in this turn. Confirm this action to run it.",
            VIEW_CONFIRMATION_REQUIRED: (
                "Not run: it would clear or replace everything in the user's "
                "view. The app shows the user a Confirm button for this call."
            ),
            "confirmation_unknown": "Send the request again.",
            "access_denied": "Confirmation access denied.",
        }[code],
    }


def confirmation_outcome(result):
    """The confirm route's response: an explicit outcome over the raw result.

    Tools report a refused write as success: false with the reason in message
    (add_nodes validation) or in error, so success is not implied by a result.
    """
    raw = result if isinstance(result, dict) else {}
    failed = raw.get("success") is False or bool(raw.get("error"))
    texts = (raw.get("error"), raw.get("message")) if failed else (raw.get("message"),)
    response = {
        "outcome": "failed" if failed else "ok",
        "message": next((t for t in texts if isinstance(t, str) and t), None),
        "result": result,
    }
    if raw.get("error_code"):
        response["error_code"] = raw["error_code"]
    return response


class PendingActions:
    def __init__(self):
        self._entries = OrderedDict()
        self._lock = threading.Lock()

    def add(self, name, arguments, context, reason=REASON_ATTACHMENT):
        token = secrets.token_urlsafe(32)
        ttl = positive_int_setting("ATTACHMENT_CONFIRMATION_TTL_SECONDS", 600)
        with self._lock:
            now = time.monotonic()
            self._entries = OrderedDict(
                (key, entry) for key, entry in self._entries.items() if entry[0] > now
            )
            self._entries[token] = (
                now + ttl,
                name,
                deepcopy(arguments),
                context,
                reason,
            )
            maximum = positive_int_setting("ATTACHMENT_PENDING_ACTIONS_MAX", 1000)
            while len(self._entries) > maximum:
                self._entries.popitem(last=False)
        return {
            "token": token,
            "tool": name,
            "conversation_id": context.get("conversation_id") if context else None,
            "arguments": deepcopy(arguments),
            "reason": reason,
            "notice": _NOTICES[reason],
            # Lets a client restoring the card later show it expired.
            "expires_in": ttl,
        }

    def peek(self, token):
        with self._lock:
            entry = self._entries.get(token)
        return entry if entry and entry[0] > time.monotonic() else None

    def take(self, token):
        with self._lock:
            entry = self._entries.pop(token, None)
        return entry if entry and entry[0] > time.monotonic() else None


pending_actions = PendingActions()
