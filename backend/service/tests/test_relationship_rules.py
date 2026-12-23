# covers: backend/service/relationship_rules.py, backend/service/mutations.py
"""Writes report the relationship rules they break."""

import pytest

from backend.config import config_loader
from backend.service.relationship_rules import (
    MAX_RULE_WARNINGS,
    RELATIONSHIP_RULE_WARNING,
)


def test_a_misfit_edge_is_refused_by_default(empty_service):
    """Without the setting the rules block, as before: nothing is saved."""
    empty_service.add_nodes(
        nodes=[
            {"id": "actor", "type": "Actor", "name": "A"},
            {"id": "law", "type": "Legislation", "name": "L"},
        ],
        edges=[],
    )
    assert config_loader.get_schema()["relationship_rules"] == "block"
    created = empty_service.add_nodes(
        nodes=[{"id": "x", "type": "Actor", "name": "X"}],
        edges=[{"source": "x", "target": "law", "type": "IMPLEMENTS"}],
    )
    added = empty_service.add_edge("actor", "law", type="IMPLEMENTS")

    assert created["success"] is False and "warnings" not in created
    assert added["success"] is False and "warnings" not in added
    assert not empty_service._storage.edges


@pytest.mark.usefixtures("warn_relationship_rules")
def test_a_misfit_edge_is_saved_with_a_warning_under_warn(empty_service):
    """Every direct write names the misfit edges it saved, and only then."""
    created = empty_service.add_nodes(
        nodes=[
            {"id": "actor", "type": "Actor", "name": "A"},
            {"id": "law", "type": "Legislation", "name": "L"},
        ],
        edges=[
            {"id": "e", "source": "actor", "target": "law", "type": "IMPLEMENTS"},
            {"id": "ok", "source": "actor", "target": "law", "type": "RELATES_TO"},
        ],
    )
    added = empty_service.add_edge("actor", "law", type="IMPLEMENTS")
    fixed = empty_service.update_edge("e", {"type": "RELATES_TO"})
    broken = empty_service.update_edge("e", {"type": "IMPLEMENTS"})

    assert [w["edge_id"] for w in created["warnings"]] == ["e"]
    assert created["warnings"][0]["code"] == RELATIONSHIP_RULE_WARNING
    assert added["warnings"][0]["edge_id"] == added["edge"]["id"]
    assert fixed["success"] is True and "warnings" not in fixed
    assert broken["warning_count"] == 1
    assert empty_service._storage.edges["e"].type_str == "IMPLEMENTS"


@pytest.mark.usefixtures("warn_relationship_rules")
def test_a_subtype_change_warns_about_the_edges_it_strands(empty_service, monkeypatch):
    """Single and batch node updates warn, capped, only on a subtype change."""
    monkeypatch.setitem(
        config_loader._get_loader().config.schema_.relationship_types,
        "AGENCY_LINK",
        config_loader.RelationshipTypeConfig(source_types=["Agency"]),
    )
    total = MAX_RULE_WARNINGS + 1
    empty_service.add_nodes(
        nodes=[
            {"id": "a", "type": "Actor", "name": "A", "subtypes": ["Agency"]},
            {"id": "b", "type": "Actor", "name": "B"},
        ],
        edges=[
            {"source": "a", "target": "b", "type": "AGENCY_LINK"} for _ in range(total)
        ],
    )
    stranded = empty_service.update_node("a", {"subtypes": []})
    renamed = empty_service.update_node("a", {"name": "Renamed"})
    batch = empty_service.batch_update_nodes(
        [{"node_id": "a", "updates": {"subtypes": ["Other"]}}]
    )

    assert len(stranded["warnings"]) == MAX_RULE_WARNINGS
    assert stranded["warning_count"] == total
    assert "warnings" not in renamed
    assert batch["results"][0]["warning_count"] == total
