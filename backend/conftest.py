"""Process-local state isolation shared by all backend test directories."""

import pytest

from backend.config import config_loader


@pytest.fixture(autouse=True)
def preserve_config_loader():
    """A temporary cwd or SCHEMA_FILE must not seed the next test's schema.

    ConfigLoader has both a module cache and a class singleton. Restoring only
    the environment (or just one cache) leaves relationship applicability using
    the previous test's schema, depending on xdist's worker assignment.
    """
    loader = config_loader._loader
    instance = config_loader.ConfigLoader._instance
    source = config_loader._schema_source
    try:
        yield
    finally:
        config_loader._loader = loader
        config_loader.ConfigLoader._instance = instance
        config_loader._schema_source = source


@pytest.fixture
def block_relationship_rules(monkeypatch):
    """The active schema refuses edges that break its applicability rules."""
    monkeypatch.setattr(
        config_loader._get_loader().config.schema_, "relationship_rules", "block"
    )


@pytest.fixture
def warn_relationship_rules(monkeypatch):
    """The active schema saves edges that break its applicability rules and
    lists them as warnings (the opt-in ``relationship_rules: "warn"``)."""
    monkeypatch.setattr(
        config_loader._get_loader().config.schema_, "relationship_rules", "warn"
    )
