# covers: backend/core/session_cleanup.py
"""Empty-session cleanup deletes only sessions that never held content and
went unused for the retention, and concurrent activity keeps a session."""

import asyncio
import time
from datetime import timedelta
from unittest.mock import patch

import pytest

from backend.core.session_cleanup import delete_unused_sessions
from backend.core.session_manager import SessionManager
from backend.core.session_store import (
    InMemorySessionPersistenceBackend,
    Session,
    SessionStore,
)
from backend.core.tests.layer_store_contract import entry
from backend.core.tests.persistence_contract import InMemoryGraphPersistenceBackend
from backend.core.tests.test_postgres_session_store import (  # noqa: F401
    instance,
    schema,
)
from backend.core.tests.test_persistence_contract_postgres import _server_reachable
from backend.core.write_modes import WriteModes

DAY = timedelta(hours=24)
HOUR = 3600


async def _cleanup(manager, hours_from_now):
    """Run one cleanup as the background thread does, ``hours_from_now``."""
    return await asyncio.to_thread(
        delete_unused_sessions,
        manager,
        DAY,
        asyncio.get_running_loop(),
        now=time.time() + hours_from_now * HOUR,
    )


def _iso_in(hours):
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() + hours * HOUR))


def _add_nodes(manager, session, node_ids):
    manager.store.apply_state_op(session, {"op": "nodes_added", "node_ids": node_ids})
    manager.store.persist(session)


@pytest.mark.asyncio
async def test_only_sessions_that_never_held_content_go_once_idle_past_retention():
    graph = InMemoryGraphPersistenceBackend({}, staged=True)
    manager = SessionManager(
        SessionStore(InMemorySessionPersistenceBackend()),
        write_modes=WriteModes(graph),
    )
    empty = manager.create_session()
    filled = manager.create_session()
    _add_nodes(manager, filled, ["a"])
    # Added and removed within one batch, before its single persist.
    emptied = manager.create_session()
    manager.store.apply_state_op(emptied, {"op": "nodes_added", "node_ids": ["a"]})
    manager.store.apply_state_op(emptied, {"op": "nodes_removed", "node_ids": ["a"]})
    manager.store.persist(emptied)
    staging = manager.create_session(write_mode="staged")
    graph.stage(
        staging.id, entries=[entry("node", "n", "create", session_id=staging.id)]
    )
    older = Session(id="1111-2222-3333-4444").to_dict()
    del older["content_seen"]
    manager.store._backend.save(older)

    assert await _cleanup(manager, 23) == 0
    assert await _cleanup(manager, 25) == 1

    assert manager.get_session(empty.id) is None
    for kept in (filled.id, emptied.id, staging.id, older["id"]):
        assert manager.get_session(kept) is not None


@pytest.mark.asyncio
@pytest.mark.parametrize("via", ["open", "disconnect"])
async def test_opening_or_leaving_restarts_the_idle_clock_never_mid_write(via):
    manager = SessionManager(SessionStore(InMemorySessionPersistenceBackend()))
    session = manager.create_session()

    def mark():
        if via == "open":
            return manager.mark_opened(session.id)
        manager.presence.join(session.id, "browser-1", None)
        manager.leave_presence(session.id, "browser-1")
        return manager.get_session(session.id).opened_at is not None

    # A write in flight holds the session: its half-applied state is not saved.
    async with manager._lock(session.id):
        assert mark() is False
    if via == "disconnect":
        # No later event retries a disconnect's mark, so cleanup records it.
        assert await _cleanup(manager, 25) == 0
        assert manager.get_session(session.id).opened_at is not None
    with (
        patch("backend.core.session_store._now_iso", return_value=_iso_in(20)),
        patch(
            "backend.core.session_store.time.time", return_value=time.time() + 20 * HOUR
        ),
    ):
        assert mark() is True

    assert await _cleanup(manager, 25) == 0
    assert await _cleanup(manager, 45) == 1


@pytest.mark.asyncio
async def test_activity_after_the_listing_keeps_the_session():
    manager = SessionManager(SessionStore(InMemorySessionPersistenceBackend()))
    filled, joined = manager.create_session(), manager.create_session()
    listing = manager.list_sessions()
    _add_nodes(manager, filled, ["a"])
    manager.presence.join(joined.id, "browser-1", None)

    with patch.object(manager, "list_sessions", return_value=listing):
        assert await _cleanup(manager, 25) == 0

    assert manager.get_session(filled.id) is not None
    assert manager.get_session(joined.id) is not None


@pytest.mark.skipif(not _server_reachable(), reason="no PostgreSQL server configured")
def test_content_added_on_another_instance_keeps_the_session(instance):  # noqa: F811
    here = SessionStore(instance()[0])
    there = SessionStore(instance()[0])
    session = here.create()
    idle_before = _iso_in(1)

    elsewhere = there.get(session.id)
    elsewhere.state["node_refs"].append("a")
    there.persist(elsewhere)

    assert here.delete_if_unused(session.id, idle_before) is False
    assert there.get(session.id) is not None
    assert here.delete_if_unused(there.create().id, idle_before) is True
