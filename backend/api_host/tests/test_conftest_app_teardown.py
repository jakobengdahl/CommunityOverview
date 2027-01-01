"""The conftest teardown that stops apps a test built but never started."""

import contextlib
import dataclasses
import gc
import threading
import weakref
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from backend.api_host import create_app
from backend.api_host.tests import conftest
from backend.core.merge_record_retention import MergeRecordRetention
from backend.core.session_registry import SessionRegistry
from backend.api_host.tests.conftest import (
    _BUILT_APPS,
    release_fastapi_callable_caches,
    shut_down_unstarted_app,
)

pytest_plugins = ["pytester"]


def _delivery_workers():
    return [t for t in threading.enumerate() if t.name == "event-delivery-worker"]


def _fastapi_cache_sizes():
    """Every module-level LRU cache in FastAPI's dependency models, found by
    inspection rather than from the harness's list, so a name missing there
    shows up here as a cache left populated."""
    return [
        value.cache_info().currsize
        for value in vars(conftest._fastapi_dependency_models).values()
        if callable(getattr(value, "cache_info", None))
    ]


def test_shutting_down_an_unstarted_app_stops_its_delivery_worker(app_config):
    before = len(_delivery_workers())
    app = create_app(app_config)
    TestClient(app).get("/health")
    assert len(_delivery_workers()) == before + 1

    shut_down_unstarted_app(app)

    assert len(_delivery_workers()) == before


def test_a_shut_down_app_is_freed_once_fastapi_caches_are_released(app_config, request):
    app = create_app(app_config)
    TestClient(app).get("/health")
    ref = weakref.ref(app)
    # The recording fixture holds the app until teardown; take it over here.
    request.node.stash[_BUILT_APPS].clear()

    shut_down_unstarted_app(app)
    release_fastapi_callable_caches()
    del app
    gc.collect()

    assert ref() is None


def test_an_app_started_by_its_client_is_left_to_the_client(app_config):
    app = create_app(app_config)
    with TestClient(app):
        workers = len(_delivery_workers())
        shut_down_unstarted_app(app)
        assert len(_delivery_workers()) == workers


def test_the_teardown_hook_stops_every_app_the_test_built(app_config, request):
    before = len(_delivery_workers())
    apps = [create_app(app_config), create_app(app_config)]
    assert len(_delivery_workers()) == before + 2
    del apps

    hook = conftest.pytest_runtest_teardown(request.node, None)
    next(hook)

    assert len(_delivery_workers()) == before
    # The item lives all session; holding the apps there would pin them.
    assert request.node.stash[_BUILT_APPS] == []
    with pytest.raises(StopIteration):
        hook.send(None)


def test_pytest_runs_the_teardown_hook_as_a_wrapper(pytester, monkeypatch):
    """The tests above drive the hook by hand; only pluggy shows that it
    actually runs. Registered without ``wrapper=True``, the generator would be
    called and never advanced, so an app's workers would outlive its test.

    A subprocess, not ``runpytest_inprocess``: that restores ``sys.modules``
    afterwards, dropping modules such as numpy that the inner app imported
    first and that cannot be imported twice in one process."""
    monkeypatch.setenv("PYTHONPATH", str(Path(__file__).resolve().parents[3]))
    pytester.makeconftest('pytest_plugins = ["backend.api_host.tests.conftest"]')
    pytester.makepyfile(
        """
        import threading

        from backend.api_host import create_app

        workers = []

        def _delivery_workers():
            return [t for t in threading.enumerate() if t.name == "event-delivery-worker"]

        def test_builds_an_app_and_leaves_it_unstarted(app_config):
            create_app(app_config)
            workers.extend(_delivery_workers())
            assert workers

        def test_its_worker_was_stopped_at_teardown():
            assert not any(worker.is_alive() for worker in workers)
        """
    )

    result = pytester.runpytest_subprocess("-p", "no:cacheprovider", "-p", "no:asyncio")

    result.assert_outcomes(passed=2)


def test_a_failing_shutdown_reaches_fixture_teardown_before_it_is_raised(
    app_config, request
):
    before = len(_delivery_workers())
    failing = create_app(app_config)
    healthy = create_app(app_config)

    real_lifespan = failing.router.lifespan_context

    @contextlib.asynccontextmanager
    async def broken(app):
        async with real_lifespan(app):
            yield
        raise RuntimeError("shutdown broke")

    # After the real shutdown, so only the raise is under test; the healthy app
    # recorded after it must still be shut down.
    failing.router.lifespan_context = broken
    del failing, healthy
    assert any(_fastapi_cache_sizes())

    hook = conftest.pytest_runtest_teardown(request.node, None)
    next(hook)  # reaching the yield is reaching fixture teardown

    assert len(_delivery_workers()) == before
    # A failed shutdown must not leave the caches pinning the apps either.
    assert not any(_fastapi_cache_sizes())
    with pytest.raises(RuntimeError, match="shutdown broke"):
        hook.send(None)


def test_an_app_whose_startup_failed_has_its_workers_stopped_at_teardown(
    app_config, request, monkeypatch
):
    def broken_startup(self, loop):
        raise RuntimeError("registry startup broke")

    # Fails again on every lifespan run, so the teardown's own run fails too.
    monkeypatch.setattr(SessionRegistry, "set_event_loop", broken_startup)
    before = len(_delivery_workers())
    app = create_app(app_config)
    with pytest.raises(RuntimeError, match="registry startup broke"):
        with TestClient(app):
            pass
    assert len(_delivery_workers()) == before + 1
    del app

    hook = conftest.pytest_runtest_teardown(request.node, None)
    next(hook)

    assert len(_delivery_workers()) == before
    with pytest.raises(RuntimeError, match="registry startup broke"):
        hook.send(None)


def test_a_failed_teardown_lifespan_stops_the_apps_retentions(app_config, request):
    before = len(_delivery_workers())
    app = create_app(app_config)
    # Shut down here; the hook would run the broken lifespan a second time.
    request.node.stash[_BUILT_APPS].clear()
    stopped = []

    class Retention:
        def stop(self):
            stopped.append(self)

    @contextlib.asynccontextmanager
    async def broken(app):
        raise RuntimeError("startup broke")
        yield

    app.router.lifespan_context = broken
    retention = Retention()

    with pytest.raises(RuntimeError, match="startup broke"):
        shut_down_unstarted_app(app, [retention])

    assert stopped == [retention]
    assert len(_delivery_workers()) == before


def test_each_built_app_is_recorded_with_only_the_retentions_it_started(
    app_config, request
):
    # Staged first, so retentions credited to a later app, or an app credited
    # with the ones started before it, both misattribute.
    staged = create_app(dataclasses.replace(app_config, graph_staged_sessions="true"))
    plain = create_app(app_config)

    (staged_app, staged_retentions), (plain_app, plain_retentions) = request.node.stash[
        _BUILT_APPS
    ]

    assert (staged_app, plain_app) == (staged, plain)
    assert len(staged_retentions) == 1
    assert isinstance(staged_retentions[0], MergeRecordRetention)
    assert plain_retentions == []
