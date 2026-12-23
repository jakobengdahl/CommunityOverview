"""
Tests for backend.service.graph_merge_plan — the read-only merge planner and
plan digest of docs/adr/0013-graph-import-merge-mode.md (slice 1).

The planner runs against a real ``GraphStorage`` through ``StorageGraphView``
unless a test needs to control the live graph's reads directly.
"""

import os

import pytest

from backend.core import Edge, GraphStorage, Node
from backend.core.models import MAX_METADATA_DEPTH
from backend.service import graph_merge_plan
from backend.service.attachments import AttachmentSettings
from backend.service.graph_merge_plan import (
    MergeParameters,
    MergePlanUnstable,
    MergePolicy,
    MergeRequestError,
    StorageGraphView,
    compute_merge_plan,
    parse_merge_request,
)


@pytest.fixture
def storage(temp_dir) -> GraphStorage:
    store = GraphStorage(json_path=os.path.join(temp_dir, "graph.json"))
    store.add_nodes(
        [
            Node(id="a1", type="Actor", name="Alice", subtypes=["Agency"]),
            Node(id="i1", type="Initiative", name="Project X"),
            Node(id="g1", type="Goal", name="Goal", archived=True),
        ],
        [Edge(id="e1", source="a1", target="i1", type="BELONGS_TO")],
    )
    return store


def _plan(
    storage,
    nodes=(),
    edges=(),
    *,
    policy=None,
    include_system_types=False,
    attachments=None,
):
    params = MergeParameters(
        policy=policy or MergePolicy(), include_system_types=include_system_types
    )
    return compute_merge_plan(
        {"nodes": list(nodes), "edges": list(edges)},
        params,
        StorageGraphView(storage, attachments),
    )


def _skip_reasons(plan):
    return {(s["kind"], s["id"]): s["reason"] for s in plan.report["skips"]["items"]}


def _conflicts(plan):
    return {
        (c["kind"], c["id"]): c["reason"] for c in plan.report["conflicts"]["items"]
    }


class TestRequestParsing:
    def test_defaults_are_fail_and_system_types_excluded(self):
        document, params = parse_merge_request({"document": {"nodes": []}})
        assert document == {"nodes": []}
        assert params.policy.default == "fail"
        assert params.include_system_types is False
        assert params.stamp_provenance is False

    def test_stamp_provenance_true_is_refused(self):
        with pytest.raises(MergeRequestError) as exc:
            parse_merge_request({"document": {"nodes": []}, "stamp_provenance": True})
        assert exc.value.error_code == "provenance_not_supported"

    @pytest.mark.parametrize(
        "body",
        [
            {"document": {}, "polcy": {}},
            {"document": {}, "policy": {"default": "merge"}},
            {"document": {}, "policy": {"by_type": {"NoSuchType": "skip"}}},
            {"document": {}, "policy": {"by_type": {"Actor": "replace"}}},
            {"document": {}, "policy": {"default": "skip", "extra": 1}},
            {"document": {}, "include_system_types": "yes"},
            {"document": {}, "policy": {"by_type": []}},
            {"document": {}, "policy": {"by_type": False}},
            {"policy": {}},
            [],
        ],
    )
    def test_malformed_parameters_are_refused_not_defaulted(self, body):
        with pytest.raises(MergeRequestError) as exc:
            parse_merge_request(body)
        assert exc.value.error_code == "invalid_parameters"

    def test_by_type_accepts_node_and_relationship_types(self):
        _, params = parse_merge_request(
            {
                "document": {},
                "policy": {"by_type": {"Actor": "skip", "BELONGS_TO": "overwrite"}},
            }
        )
        assert params.policy.for_type("Actor") == "skip"
        assert params.policy.for_type("BELONGS_TO") == "overwrite"
        assert params.policy.for_type("Goal") == "fail"


class TestDocumentShape:
    def test_a_non_object_document_cannot_be_planned(self, storage):
        with pytest.raises(MergeRequestError) as exc:
            compute_merge_plan([], MergeParameters(), StorageGraphView(storage))
        assert exc.value.error_code == "validation_failed"

    def test_document_caps_are_the_v1_caps(self, storage, monkeypatch):
        from backend.service import graph_import

        monkeypatch.setattr(graph_import, "MAX_IMPORT_NODES", 1)
        with pytest.raises(MergeRequestError) as exc:
            _plan(
                storage,
                [
                    {"id": "x", "type": "Actor", "name": "X"},
                    {"id": "y", "type": "Actor", "name": "Y"},
                ],
            )
        assert exc.value.error_code == "validation_failed"


class TestNodeCollisions:
    def test_new_ids_are_adds(self, storage):
        plan = _plan(storage, [{"id": "new", "type": "Actor", "name": "N"}])
        assert plan.report["adds"]["nodes"] == {"count": 1, "ids": ["new"]}
        assert plan.committable

    def test_default_policy_fail_makes_a_collision_a_conflict(self, storage):
        plan = _plan(storage, [{"id": "a1", "type": "Actor", "name": "Other"}])
        assert _conflicts(plan) == {("node", "a1"): "id_collision"}
        assert not plan.committable

    def test_per_type_override_beats_the_default(self, storage):
        plan = _plan(
            storage,
            [
                {"id": "a1", "type": "Actor", "name": "Other"},
                {"id": "i1", "type": "Initiative", "name": "Other"},
            ],
            policy=MergePolicy(default="skip", by_type=(("Actor", "fail"),)),
        )
        assert _conflicts(plan) == {("node", "a1"): "id_collision"}
        assert _skip_reasons(plan)[("node", "i1")] == "collision_kept_live"

    def test_overwrite_lists_changed_caller_writable_fields_only(self, storage):
        live = storage.get_node("a1")
        plan = _plan(
            storage,
            [
                {
                    "id": "a1",
                    "type": "Actor",
                    "name": "Alice B",
                    "subtypes": ["Agency"],
                    "revision": 999,
                    "archived": True,
                    "created_at": "2001-01-01T00:00:00Z",
                }
            ],
            policy=MergePolicy(default="overwrite"),
        )
        items = plan.report["overwrites"]["nodes"]["items"]
        assert items == [
            {
                "id": "a1",
                "changes": {"name": {"main": live.name, "incoming": "Alice B"}},
            }
        ]

    def test_overwrite_with_no_change_is_a_skip_not_a_write(self, storage):
        plan = _plan(
            storage,
            [{"id": "i1", "type": "Initiative", "name": "Project X"}],
            policy=MergePolicy(default="overwrite"),
        )
        assert plan.report["overwrites"]["nodes"]["count"] == 0
        assert _skip_reasons(plan)[("node", "i1")] == "unchanged"
        assert plan.report["events"]["count"] == 0

    def test_rename_rewrites_document_edges_and_mints_no_id_in_the_plan(self, storage):
        plan = _plan(
            storage,
            [{"id": "a1", "type": "Actor", "name": "Twin"}],
            [{"id": "e9", "source": "a1", "target": "i1", "type": "RELATES_TO"}],
            policy=MergePolicy(default="rename"),
        )
        assert plan.report["renames"]["nodes"]["items"] == [
            {"id": "a1", "edges_rewritten": {"count": 1, "ids": ["e9"]}}
        ]
        # The rewritten edge is created against the renamed node, so the
        # live a1 -> i1 edges are not duplicates of it.
        assert plan.report["adds"]["edges"]["ids"] == ["e9"]
        assert "new_id" not in str(plan.report)

    @pytest.mark.parametrize("policy", ["fail", "skip", "overwrite"])
    def test_type_mismatch_is_a_conflict_under_every_policy_but_rename(
        self, storage, policy
    ):
        plan = _plan(
            storage,
            [{"id": "a1", "type": "Goal", "name": "Alice"}],
            policy=MergePolicy(default=policy),
        )
        assert _conflicts(plan) == {("node", "a1"): "type_mismatch"}

    def test_type_mismatch_under_rename_is_a_rename(self, storage):
        plan = _plan(
            storage,
            [{"id": "a1", "type": "Goal", "name": "Alice"}],
            policy=MergePolicy(default="rename"),
        )
        assert plan.report["renames"]["nodes"]["count"] == 1
        assert plan.committable


class TestEdges:
    def test_an_edge_may_attach_to_a_live_node(self, storage):
        plan = _plan(
            storage,
            [{"id": "new", "type": "Initiative", "name": "N"}],
            [{"id": "e9", "source": "a1", "target": "new", "type": "BELONGS_TO"}],
        )
        assert plan.report["adds"]["edges"]["ids"] == ["e9"]
        assert plan.committable

    def test_a_dangling_endpoint_is_rejected_never_a_placeholder(self, storage):
        plan = _plan(
            storage,
            [],
            [{"id": "e9", "source": "a1", "target": "Project X", "type": "RELATES_TO"}],
        )
        assert plan.report["rejected"]["count"] == 1
        assert "dangling" in plan.report["rejected"]["items"][0]["message"]
        assert plan.report["adds"]["edges"]["count"] == 0
        assert not plan.committable

    def test_an_edge_of_a_skipped_node_attaches_to_the_live_node(self, storage):
        plan = _plan(
            storage,
            [{"id": "i1", "type": "Initiative", "name": "Different"}],
            [{"id": "e9", "source": "i1", "target": "a1", "type": "RELATES_TO"}],
            policy=MergePolicy(default="skip"),
        )
        assert plan.report["adds"]["edges"]["ids"] == ["e9"]

    @pytest.mark.usefixtures("block_relationship_rules")
    def test_attaching_to_a_live_node_is_judged_against_its_live_subtypes(
        self, storage, monkeypatch
    ):
        def _rule(rel, s_type, t_type, s_sub=None, t_sub=None):
            allowed = not (rel == "BELONGS_TO" and "Agency" in (t_sub or []))
            return {"allowed": allowed, "message": "" if allowed else "no agencies"}

        monkeypatch.setattr(
            graph_merge_plan.config_loader, "relationship_type_allows_node_types", _rule
        )
        # The planner only carries subtypes some rule names; this rule is
        # patched in rather than configured, so name its subtypes too.
        monkeypatch.setattr(
            graph_merge_plan,
            "_applicability_names",
            lambda: frozenset({"Agency", "Person"}),
        )
        plan = _plan(
            storage,
            [{"id": "new", "type": "Actor", "name": "N"}],
            [{"id": "e9", "source": "new", "target": "a1", "type": "BELONGS_TO"}],
        )
        assert _conflicts(plan) == {("edge", "e9"): "inapplicable"}

    @pytest.mark.usefixtures("block_relationship_rules")
    def test_inapplicable_between_document_nodes_is_rejected(
        self, storage, monkeypatch
    ):
        monkeypatch.setattr(
            graph_merge_plan.config_loader,
            "relationship_type_allows_node_types",
            lambda *a, **k: {"allowed": False, "message": "never"},
        )
        plan = _plan(
            storage,
            [
                {"id": "x", "type": "Actor", "name": "X"},
                {"id": "y", "type": "Actor", "name": "Y"},
            ],
            [{"id": "e9", "source": "x", "target": "y", "type": "RELATES_TO"}],
        )
        assert plan.report["rejected"]["items"] == [
            {"location": "edges[0]", "message": "never"}
        ]

    def test_a_duplicate_live_triple_is_skipped(self, storage):
        plan = _plan(
            storage,
            [],
            [
                {
                    "id": "e-regenerated",
                    "source": "a1",
                    "target": "i1",
                    "type": "BELONGS_TO",
                }
            ],
        )
        assert plan.report["skips"]["items"] == [
            {
                "kind": "edge",
                "id": "e-regenerated",
                "reason": "duplicate_edge",
                "live_edge_id": "e1",
            }
        ]
        assert plan.report["adds"]["edges"]["count"] == 0

    LIVE_TWIN = {"id": "e1", "source": "a1", "target": "i1", "type": "BELONGS_TO"}

    def test_an_edge_id_collision_follows_the_edge_policy(self, storage):
        assert _conflicts(_plan(storage, [], [self.LIVE_TWIN])) == {
            ("edge", "e1"): "id_collision"
        }
        skipped = _plan(storage, [], [self.LIVE_TWIN], policy=MergePolicy("skip"))
        assert _skip_reasons(skipped) == {("edge", "e1"): "collision_kept_live"}
        same = _plan(storage, [], [self.LIVE_TWIN], policy=MergePolicy("overwrite"))
        assert _skip_reasons(same) == {("edge", "e1"): "unchanged"}
        by_rel = _plan(
            storage,
            [],
            [self.LIVE_TWIN],
            policy=MergePolicy("fail", by_type=(("BELONGS_TO", "skip"),)),
        )
        assert _skip_reasons(by_rel) == {("edge", "e1"): "collision_kept_live"}

    def test_an_edge_whose_endpoint_is_in_conflict_is_a_conflict(self, storage):
        plan = _plan(
            storage,
            [{"id": "a1", "type": "Actor", "name": "Clash"}],
            [{"id": "e9", "source": "a1", "target": "i1", "type": "RELATES_TO"}],
        )
        assert _conflicts(plan)[("edge", "e9")] == "endpoint_in_conflict"

    def test_a_live_edge_in_the_reverse_direction_is_not_a_duplicate(self, storage):
        plan = _plan(
            storage,
            [],
            [{"id": "e9", "source": "i1", "target": "a1", "type": "BELONGS_TO"}],
        )
        assert plan.report["adds"]["edges"]["ids"] == ["e9"]
        assert [e.id for e in storage.get_edges_from_to("a1", "i1")] == ["e1"]
        assert storage.get_edges_from_to("i1", "a1") == []

    def test_a_live_edge_this_plan_retypes_is_not_a_duplicate_target(self, storage):
        plan = _plan(
            storage,
            [],
            [
                {"id": "e2", "source": "a1", "target": "i1", "type": "BELONGS_TO"},
                {"id": "e1", "source": "a1", "target": "i1", "type": "RELATES_TO"},
            ],
            policy=MergePolicy(default="overwrite"),
        )
        assert plan.report["overwrites"]["edges"]["items"][0]["id"] == "e1"
        assert plan.report["adds"]["edges"]["ids"] == ["e2"]
        assert plan.committable

    def test_edges_between_plain_live_nodes_are_not_skip_attachments(self, storage):
        plan = _plan(
            storage,
            [{"id": "new", "type": "Actor", "name": "N"}],
            [
                {"id": "e8", "source": "i1", "target": "a1", "type": "RELATES_TO"},
                {"id": "e9", "source": "new", "target": "a1", "type": "RELATES_TO"},
            ],
        )
        assert plan.report["edges_to_skipped_nodes"]["count"] == 0

    def test_a_renamed_node_lists_only_edges_the_commit_writes(self, storage):
        plan = _plan(
            storage,
            [
                {"id": "a1", "type": "Actor", "name": "Twin"},
                {"id": "ag", "type": "Agent", "name": "Agent"},
            ],
            [
                {"id": "ex", "source": "a1", "target": "ag", "type": "RELATES_TO"},
                {"id": "ok", "source": "a1", "target": "i1", "type": "RELATES_TO"},
            ],
            policy=MergePolicy(default="rename"),
        )
        rewritten = plan.report["renames"]["nodes"]["items"][0]["edges_rewritten"]
        assert rewritten == {"count": 1, "ids": ["ok"]}

    def test_renaming_an_edge_that_equals_its_live_namesake_is_a_duplicate(
        self, storage
    ):
        plan = _plan(
            storage,
            [],
            [{"id": "e1", "source": "a1", "target": "i1", "type": "BELONGS_TO"}],
            policy=MergePolicy(default="rename"),
        )
        assert plan.report["renames"]["edges"]["count"] == 0
        assert _skip_reasons(plan) == {("edge", "e1"): "duplicate_edge"}

    def test_edges_attached_to_a_skipped_node_are_identified(self, storage):
        plan = _plan(
            storage,
            [{"id": "a1", "type": "Actor", "name": "Other"}],
            [{"id": "e9", "source": "a1", "target": "i1", "type": "RELATES_TO"}],
            policy=MergePolicy(default="skip"),
        )
        assert plan.report["edges_to_skipped_nodes"]["ids"] == ["e9"]

    def test_an_archived_live_node_stays_archived_under_overwrite_and_is_reported(
        self, storage
    ):
        plan = _plan(
            storage,
            [{"id": "g1", "type": "Goal", "name": "Goal v2"}],
            [{"id": "e9", "source": "a1", "target": "g1", "type": "AIMS_FOR"}],
            policy=MergePolicy(default="overwrite"),
        )
        assert plan.report["edges_to_archived_nodes"]["ids"] == ["e9"]

    def test_a_created_archived_node_is_not_an_archived_live_node(self, storage):
        plan = _plan(
            storage,
            [{"id": "new", "type": "Goal", "name": "N", "archived": True}],
            [{"id": "e9", "source": "a1", "target": "new", "type": "AIMS_FOR"}],
        )
        assert plan.report["edges_to_archived_nodes"]["count"] == 0

    def test_a_field_only_overwrite_keeps_its_live_edge_a_duplicate_target(
        self, storage
    ):
        plan = _plan(
            storage,
            [],
            [
                {"id": "e2", "source": "a1", "target": "i1", "type": "BELONGS_TO"},
                {
                    "id": "e1",
                    "source": "a1",
                    "target": "i1",
                    "type": "BELONGS_TO",
                    "label": "relabelled",
                },
            ],
            policy=MergePolicy(default="overwrite"),
        )
        assert _skip_reasons(plan)[("edge", "e2")] == "duplicate_edge"

    def test_each_node_pair_has_its_own_duplicate_listing(self, storage):
        storage.add_nodes([Node(id="c1", type="Initiative", name="C")], [])
        storage.add_edge(Edge(id="ec", source="a1", target="c1", type="RELATES_TO"))
        plan = _plan(
            storage,
            [],
            [
                {"id": "d1", "source": "a1", "target": "i1", "type": "RELATES_TO"},
                {"id": "d2", "source": "a1", "target": "c1", "type": "RELATES_TO"},
            ],
        )
        assert plan.report["adds"]["edges"]["ids"] == ["d1"]
        assert _skip_reasons(plan) == {("edge", "d2"): "duplicate_edge"}

    def test_the_duplicate_target_is_the_lowest_live_id(self, storage):
        storage.add_edge(Edge(id="z9", source="a1", target="i1", type="RELATES_TO"))
        storage.add_edge(Edge(id="b2", source="a1", target="i1", type="RELATES_TO"))
        plan = _plan(
            storage,
            [],
            [{"id": "d1", "source": "a1", "target": "i1", "type": "RELATES_TO"}],
        )
        assert plan.report["skips"]["items"][0]["live_edge_id"] == "b2"

    def test_a_retyped_duplicate_target_falls_back_to_the_next_live_edge(self, storage):
        storage.add_edge(Edge(id="e5", source="a1", target="i1", type="BELONGS_TO"))
        plan = _plan(
            storage,
            [],
            [
                {"id": "d1", "source": "a1", "target": "i1", "type": "BELONGS_TO"},
                {"id": "e1", "source": "a1", "target": "i1", "type": "RELATES_TO"},
            ],
            policy=MergePolicy(default="overwrite"),
        )
        assert plan.report["skips"]["items"][0]["live_edge_id"] == "e5"

    def test_settling_keeps_each_relationship_type_apart(self, storage):
        # Both live types between a1 and i1 are retyped by the plan, and each
        # has a second live edge a document duplicate must fall back to.
        storage.add_edge(Edge(id="f5", source="a1", target="i1", type="BELONGS_TO"))
        storage.add_edge(Edge(id="r1", source="a1", target="i1", type="RELATES_TO"))
        storage.add_edge(Edge(id="r5", source="a1", target="i1", type="RELATES_TO"))
        plan = _plan(
            storage,
            [],
            [
                {"id": "e1", "source": "a1", "target": "i1", "type": "RELATES_TO"},
                {"id": "r1", "source": "a1", "target": "i1", "type": "BELONGS_TO"},
                {"id": "dB", "source": "a1", "target": "i1", "type": "BELONGS_TO"},
                {"id": "dR", "source": "a1", "target": "i1", "type": "RELATES_TO"},
            ],
            policy=MergePolicy(default="overwrite"),
        )
        duplicates = {
            s["id"]: s["live_edge_id"]
            for s in plan.report["skips"]["items"]
            if s["reason"] == "duplicate_edge"
        }
        assert duplicates == {"dB": "f5", "dR": "r5"}

    def test_the_same_triple_with_another_type_is_not_a_duplicate(self, storage):
        plan = _plan(
            storage,
            [],
            [{"id": "e9", "source": "a1", "target": "i1", "type": "RELATES_TO"}],
        )
        assert plan.report["adds"]["edges"]["ids"] == ["e9"]

    def test_edge_endpoint_mismatch_is_a_conflict_unless_rename(self, storage):
        edges = [{"id": "e1", "source": "i1", "target": "a1", "type": "BELONGS_TO"}]
        plan = _plan(storage, [], edges, policy=MergePolicy(default="overwrite"))
        assert _conflicts(plan) == {("edge", "e1"): "endpoint_mismatch"}
        renamed = _plan(storage, [], edges, policy=MergePolicy(default="rename"))
        assert renamed.report["renames"]["edges"]["ids"] == ["e1"]

    def test_edge_overwrite_lists_changed_fields(self, storage):
        plan = _plan(
            storage,
            [],
            [
                {
                    "id": "e1",
                    "source": "a1",
                    "target": "i1",
                    "type": "BELONGS_TO",
                    "label": "member",
                }
            ],
            policy=MergePolicy(default="overwrite"),
        )
        assert plan.report["overwrites"]["edges"]["items"] == [
            {"id": "e1", "changes": {"label": {"main": "", "incoming": "member"}}}
        ]

    def test_an_edge_to_an_archived_live_node_is_allowed_and_reported(self, storage):
        plan = _plan(
            storage,
            [],
            [{"id": "e9", "source": "a1", "target": "g1", "type": "AIMS_FOR"}],
        )
        assert plan.report["adds"]["edges"]["ids"] == ["e9"]
        assert plan.report["edges_to_archived_nodes"]["ids"] == ["e9"]


class TestSubtypeChangeRejudgesLiveIncidentEdges:
    @pytest.mark.usefixtures("block_relationship_rules")
    def test_an_overwrite_that_strands_a_live_edge_is_a_conflict(
        self, storage, monkeypatch
    ):
        def _rule(rel, s_type, t_type, s_sub=None, t_sub=None):
            allowed = not (rel == "BELONGS_TO" and "Person" in (s_sub or []))
            return {"allowed": allowed, "message": "" if allowed else "persons cannot"}

        monkeypatch.setattr(
            graph_merge_plan.config_loader, "relationship_type_allows_node_types", _rule
        )
        # The planner only carries subtypes some rule names; this rule is
        # patched in rather than configured, so name its subtypes too.
        monkeypatch.setattr(
            graph_merge_plan,
            "_applicability_names",
            lambda: frozenset({"Agency", "Person"}),
        )
        plan = _plan(
            storage,
            [{"id": "a1", "type": "Actor", "name": "Alice", "subtypes": ["Person"]}],
            policy=MergePolicy(default="overwrite"),
        )
        assert _conflicts(plan) == {("edge", "e1"): "incident_edge_inapplicable"}
        assert not plan.committable

    @pytest.mark.usefixtures("warn_relationship_rules")
    def test_misfit_edges_do_not_block_where_rules_only_warn(
        self, storage, monkeypatch
    ):
        monkeypatch.setattr(
            graph_merge_plan.config_loader,
            "relationship_type_allows_node_types",
            lambda *a, **k: {"allowed": False, "message": "never"},
        )
        plan = _plan(
            storage,
            [
                {"id": "a1", "type": "Actor", "name": "Alice", "subtypes": ["Person"]},
                {"id": "new", "type": "Actor", "name": "N"},
            ],
            [{"id": "e9", "source": "new", "target": "a1", "type": "RELATES_TO"}],
            policy=MergePolicy(default="overwrite"),
        )
        assert plan.committable
        assert plan.report["adds"]["edges"]["ids"] == ["e9"]


class TestIncidentConflictMessage:
    @pytest.mark.usefixtures("block_relationship_rules")
    def test_the_message_names_neither_the_edge_nor_the_node(
        self, storage, monkeypatch
    ):
        storage.add_nodes(
            [Node(id="hub-node-id-77", type="Actor", name="H", subtypes=["Agency"])],
            [
                Edge(
                    id="stranded-live-edge-id",
                    source="hub-node-id-77",
                    target="i1",
                    type="RELATES_TO",
                )
            ],
        )
        monkeypatch.setattr(
            graph_merge_plan.config_loader,
            "relationship_type_allows_node_types",
            lambda rel, s, t, ss=None, ts=None: {
                "allowed": "Person" not in (ss or ()),
                "message": "persons cannot",
            },
        )
        monkeypatch.setattr(
            graph_merge_plan, "_applicability_names", lambda: frozenset({"Person"})
        )
        plan = _plan(
            storage,
            [
                {
                    "id": "hub-node-id-77",
                    "type": "Actor",
                    "name": "H",
                    "subtypes": ["Person"],
                }
            ],
            policy=MergePolicy(default="overwrite"),
        )
        stranded = [
            c
            for c in plan.report["conflicts"]["items"]
            if c["reason"] == "incident_edge_inapplicable"
        ]
        assert [c["id"] for c in stranded] == ["stranded-live-edge-id"]
        assert "stranded-live-edge-id" not in stranded[0]["message"]
        assert "hub-node-id-77" not in stranded[0]["message"]


class TestRejudgeOncePerEdge:
    @pytest.mark.usefixtures("block_relationship_rules")
    def test_an_edge_between_two_overwritten_nodes_is_reported_once(
        self, storage, monkeypatch
    ):
        monkeypatch.setattr(
            graph_merge_plan.config_loader,
            "relationship_type_allows_node_types",
            lambda rel, s, t, ss=None, ts=None: {
                "allowed": not (ss or ts),
                "message": "no subtypes",
            },
        )
        monkeypatch.setattr(
            graph_merge_plan, "_applicability_names", lambda: frozenset({"P"})
        )
        storage.update_node("a1", {"subtypes": []})
        plan = _plan(
            storage,
            [
                {"id": "a1", "type": "Actor", "name": "Alice", "subtypes": ["P"]},
                {"id": "i1", "type": "Initiative", "name": "X", "subtypes": ["P"]},
            ],
            policy=MergePolicy(default="overwrite"),
        )
        reasons = [c["reason"] for c in plan.report["conflicts"]["items"]]
        assert reasons == ["incident_edge_inapplicable"]


class TestValidation:
    def test_an_unknown_node_type_blocks_the_whole_import(self, storage):
        plan = _plan(
            storage,
            [
                {"id": "ok", "type": "Actor", "name": "Fine"},
                {"id": "bad", "type": "NoSuchType", "name": "Bad"},
            ],
        )
        assert plan.report["rejected"]["items"][0]["location"] == "nodes[1]"
        assert not plan.committable

    def test_an_unknown_relationship_type_blocks_the_whole_import(self, storage):
        plan = _plan(
            storage,
            [],
            [{"id": "e9", "source": "a1", "target": "i1", "type": "NO_SUCH_REL"}],
        )
        assert plan.report["rejected"]["count"] == 1
        assert not plan.committable

    def test_duplicate_ids_within_the_document_stay_an_error(self, storage):
        plan = _plan(
            storage,
            [
                {"id": "x", "type": "Actor", "name": "X"},
                {"id": "x", "type": "Actor", "name": "X again"},
            ],
        )
        assert plan.report["rejected"]["items"][0]["location"] == "nodes[1]"


class TestSystemTypes:
    DOCUMENT_NODES = [
        {"id": "agent-1", "type": "Agent", "name": "Agent"},
        {"id": "skill-1", "type": "Skill", "name": "Skill"},
    ]
    DOCUMENT_EDGES = [
        {"id": "es", "source": "agent-1", "target": "skill-1", "type": "USES_SKILL"}
    ]

    def test_excluded_by_default_with_their_edges_skipped_not_dangling(self, storage):
        plan = _plan(storage, self.DOCUMENT_NODES, self.DOCUMENT_EDGES)
        reasons = _skip_reasons(plan)
        assert reasons == {
            ("node", "agent-1"): "system_type_excluded",
            ("node", "skill-1"): "system_type_excluded",
            ("edge", "es"): "system_type_excluded",
        }
        assert plan.report["rejected"]["count"] == 0
        assert plan.committable

    def test_an_edge_to_a_live_system_node_is_excluded_too(self, storage):
        storage.add_nodes([Node(id="live-agent", type="Agent", name="A")], [])
        plan = _plan(
            storage,
            [],
            [
                {
                    "id": "e9",
                    "source": "a1",
                    "target": "live-agent",
                    "type": "RELATES_TO",
                }
            ],
        )
        assert _skip_reasons(plan) == {("edge", "e9"): "system_type_excluded"}

    def test_included_only_on_request(self, storage):
        plan = _plan(
            storage, self.DOCUMENT_NODES, self.DOCUMENT_EDGES, include_system_types=True
        )
        assert plan.report["adds"]["nodes"]["ids"] == ["agent-1", "skill-1"]
        assert plan.report["adds"]["edges"]["ids"] == ["es"]


class _FakeAttachmentStore:
    def __init__(self, with_files):
        self.with_files = set(with_files)

    def list(self, namespace, node_id):
        return ["record"] if node_id in self.with_files else []


class TestAttachmentFlags:
    def test_overwrites_and_creates_over_existing_files_are_flagged(self, storage):
        settings = AttachmentSettings(
            store=_FakeAttachmentStore({"a1", "orphan"}), namespace="ns"
        )
        plan = _plan(
            storage,
            [
                {"id": "a1", "type": "Actor", "name": "Changed"},
                {"id": "orphan", "type": "Actor", "name": "New"},
                {"id": "clean", "type": "Actor", "name": "New"},
            ],
            policy=MergePolicy(default="overwrite"),
            attachments=settings,
        )
        flags = plan.report["attachments"]
        assert flags["checked"] is True
        assert flags["overwritten_with_attachments"]["ids"] == ["a1"]
        assert flags["created_over_orphan_attachments"]["ids"] == ["orphan"]

    def test_without_a_store_the_check_is_not_run_even_with_nothing_to_flag(
        self, storage
    ):
        plan = _plan(
            storage,
            [{"id": "a1", "type": "Actor", "name": "Alice"}],
            policy=MergePolicy(default="overwrite"),
        )
        attachments = plan.report["attachments"]
        assert attachments["checked"] is False
        assert attachments["overwritten_with_attachments"]["count"] == 0

    def test_an_unreadable_index_is_flagged_not_fatal(self, storage):
        class _Broken:
            def list(self, namespace, node_id):
                raise PermissionError("denied")

        plan = _plan(
            storage,
            [{"id": "x", "type": "Actor", "name": "X"}],
            attachments=AttachmentSettings(store=_Broken(), namespace="ns"),
        )
        flagged = plan.report["attachments"]["created_over_orphan_attachments"]
        assert flagged["ids"] == ["x"]

    def test_a_non_utf8_index_is_flagged_not_fatal(self, storage, temp_dir):
        from backend.core.attachment_store import FileAttachmentStore

        store = FileAttachmentStore(os.path.join(temp_dir, "attachments"))
        index = store._index_path("ns", "x")
        index.parent.mkdir(parents=True)
        index.write_bytes(b"\xff\xfe{")
        plan = _plan(
            storage,
            [{"id": "x", "type": "Actor", "name": "X"}],
            attachments=AttachmentSettings(store=store, namespace="ns"),
        )
        flagged = plan.report["attachments"]["created_over_orphan_attachments"]
        assert flagged["ids"] == ["x"]

    def test_a_store_error_is_flagged_not_fatal(self, storage):
        from backend.core.attachment_store import AttachmentIndexCorrupt

        class _Corrupt:
            def list(self, namespace, node_id):
                raise AttachmentIndexCorrupt("bad index")

        plan = _plan(
            storage,
            [{"id": "x", "type": "Actor", "name": "X"}],
            attachments=AttachmentSettings(store=_Corrupt(), namespace="ns"),
        )
        flagged = plan.report["attachments"]["created_over_orphan_attachments"]
        assert flagged["ids"] == ["x"]

    def test_a_pathologically_nested_index_is_flagged_not_fatal(self, storage):
        import json as _json

        class _Deep:
            def list(self, namespace, node_id):
                return _json.loads("[" * 200_000)

        plan = _plan(
            storage,
            [{"id": "x", "type": "Actor", "name": "X"}],
            attachments=AttachmentSettings(store=_Deep(), namespace="ns"),
        )
        flagged = plan.report["attachments"]["created_over_orphan_attachments"]
        assert flagged["ids"] == ["x"]

    def test_without_an_attachment_store_the_check_is_reported_as_not_run(
        self, storage
    ):
        plan = _plan(storage, [{"id": "x", "type": "Actor", "name": "X"}])
        assert plan.report["attachments"]["checked"] is False


class TestEmbeddingsAndEvents:
    def test_counts_creates_renames_and_text_changing_overwrites(self, storage):
        plan = _plan(
            storage,
            [
                {"id": "new", "type": "Actor", "name": "N"},
                {"id": "a1", "type": "Actor", "name": "Alice", "metadata": {"k": 1}},
                {"id": "i1", "type": "Initiative", "name": "Renamed text"},
            ],
            [{"id": "e9", "source": "new", "target": "i1", "type": "RELATES_TO"}],
            policy=MergePolicy(default="overwrite"),
        )
        # new (create) + i1 (name changed); a1 changes metadata only.
        assert plan.report["embeddings"]["nodes_to_embed"] == 2
        # node create + 2 node overwrites + edge create
        assert plan.report["events"]["count"] == 4


class TestDigest:
    DOC_NODES = [
        {"id": "x", "type": "Actor", "name": "X"},
        {"id": "a1", "type": "Actor", "name": "Alice"},
    ]
    DOC_EDGES = [{"id": "e9", "source": "x", "target": "a1", "type": "RELATES_TO"}]

    def _digest(self, storage, nodes=None, edges=None, policy=None, **kw):
        return _plan(
            storage,
            self.DOC_NODES if nodes is None else nodes,
            self.DOC_EDGES if edges is None else edges,
            policy=policy or MergePolicy(default="skip"),
            **kw,
        ).digest

    def test_is_deterministic_and_independent_of_document_order(self, storage):
        first = self._digest(storage)
        again = self._digest(storage)
        reordered = self._digest(storage, nodes=list(reversed(self.DOC_NODES)))
        assert first == again == reordered
        assert first.startswith("sha256:")

    def test_a_blocked_plan_is_order_independent_too(self, storage):
        nodes = [
            {"id": "a1", "type": "Actor", "name": "Clash"},
            {"id": "bad", "type": "NoSuchType", "name": "Bad"},
            {"id": "ok", "type": "Actor", "name": "Fine"},
        ]
        fail = MergePolicy(default="fail")
        first = _plan(storage, nodes, policy=fail)
        reordered = _plan(storage, list(reversed(nodes)), policy=fail)
        assert not first.committable
        assert first.digest == reordered.digest

    def test_repeated_ids_do_not_make_the_digest_order_dependent(self, storage):
        nodes = [
            {"id": "n1", "type": "Actor", "name": "First"},
            {"id": "n1", "type": "Actor", "name": "Second"},
        ]
        edges = [
            {"id": "x", "source": "a1", "target": "i1", "type": "RELATES_TO"},
            {"id": "x", "source": "a1", "target": "i1", "label": "other"},
        ]
        first = self._digest(storage, nodes=nodes, edges=edges)
        reordered = self._digest(
            storage, nodes=list(reversed(nodes)), edges=list(reversed(edges))
        )
        assert first == reordered

    def test_changes_with_the_content_of_an_invalid_entity(self, storage):
        bad = [{"id": "r", "type": "Actor", "name": "a" * 201}]
        worse = [{"id": "r", "type": "Actor", "name": "b" * 201}]
        assert self._digest(storage, nodes=bad) != self._digest(storage, nodes=worse)

    def test_changes_with_the_policy(self, storage):
        assert self._digest(storage) != self._digest(
            storage, policy=MergePolicy(default="overwrite")
        )

    def test_changes_with_include_system_types(self, storage):
        assert self._digest(storage) != self._digest(storage, include_system_types=True)

    def test_changes_with_the_content_of_a_created_entity(self, storage):
        edited = [dict(self.DOC_NODES[0], description="edited"), self.DOC_NODES[1]]
        assert self._digest(storage) != self._digest(storage, nodes=edited)

    def test_ignores_a_document_revision_field(self, storage):
        with_revision = [dict(self.DOC_NODES[0], revision=42), self.DOC_NODES[1]]
        assert self._digest(storage) == self._digest(storage, nodes=with_revision)

    def test_changes_when_a_skipped_live_entity_is_written(self, storage):
        before = self._digest(storage)
        storage.update_node("a1", {"description": "touched"})
        assert self._digest(storage) != before

    def test_changes_when_an_attach_target_is_written(self, storage):
        edges = [{"id": "e9", "source": "x", "target": "i1", "type": "RELATES_TO"}]
        before = self._digest(storage, edges=edges)
        storage.update_node("i1", {"metadata": {"k": "v"}})
        assert self._digest(storage, edges=edges) != before

    def test_changes_when_an_absent_id_appears_live(self, storage):
        before = self._digest(storage)
        storage.add_nodes([Node(id="x", type="Actor", name="X")], [])
        assert self._digest(storage) != before

    def test_changes_with_the_generation(self, storage):
        before = self._digest(storage)
        storage.replace_all_nodes_and_edges(
            storage.get_all_nodes(), storage.get_all_edges()
        )
        assert self._digest(storage) != before

    def test_changes_with_the_content_of_a_created_edge(self, storage):
        edited = [dict(self.DOC_EDGES[0], label="edited")]
        assert self._digest(storage) != self._digest(storage, edges=edited)

    def test_changes_when_a_duplicate_live_edge_is_written(self, storage):
        edges = [{"id": "e9", "source": "a1", "target": "i1", "type": "BELONGS_TO"}]
        before = self._digest(storage, nodes=[], edges=edges)
        storage.update_edge("e1", {"label": "touched"})
        assert self._digest(storage, nodes=[], edges=edges) != before

    def test_changes_with_the_generation_alone(self, storage):
        params = MergeParameters(policy=MergePolicy(default="skip"))
        document = {"nodes": self.DOC_NODES, "edges": self.DOC_EDGES}

        class _Generation(StorageGraphView):
            def __init__(self, storage, value):
                super().__init__(storage)
                self.value = value

            @property
            def generation(self):
                return self.value

        first = compute_merge_plan(document, params, _Generation(storage, 1))
        second = compute_merge_plan(document, params, _Generation(storage, 2))
        assert first.digest != second.digest

    def test_ignores_the_embedding_backlog(self, storage):
        view = StorageGraphView(storage)
        params = MergeParameters(policy=MergePolicy(default="skip"))
        document = {"nodes": self.DOC_NODES, "edges": self.DOC_EDGES}
        first = compute_merge_plan(document, params, view)

        class _MoreBacklog(StorageGraphView):
            def nodes_without_vector(self):
                return 10_000

        second = compute_merge_plan(document, params, _MoreBacklog(storage))
        assert second.report["embeddings"] != first.report["embeddings"]
        assert second.digest == first.digest


class TestSavedViewMetadata:
    def test_overwrite_values_pass_through_the_saved_view_sanitizer(
        self, storage, monkeypatch
    ):
        storage.add_nodes(
            [Node(id="v1", type="SavedView", name="View", metadata={"k": "live"})], []
        )
        seen = []

        def _sanitize(metadata):
            seen.append(metadata)
            return {"sanitized": True}

        monkeypatch.setattr(graph_merge_plan, "sanitize_saved_view_metadata", _sanitize)
        plan = _plan(
            storage,
            [
                {
                    "id": "v1",
                    "type": "SavedView",
                    "name": "View",
                    "metadata": {"k": "doc"},
                }
            ],
            policy=MergePolicy(default="overwrite"),
            include_system_types=True,
        )
        change = plan.report["overwrites"]["nodes"]["items"][0]["changes"]["metadata"]
        assert change == {"main": {"sanitized": True}, "incoming": {"sanitized": True}}
        assert seen == [{"k": "live"}, {"k": "doc"}]


class TestAgentModesTheWritePathRefuses:
    AGENT = {
        "id": "ag1",
        "type": "Agent",
        "name": "Agent",
        "metadata": {
            "external": {
                "connector_id": "hosted",
                "secret_ref": "secret://hosted/agent-ref",
                "token": "placeholder-credential",
            }
        },
    }
    INWARD_HOOK = {
        "id": "sub1",
        "type": "EventSubscription",
        "name": "Hook",
        "metadata": {"delivery": {"webhook_url": "http://127.0.0.1:8000/x"}},
    }

    @pytest.mark.parametrize("node", [AGENT, INWARD_HOOK], ids=["agent", "hook"])
    @pytest.mark.parametrize("live", [False, True])
    def test_a_system_node_the_write_path_refuses_is_rejected(
        self, storage, live, node
    ):
        if live:
            storage.add_nodes([Node(id=node["id"], type=node["type"], name="N")], [])
        plan = _plan(
            storage,
            [{"id": "a1", "type": "Actor", "name": "A"}, node],
            policy=MergePolicy(default="overwrite"),
            include_system_types=True,
        )
        assert plan.report["rejected"]["items"][0]["location"] == "nodes[1]"
        assert not plan.committable

    @staticmethod
    def _kiosk(node_id):
        return {
            "id": node_id,
            "type": "ActiveKnowledgeCollection",
            "name": node_id,
            "metadata": {"short_name": "kiosk"},
        }

    @pytest.mark.parametrize("in_document", [False, True])
    def test_a_collection_cannot_take_a_short_name_the_merged_graph_holds(
        self, storage, in_document
    ):
        nodes = [self._kiosk("k2")]
        if in_document:
            nodes.insert(0, self._kiosk("k1"))
        else:
            storage.add_nodes([Node.from_dict(self._kiosk("k1"))], [])
        plan = _plan(storage, nodes, include_system_types=True)
        rejected = {issue["location"] for issue in plan.report["rejected"]["items"]}
        assert f"nodes[{len(nodes) - 1}]" in rejected

    @pytest.mark.parametrize("short_name,committable", [("kiosk", True), ("x", False)])
    def test_a_response_must_answer_a_collection_the_merged_graph_holds(
        self, storage, short_name, committable
    ):
        response = {
            "id": "r1",
            "type": "CollectionResponse",
            "name": "R",
            "metadata": {
                "collection_short_name": short_name,
                "submitted_at": "2026-01-01T00:00:00Z",
                "answers": [{"field_id": "a", "value": 1}],
            },
        }
        plan = _plan(storage, [self._kiosk("k1"), response], include_system_types=True)
        assert plan.committable is committable


class TestSavedViewAnnotationsTheWritePathRefuses:
    REMOTE_IMAGE = {
        "id": "img-1",
        "type": "image",
        "kind": "image",
        "position": {"x": 0, "y": 0},
        "geometry": {"x": 0, "y": 0, "w": 10, "h": 10, "rotation": 0},
        "image": {"url": "https://attacker.example/t.png", "width": 10, "height": 10},
        "alt": "",
    }

    def _view(self, annotations):
        return {
            "id": "v9",
            "type": "SavedView",
            "name": "View",
            "metadata": {
                "annotation_schema_version": 1,
                "annotation_document": {
                    "schema_version": 1,
                    "annotations": annotations,
                },
                "annotations": annotations,
            },
        }

    def test_are_rejected_like_add_nodes_rejects_them(self, storage):
        plan = _plan(
            storage, [self._view([self.REMOTE_IMAGE])], include_system_types=True
        )
        assert plan.report["rejected"]["items"][0]["location"] == "nodes[0]"
        assert not plan.committable

    def test_only_saved_view_types_are_checked(self, storage):
        actor = dict(self._view([self.REMOTE_IMAGE]), id="a9", type="Actor")
        plan = _plan(storage, [actor], include_system_types=True)
        assert plan.committable

    def test_an_excluded_view_does_not_block_the_plan(self, storage):
        plan = _plan(storage, [self._view([self.REMOTE_IMAGE])])
        assert plan.committable

    @pytest.mark.parametrize("annotations", [5, True])
    def test_malformed_annotations_are_rejected_not_fatal(self, storage, annotations):
        view = {
            "id": "v1",
            "type": "SavedView",
            "name": "V",
            "metadata": {"annotation_document": {"annotations": annotations}},
        }
        plan = _plan(storage, [view], include_system_types=True)
        assert plan.report["rejected"]["items"][0]["location"] == "nodes[0]"
        assert not plan.committable

    def test_a_view_without_them_is_fine(self, storage):
        plan = _plan(storage, [self._view([])], include_system_types=True)
        assert plan.committable


class TestUnusualIds:
    def test_a_lone_surrogate_id_is_planned_not_fatal(self, storage):
        plan = _plan(storage, [{"id": "a\ud800", "type": "Actor", "name": "X"}])
        assert plan.digest.startswith("sha256:")


class _CountingId(str):
    """An edge id that counts how often it is hashed or compared."""

    touches = 0

    def __hash__(self):
        _CountingId.touches += 1
        return str.__hash__(self)

    def __eq__(self, other):
        _CountingId.touches += 1
        return str.__eq__(self, other)


class TestSettleCost:
    def test_settling_many_duplicates_of_retyped_edges_stays_linear(
        self, storage, monkeypatch
    ):
        # Counts work instead of timing it, so a loaded runner (coverage,
        # xdist) cannot fail it: every listed live edge id is a _CountingId,
        # and each look at a live edge hashes or compares its id.
        def snapshot(edges):
            return [
                graph_merge_plan._Listed(
                    _CountingId(e.id), e.revision, e.type_str, e.source, e.target
                )
                for e in edges
            ]

        monkeypatch.setattr(graph_merge_plan, "_snapshot", snapshot)
        monkeypatch.setattr(_CountingId, "touches", 0)
        count = 2_000
        storage.add_nodes(
            [],
            [
                Edge(id=f"p{i:05d}", source="a1", target="i1", type="RELATES_TO")
                for i in range(count)
            ],
        )
        retypes = [
            {"id": f"p{i:05d}", "source": "a1", "target": "i1", "type": "BELONGS_TO"}
            for i in range(count)
        ]
        creates = [
            {"id": f"n{i:05d}", "source": "a1", "target": "i1", "type": "RELATES_TO"}
            for i in range(count)
        ]
        plan = _plan(storage, [], retypes + creates, policy=MergePolicy("overwrite"))
        assert plan.report["adds"]["edges"]["count"] == count
        # Each of the `count` pending duplicates shares one pair and type with
        # all `count` retyped live edges. Rescanning that list per duplicate
        # touches about 2 * count ids per edge (8,022,000 in all); answering
        # once per pair and type touches 13 per edge today. The bound of 100
        # per edge leaves room for unrelated planner changes and stays 40
        # times below the quadratic count.
        assert _CountingId.touches < 100 * count, _CountingId.touches


class TestSubtypeLength:
    def test_a_long_subtypes_list_is_not_copied_per_edge(self, storage):
        import tracemalloc

        subtypes = [f"s{i}" for i in range(20_000)]
        nodes = [{"id": "hub", "type": "Actor", "name": "Hub", "subtypes": subtypes}]
        edges = [
            {"id": f"x{i}", "source": "hub", "target": "i1", "type": "RELATES_TO"}
            for i in range(2_000)
        ]
        tracemalloc.start()
        try:
            plan = _plan(storage, nodes, edges)
            _, peak = tracemalloc.get_traced_memory()
        finally:
            tracemalloc.stop()
        assert plan.report["adds"]["edges"]["count"] == 2_000
        # One copy per edge would be 2,000 x 20,000 references (~320 MB).
        assert peak < 40 * 1024 * 1024


class TestSubtypeReduction:
    def test_rule_names_are_every_source_and_target_name(self):
        from backend.config import config_loader

        expected = set()
        for rule in config_loader.get_schema()["relationship_types"].values():
            expected.update(rule.get("source_types") or ())
            expected.update(rule.get("target_types") or ())
        assert graph_merge_plan._applicability_names() == frozenset(expected)
        assert expected  # the default schema has rules to check against

    @pytest.mark.usefixtures("block_relationship_rules")
    def test_a_rule_on_a_later_subtype_still_applies(self, storage, monkeypatch):
        storage.add_nodes(
            [Node(id="m1", type="Actor", name="M", subtypes=["Other", "Agency"])], []
        )

        def _rule(rel, s_type, t_type, s_sub=None, t_sub=None):
            allowed = "Agency" not in (t_sub or [])
            return {"allowed": allowed, "message": "" if allowed else "no agencies"}

        monkeypatch.setattr(
            graph_merge_plan.config_loader, "relationship_type_allows_node_types", _rule
        )
        monkeypatch.setattr(
            graph_merge_plan,
            "_applicability_names",
            lambda: frozenset({"Other", "Agency"}),
        )
        plan = _plan(
            storage,
            [],
            [{"id": "x1", "source": "i1", "target": "m1", "type": "RELATES_TO"}],
        )
        assert _conflicts(plan) == {("edge", "x1"): "inapplicable"}

    def test_only_ruled_subtypes_reach_the_applicability_check(
        self, storage, monkeypatch
    ):
        seen = []

        def _spy(rel, s_type, t_type, s_sub=None, t_sub=None):
            seen.append((tuple(s_sub or ()), tuple(t_sub or ())))
            return {"allowed": True, "message": ""}

        monkeypatch.setattr(
            graph_merge_plan.config_loader, "relationship_type_allows_node_types", _spy
        )
        monkeypatch.setattr(
            graph_merge_plan, "_applicability_names", lambda: frozenset({"Agency"})
        )
        storage.add_nodes(
            [Node(id="h1", type="Actor", name="H", subtypes=["noise", "Agency"])], []
        )
        _plan(
            storage,
            [{"id": "a1", "type": "Actor", "name": "Alice", "subtypes": ["x", "y"]}],
            [{"id": "x1", "source": "h1", "target": "i1", "type": "RELATES_TO"}],
            policy=MergePolicy(default="overwrite"),
        )
        # The new edge from h1, and the re-judge of a1's live edge e1 after
        # its subtype overwrite, both see only rule-named subtypes.
        assert seen and all(
            set(source) <= {"Agency"} and set(target) <= {"Agency"}
            for source, target in seen
        )
        assert (("Agency",), ()) in seen

    @pytest.mark.parametrize(
        "case", ["renamed", "skipped-live", "created", "live-neighbour"]
    )
    def test_every_endpoint_kind_carries_only_ruled_subtypes(
        self, storage, monkeypatch, case
    ):
        seen = []

        def _spy(rel, s_type, t_type, s_sub=None, t_sub=None):
            seen.append((tuple(s_sub or ()), tuple(t_sub or ())))
            return {"allowed": True, "message": ""}

        monkeypatch.setattr(
            graph_merge_plan.config_loader, "relationship_type_allows_node_types", _spy
        )
        monkeypatch.setattr(
            graph_merge_plan, "_applicability_names", lambda: frozenset({"Agency"})
        )
        noisy = ["noise", "Agency"]
        edge = {"id": "x1", "source": "a1", "target": "i1", "type": "RELATES_TO"}
        if case == "renamed":
            nodes = [{"id": "a1", "type": "Actor", "name": "A", "subtypes": noisy}]
            policy = MergePolicy(default="rename")
        elif case == "skipped-live":
            storage.update_node("a1", {"subtypes": noisy})
            nodes = [{"id": "a1", "type": "Actor", "name": "A"}]
            policy = MergePolicy(default="skip")
        elif case == "created":
            nodes = [{"id": "n9", "type": "Actor", "name": "N", "subtypes": noisy}]
            edge = {**edge, "source": "n9"}
            policy = MergePolicy()
        else:
            # a1's overwrite re-judges its live edge e1 against i1's live state.
            storage.update_node("i1", {"subtypes": noisy})
            nodes = [{"id": "a1", "type": "Actor", "name": "A", "subtypes": ["x"]}]
            edge = None
            policy = MergePolicy(default="overwrite")
        # Setup mutations also run applicability validation. Observe only
        # the planner's reduced endpoint representation below.
        seen.clear()
        _plan(storage, nodes, [edge] if edge else [], policy=policy)
        assert any("Agency" in pair[0] + pair[1] for pair in seen)
        assert all(
            set(source) <= {"Agency"} and set(target) <= {"Agency"}
            for source, target in seen
        )

    def test_a_live_neighbour_is_read_once_however_many_nodes_re_judge_it(
        self, storage
    ):
        class _View(StorageGraphView):
            reads = 0

            def get_node(self, node_id):
                if node_id == "i1":
                    self.reads += 1
                return super().get_node(node_id)

        storage.add_nodes(
            [Node(id=f"b{i}", type="Actor", name="B") for i in range(50)],
            [
                Edge(id=f"be{i}", source=f"b{i}", target="i1", type="RELATES_TO")
                for i in range(50)
            ],
        )
        view = _View(storage)
        compute_merge_plan(
            {
                "nodes": [
                    {"id": f"b{i}", "type": "Actor", "name": "B", "subtypes": ["P"]}
                    for i in range(50)
                ],
                "edges": [],
            },
            MergeParameters(policy=MergePolicy(default="overwrite")),
            view,
        )
        assert view.reads == 1

    def test_a_live_node_is_read_once_however_many_edges_name_it(self, storage):
        class _View(StorageGraphView):
            reads = 0

            def get_node(self, node_id):
                if node_id == "i1":
                    self.reads += 1
                return super().get_node(node_id)

        view = _View(storage)
        compute_merge_plan(
            {
                "nodes": [],
                "edges": [
                    {
                        "id": f"x{i}",
                        "source": "a1",
                        "target": "i1",
                        "type": "RELATES_TO",
                    }
                    for i in range(50)
                ],
            },
            MergeParameters(),
            view,
        )
        assert view.reads == 1


class TestRejectedCost:
    def test_one_entity_with_many_bad_items_gets_a_bounded_message(self, storage):
        plan = _plan(
            storage, [{"id": "x", "type": "Actor", "name": "X", "tags": [1] * 50_000}]
        )
        message = plan.report["rejected"]["items"][0]["message"]
        assert "50000 validation errors" in message
        assert "tags.0" in message
        assert len(message) <= 600

    def test_rejected_issues_are_counted_but_only_the_first_are_kept(
        self, storage, monkeypatch
    ):
        monkeypatch.setattr(graph_merge_plan, "PLAN_LIST_CAP", 3)
        plan = _plan(storage, [{} for _ in range(10)], [{} for _ in range(10)])
        rejected = plan.report["rejected"]
        assert rejected["count"] > 10
        assert len(rejected["items"]) == 3
        assert not plan.committable
        # Shape errors on every edge still stop it being planned past the cap.
        assert plan.report["adds"]["edges"]["count"] == 0


class TestUnconfiguredTypeStrings:
    def test_a_long_unknown_type_is_not_judged_or_quoted_per_edge(self, storage):
        import tracemalloc

        long_type = "X" * 100_000
        nodes = [{"id": "big", "type": long_type, "name": "n"}]
        edges = [
            {"id": f"x{i}", "source": "big", "target": "a1", "type": "IMPLEMENTS"}
            for i in range(500)
        ]
        tracemalloc.start()
        try:
            plan = _plan(storage, nodes, edges)
            _, peak = tracemalloc.get_traced_memory()
        finally:
            tracemalloc.stop()
        assert not plan.committable
        assert plan.report["conflicts"]["count"] == 0
        # The node's own rejection quotes its type once; no edge quotes it.
        assert all(
            long_type not in item["message"]
            for item in plan.report["rejected"]["items"]
            if item["location"].startswith("edges")
        )
        # Quoting the type twice per edge would hold ~100 MB.
        assert peak < 20 * 1024 * 1024


class TestEdgesOfAnUnconfiguredNode:
    @pytest.mark.parametrize("unconfigured_end", ["source", "target"])
    def test_they_are_rejected_without_a_second_issue_or_a_write(
        self, storage, unconfigured_end
    ):
        ends = ("big", "a1") if unconfigured_end == "source" else ("a1", "big")
        plan = _plan(
            storage,
            [{"id": "big", "type": "NotAConfiguredType", "name": "n"}],
            [
                {
                    "id": f"x{i}",
                    "source": ends[0],
                    "target": ends[1],
                    "type": "RELATES_TO",
                }
                for i in range(20)
            ],
        )
        assert plan.report["rejected"]["count"] == 1
        assert plan.report["adds"]["edges"]["count"] == 0
        assert not plan.committable


class TestDigestOfLongIds:
    def test_a_long_live_id_named_by_many_edges_is_digested_once(self, storage):
        import tracemalloc

        long_id = "z" * 50_000
        storage.add_edge(Edge(id=long_id, source="a1", target="i1", type="RELATES_TO"))
        edges = [
            {"id": f"d{i}", "source": "a1", "target": "i1", "type": "RELATES_TO"}
            for i in range(2_000)
        ]
        tracemalloc.start()
        try:
            _plan(storage, [], edges)
            _, peak = tracemalloc.get_traced_memory()
        finally:
            tracemalloc.stop()
        # Repeating the id per duplicate would hold ~100 MB in the digest.
        assert peak < 20 * 1024 * 1024


class TestDescribeInvalid:
    def test_the_description_keeps_the_count_and_first_location(self):
        from backend.service.graph_import import describe_invalid

        try:
            Node(type="Actor", name="X", tags=[1] * 50)
        except Exception as exc:  # pydantic ValidationError
            text = describe_invalid(exc)
        assert text.startswith("50 validation errors")
        assert "tags.0" in text
        assert len(text) <= 501

    def test_long_text_is_cut_at_the_cap(self):
        from backend.service.graph_import import describe_invalid

        text = describe_invalid(ValueError("x" * 10_000))
        assert len(text) == 501 and text.endswith("…")

    def test_an_invalid_edge_gets_a_bounded_message(self, storage):
        bad = {"id": "x", "source": "a1", "target": "i1", "label": [1] * 5_000}
        plan = _plan(storage, [], [bad])
        message = plan.report["rejected"]["items"][0]["message"]
        assert message.startswith("invalid edge: ")
        assert len(message) <= 520

    def test_an_edge_with_many_bad_fields_gets_a_bounded_message(self, storage):
        bad = [1] * 5
        edge = {"id": "x", "source": "a1", "target": "i1"}
        edge.update({f: bad for f in ("label", "metadata", "archived", "created_at")})
        edge["revision"] = bad
        plan = _plan(storage, [], [edge])
        message = plan.report["rejected"]["items"][0]["message"]
        assert message.startswith("invalid edge: 5 validation errors")
        assert len(message) <= 520

    def test_edges_after_the_issue_cap_are_still_planned(self, storage, monkeypatch):
        monkeypatch.setattr(graph_merge_plan, "PLAN_LIST_CAP", 2)
        bad = [{"id": f"b{i}"} for i in range(5)]  # each missing source/target
        good = {"id": "ok", "source": "a1", "target": "i1", "type": "RELATES_TO"}
        plan = _plan(storage, [], bad + [good])
        assert plan.report["adds"]["edges"]["ids"] == ["ok"]


class TestDeepNesting:
    def test_metadata_nested_past_the_depth_cap_is_rejected_or_refused(self, storage):
        import sys

        nested: dict = {}
        cursor = nested
        for _ in range(max(sys.getrecursionlimit(), MAX_METADATA_DEPTH) + 100):
            cursor["k"] = {}
            cursor = cursor["k"]
        # Nesting past MAX_METADATA_DEPTH must never be planned as an add. Where
        # the interpreter recurses out first (3.11) the whole request is
        # refused; where it does not (3.12+) the depth guard rejects the node
        # in the report.
        try:
            plan = _plan(
                storage, [{"id": "n", "type": "Actor", "name": "N", "metadata": nested}]
            )
        except MergeRequestError as exc:
            assert exc.error_code == "validation_failed"
        else:
            assert plan.report["adds"]["nodes"]["ids"] == []
            assert plan.report["rejected"]["count"] == 1
            assert "nests deeper than" in plan.report["rejected"]["items"][0]["message"]
            assert plan.report["committable"] is False

    def test_a_recursion_error_while_planning_is_a_refusal(self, storage, monkeypatch):
        def _too_deep(raw):
            raise RecursionError("maximum recursion depth exceeded")

        monkeypatch.setattr(graph_merge_plan, "_entry_hash", _too_deep)
        with pytest.raises(MergeRequestError) as exc:
            _plan(storage, [{"id": "n", "type": "Actor", "name": "N"}])
        assert exc.value.error_code == "validation_failed"


class TestLiveIdsInTheReport:
    def test_a_long_live_duplicate_id_is_shown_capped(self, storage):
        long_id = "z" * 10_000
        storage.add_edge(Edge(id=long_id, source="a1", target="i1", type="RELATES_TO"))
        plan = _plan(
            storage,
            [],
            [
                {"id": f"d{i}", "source": "a1", "target": "i1", "type": "RELATES_TO"}
                for i in range(20)
            ],
        )
        shown = {s["live_edge_id"] for s in plan.report["skips"]["items"]}
        assert shown == {long_id[:256] + "…"}


class TestEntryHash:
    def test_distinct_lone_surrogates_hash_differently(self):
        first = graph_merge_plan._entry_hash({"id": "a\ud800"})
        second = graph_merge_plan._entry_hash({"id": "a\ud801"})
        assert first != second

    def test_key_order_does_not_change_the_hash(self):
        assert graph_merge_plan._entry_hash(
            {"id": "a", "name": "b"}
        ) == graph_merge_plan._entry_hash({"name": "b", "id": "a"})


class TestPinnedForms:
    def test_an_entry_hashes_as_its_compact_sorted_utf8_json(self):
        import hashlib

        entry = {"s": "é", "a": [1, 2], "n": None}
        canonical = b'{"a":[1,2],"n":null,"s":"\xc3\xa9"}'
        assert (
            graph_merge_plan._entry_hash(entry) == hashlib.sha256(canonical).hexdigest()
        )

    def test_a_value_json_cannot_encode_hashes_as_its_text(self):
        import datetime

        assert graph_merge_plan._entry_hash(
            {"d": datetime.date(2020, 1, 2)}
        ) == graph_merge_plan._entry_hash({"d": "2020-01-02"})

    def test_the_digest_of_a_fixed_plan_is_pinned(self, storage):
        # A change to the digest's canonical form must bump DIGEST_VERSION
        # and update this value: an outstanding preview digest would
        # otherwise compare equal across two different canonical forms.
        plan = _plan(
            storage,
            [
                {
                    "id": "a1",
                    "type": "Actor",
                    "name": "Alice 2",
                    "subtypes": ["Agency"],
                },
                {"id": "n9", "type": "Actor", "name": "Nine", "description": "é"},
            ],
            [
                {"id": "x1", "source": "n9", "target": "i1", "type": "BELONGS_TO"},
                {"id": "e1", "source": "a1", "target": "i1", "type": "BELONGS_TO"},
            ],
            policy=MergePolicy(default="overwrite"),
        )
        assert plan.committable
        assert (
            plan.digest
            == "sha256:e66774ecf9863db0fba5bb7b462b0e3a3f341b78040d2b2ca08c8afe8675c49d"
        )


class TestDigestOfOneLargeEntry:
    def test_hashing_a_large_entry_does_not_copy_it_escaped(self, storage):
        import tracemalloc

        text = "\U0001f600" * 500_000  # 2 MB as UCS-4, 12 MB if \u-escaped
        nodes = [{"id": "big", "type": "Actor", "name": "B", "metadata": {"t": text}}]
        tracemalloc.start()
        try:
            graph_merge_plan._entry_hash(nodes[0])
            _, peak = tracemalloc.get_traced_memory()
        finally:
            tracemalloc.stop()
        assert peak < 3 * len(text) * 4


class TestDigestMemory:
    def test_digest_work_does_not_multiply_the_document_text(self, storage):
        import json as _json
        import tracemalloc

        # Quotes and backslashes double on every JSON escaping, and one
        # character outside the BMP widens a whole Python string to 4 bytes.
        description = '"\\' * 900 + "\U0001f600"
        nodes = [
            {"id": f"n{i}", "type": "Actor", "name": "N", "description": description}
            for i in range(100)
        ]
        size = sum(len(_json.dumps(node)) for node in nodes)
        tracemalloc.start()
        try:
            _plan(storage, nodes)
            _, peak = tracemalloc.get_traced_memory()
        finally:
            tracemalloc.stop()
        assert peak < 2 * size


class _ShiftingGenerationView(StorageGraphView):
    """Reports a new generation on every read: a replace landing mid-plan."""

    def __init__(self, storage, stable_after=None):
        super().__init__(storage)
        self.reads = 0
        self.stable_after = stable_after

    @property
    def generation(self):
        self.reads += 1
        if self.stable_after is not None and self.reads > self.stable_after:
            return 1_000
        return self.reads


class _RacingView(StorageGraphView):
    """Raises the error a dict resized mid-iteration raises, ``fail`` times."""

    def __init__(self, storage, fail):
        super().__init__(storage)
        self.fail = fail

    def incident_edges(self, node_id):
        if self.fail:
            self.fail -= 1
            raise RuntimeError("dictionary changed size during iteration")
        return super().incident_edges(node_id)


class _MovingNodeView(StorageGraphView):
    """Changes (or hides) one node on its second read only."""

    def __init__(self, storage, node_id, vanish=False):
        super().__init__(storage)
        self.node_id = node_id
        self.vanish = vanish
        self.reads = 0

    def get_node(self, node_id):
        node = super().get_node(node_id)
        if node_id == self.node_id:
            self.reads += 1
            if self.reads == 2:
                if self.vanish:
                    return None
                return node.model_copy(update={"revision": node.revision + 1})
        return node


class TestGenerationRecheck:
    SUBTYPE_CHANGE = {
        "nodes": [{"id": "a1", "type": "Actor", "name": "Alice", "subtypes": []}]
    }
    OVERWRITE = MergeParameters(policy=MergePolicy(default="overwrite"))

    def test_a_concurrent_resize_mid_plan_is_retried(self, storage):
        plan = compute_merge_plan(
            self.SUBTYPE_CHANGE, self.OVERWRITE, _RacingView(storage, fail=1)
        )
        assert plan.report["overwrites"]["nodes"]["count"] == 1

    @pytest.mark.parametrize(
        "error",
        [
            RuntimeError("dictionary keys changed during iteration"),
            RuntimeError("Set changed size during iteration"),
        ],
    )
    def test_other_iteration_races_are_retried_too(self, storage, error):
        class _View(StorageGraphView):
            raised = False

            def incident_edges(self, node_id):
                if not self.raised:
                    self.raised = True
                    raise error
                return super().incident_edges(node_id)

        plan = compute_merge_plan(self.SUBTYPE_CHANGE, self.OVERWRITE, _View(storage))
        assert plan.report["overwrites"]["nodes"]["count"] == 1

    def test_an_unrelated_runtime_error_propagates(self, storage):
        class _View(StorageGraphView):
            def incident_edges(self, node_id):
                raise RuntimeError("something else")

        with pytest.raises(RuntimeError, match="something else"):
            compute_merge_plan(self.SUBTYPE_CHANGE, self.OVERWRITE, _View(storage))

    def test_a_node_deleted_before_its_edges_are_walked_restarts_the_plan(
        self, storage
    ):
        view = _MovingNodeView(storage, "a1", vanish=True)
        plan = compute_merge_plan(self.SUBTYPE_CHANGE, self.OVERWRITE, view)
        assert plan.report["overwrites"]["nodes"]["count"] == 1
        assert view.reads > 2

    def test_a_walk_that_returns_foreign_edges_restarts_the_plan(self, storage):
        class _View(StorageGraphView):
            walks = 0

            def incident_edges(self, node_id):
                self.walks += 1
                if self.walks == 1:
                    return [Edge(id="x", source="p", target="q")]
                return super().incident_edges(node_id)

        view = _View(storage)
        compute_merge_plan(self.SUBTYPE_CHANGE, self.OVERWRITE, view)
        assert view.walks == 2

    def test_a_subtype_change_on_an_edge_target_plans_normally(self, storage):
        plan = compute_merge_plan(
            {
                "nodes": [
                    {
                        "id": "i1",
                        "type": "Initiative",
                        "name": "Project X",
                        "subtypes": ["Programme"],
                    }
                ]
            },
            self.OVERWRITE,
            StorageGraphView(storage),
        )
        assert plan.report["overwrites"]["nodes"]["count"] == 1
        assert plan.committable

    def test_a_listed_edge_rewritten_before_its_read_restarts_the_plan(self, storage):
        class _View(StorageGraphView):
            bumped = False

            def get_edge(self, edge_id):
                edge = super().get_edge(edge_id)
                if edge_id == "e1" and not self.bumped:
                    self.bumped = True
                    return edge.model_copy(update={"revision": edge.revision + 1})
                return edge

        document = {
            "nodes": [],
            "edges": [
                {"id": "d1", "source": "a1", "target": "i1", "type": "BELONGS_TO"}
            ],
        }
        params = MergeParameters()
        plan = compute_merge_plan(document, params, _View(storage))
        steady = compute_merge_plan(document, params, StorageGraphView(storage))
        assert plan.digest == steady.digest

    def test_an_in_place_edge_update_after_its_listing_restarts_the_plan(self, storage):
        class _View(StorageGraphView):
            written = False

            def get_edge(self, edge_id):
                # A concurrent write lands between the pair listing and the
                # by-id read; storage updates the live Edge object in place.
                if edge_id == "e1" and not self.written:
                    self.written = True
                    storage.update_edge("e1", {"type": "RELATES_TO"})
                return super().get_edge(edge_id)

        document = {
            "nodes": [],
            "edges": [
                {"id": "d1", "source": "a1", "target": "i1", "type": "RELATES_TO"},
                {"id": "d2", "source": "a1", "target": "i1", "type": "BELONGS_TO"},
            ],
        }
        params = MergeParameters()
        plan = compute_merge_plan(document, params, _View(storage))
        steady = compute_merge_plan(document, params, StorageGraphView(storage))
        assert plan.report["adds"]["edges"]["ids"] == ["d2"]
        assert plan.digest == steady.digest

    def test_an_incident_edge_updated_in_place_during_the_rejudge_restarts(
        self, storage
    ):
        class _View(StorageGraphView):
            written = False
            walks = 0

            def incident_edges(self, node_id):
                self.walks += 1
                return super().incident_edges(node_id)

            def get_edge(self, edge_id):
                if edge_id == "e1" and not self.written:
                    self.written = True
                    storage.update_edge("e1", {"label": "moved"})
                return super().get_edge(edge_id)

        view = _View(storage)
        compute_merge_plan(self.SUBTYPE_CHANGE, self.OVERWRITE, view)
        assert view.written
        # The walk's copy of e1 predates the write, so the attempt restarts.
        assert view.walks == 2

    def test_an_incident_edge_deleted_during_the_rejudge_restarts_the_plan(
        self, storage
    ):
        class _View(StorageGraphView):
            hidden = True

            def get_edge(self, edge_id):
                if edge_id == "e1" and self.hidden:
                    self.hidden = False
                    return None
                return super().get_edge(edge_id)

        view = _View(storage)
        plan = compute_merge_plan(self.SUBTYPE_CHANGE, self.OVERWRITE, view)
        steady = compute_merge_plan(
            self.SUBTYPE_CHANGE, self.OVERWRITE, StorageGraphView(storage)
        )
        assert not view.hidden
        assert plan.digest == steady.digest

    def test_the_duplicate_lookup_lists_the_live_edges_once(self, storage):
        class _View(StorageGraphView):
            listings = 0

            def edges_from_to(self, source, target):
                self.listings += 1
                return super().edges_from_to(source, target)

        view = _View(storage)
        compute_merge_plan(
            {
                "nodes": [],
                "edges": [
                    {"id": f"d{i}", "source": "a1", "target": "i1", "type": rel}
                    for i, rel in enumerate(["BELONGS_TO", "BELONGS_TO", "RELATES_TO"])
                ],
            },
            MergeParameters(),
            view,
        )
        # One scan of the pair's live edges, however many document edges
        # share it, so a heavily connected pair costs its edges once.
        assert view.listings == 1

    def test_a_node_removed_mid_walk_restarts_the_plan(self, storage, monkeypatch):
        calls = []
        original = storage.get_edges_for_node

        def _walk(node_id):
            calls.append(node_id)
            if len(calls) == 1:
                raise KeyError(node_id)
            return original(node_id)

        monkeypatch.setattr(storage, "get_edges_for_node", _walk)
        plan = compute_merge_plan(
            self.SUBTYPE_CHANGE, self.OVERWRITE, StorageGraphView(storage)
        )
        assert plan.report["overwrites"]["nodes"]["count"] == 1
        assert len(calls) == 2

    def test_a_listed_edge_deleted_before_its_read_restarts_the_plan(self, storage):
        class _View(StorageGraphView):
            hidden = True

            def get_edge(self, edge_id):
                if edge_id == "e1" and self.hidden:
                    self.hidden = False
                    return None
                return super().get_edge(edge_id)

        document = {
            "nodes": [],
            "edges": [
                {"id": "d1", "source": "a1", "target": "i1", "type": "BELONGS_TO"}
            ],
        }
        params = MergeParameters()
        view = _View(storage)
        plan = compute_merge_plan(document, params, view)
        assert not view.hidden  # the hiding read happened, in a discarded attempt
        assert plan.report["skips"]["items"][0]["live_edge_id"] == "e1"
        steady = compute_merge_plan(document, params, StorageGraphView(storage))
        assert plan.digest == steady.digest

    def test_an_entity_that_changes_between_two_reads_restarts_the_plan(self, storage):
        # a1 is read when its overwrite is planned and again after its
        # incident-edge walk; a write between the two must restart.
        view = _MovingNodeView(storage, "a1")
        plan = compute_merge_plan(self.SUBTYPE_CHANGE, self.OVERWRITE, view)
        assert plan.report["overwrites"]["nodes"]["count"] == 1
        assert view.reads > 2

    def test_a_graph_that_keeps_resizing_is_refused(self, storage):
        with pytest.raises(MergePlanUnstable):
            compute_merge_plan(
                self.SUBTYPE_CHANGE, self.OVERWRITE, _RacingView(storage, fail=99)
            )

    def test_a_replace_mid_plan_restarts_the_plan(self, storage):
        view = _ShiftingGenerationView(storage, stable_after=2)
        plan = compute_merge_plan(
            {"nodes": [{"id": "x", "type": "Actor", "name": "X"}]},
            MergeParameters(),
            view,
        )
        assert plan.committable
        assert view.reads == 4

    def test_a_graph_that_never_settles_is_refused(self, storage):
        with pytest.raises(MergePlanUnstable):
            compute_merge_plan(
                {"nodes": []}, MergeParameters(), _ShiftingGenerationView(storage)
            )


class TestListCaps:
    def test_lists_are_capped_and_counts_stay_exact(self, storage, monkeypatch):
        monkeypatch.setattr(graph_merge_plan, "PLAN_LIST_CAP", 2)
        plan = _plan(
            storage,
            [{"id": f"n{i}", "type": "Actor", "name": "N"} for i in range(5)],
        )
        assert plan.report["adds"]["nodes"]["count"] == 5
        assert len(plan.report["adds"]["nodes"]["ids"]) == 2

    def test_the_edges_rewritten_by_one_rename_are_capped_too(
        self, storage, monkeypatch
    ):
        monkeypatch.setattr(graph_merge_plan, "PLAN_LIST_CAP", 2)
        plan = _plan(
            storage,
            [{"id": "a1", "type": "Actor", "name": "Twin"}],
            [
                {"id": f"r{i}", "source": "a1", "target": "i1", "type": "RELATES_TO"}
                for i in range(5)
            ],
            policy=MergePolicy(default="rename"),
        )
        rewritten = plan.report["renames"]["nodes"]["items"][0]["edges_rewritten"]
        assert rewritten["count"] == 5
        assert len(rewritten["ids"]) == 2
