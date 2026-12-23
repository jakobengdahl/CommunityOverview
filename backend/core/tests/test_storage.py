"""
Unit tests for graph_core storage
"""

import pytest
import tempfile
import threading
import os
import json
import logging

from backend.core import (
    FileGraphPersistenceBackend,
    GraphStorage,
    Node,
    Edge,
    NodeType,
    RelationshipType,
)
from backend.core import storage_search
from backend.core.storage_backends import EntityOperation, ExternalChange


@pytest.fixture
def temp_storage():
    """Create a temporary GraphStorage instance for testing"""
    with tempfile.TemporaryDirectory() as tmpdir:
        json_path = os.path.join(tmpdir, "test_graph.json")
        embeddings_path = os.path.join(tmpdir, "test_embeddings.pkl")
        storage = GraphStorage(json_path=json_path, embeddings_path=embeddings_path)
        yield storage
        # Drain the background ThreadPoolExecutor before the TemporaryDirectory
        # context manager removes tmpdir — otherwise the executor's in-flight
        # write of test_graph.json races with directory deletion (OSError ENOTEMPTY).
        storage.flush()


@pytest.fixture
def storage_with_data(temp_storage):
    """Create a storage instance with sample data"""
    # Add some test nodes
    nodes = [
        Node(
            id="actor-1",
            type=NodeType.ACTOR,
            name="Test Actor 1",
            description="First test actor",
        ),
        Node(
            id="actor-2",
            type=NodeType.ACTOR,
            name="Test Actor 2",
            description="Second test actor",
        ),
        Node(
            id="init-1",
            type=NodeType.INITIATIVE,
            name="Test Initiative",
            description="A test initiative",
        ),
        Node(
            id="theme-1",
            type=NodeType.THEME,
            name="eSam",
            description="eSam collaboration theme",
        ),
    ]

    edges = [
        Edge(
            id="edge-1",
            source="actor-1",
            target="init-1",
            type=RelationshipType.BELONGS_TO,
        ),
        Edge(
            id="edge-2",
            source="actor-2",
            target="init-1",
            type=RelationshipType.RELATES_TO,
        ),
        Edge(
            id="edge-3",
            source="init-1",
            target="theme-1",
            type=RelationshipType.PART_OF,
        ),
    ]

    temp_storage.add_nodes(nodes, edges)
    temp_storage.flush()  # Wait for async save so tests that reload from disk see all data
    return temp_storage


class InMemoryPersistenceBackend:
    """Test backend used to verify GraphStorage persistence delegation."""

    def __init__(self, initial_data=None, default_name="in-memory-graph"):
        self.data = initial_data
        self.default_name_value = default_name
        self.load_calls = 0
        self.save_calls = 0

    def exists(self):
        return self.data is not None

    def load_graph_data(self):
        self.load_calls += 1
        return json.loads(json.dumps(self.data))

    def save_graph_data(self, data):
        self.save_calls += 1
        self.data = json.loads(json.dumps(data))

    def default_graph_name(self):
        return self.default_name_value


class TestGraphStorageInit:
    """Tests for GraphStorage initialization"""

    def test_creates_empty_graph_on_init(self, temp_storage):
        """Test that a new storage starts with empty graph"""
        assert len(temp_storage.nodes) == 0
        assert len(temp_storage.edges) == 0

    def test_creates_json_file(self, temp_storage):
        """Test that JSON file is created"""
        assert temp_storage.json_path.exists()

    def test_loads_existing_graph(self, storage_with_data):
        """Test that storage can reload existing data"""
        json_path = storage_with_data.json_path

        # Create new storage instance pointing to same file
        new_storage = GraphStorage(json_path=str(json_path))

        assert len(new_storage.nodes) == 4
        assert len(new_storage.edges) == 3

    def test_load_skips_edge_with_missing_endpoint(self, storage_log):
        """A stored dangling edge must not make NetworkX invent a blank node."""
        existing = Node(id="present", type=NodeType.ACTOR, name="Present")
        dangling = Edge(
            id="dangling",
            source="present",
            target="absent",
            type=RelationshipType.RELATES_TO,
        )
        backend = InMemoryPersistenceBackend(
            {
                "nodes": [existing.to_dict()],
                "edges": [dangling.to_dict()],
                "metadata": {"version": "1.0", "graph_name": "test"},
            }
        )

        storage = GraphStorage(persistence_backend=backend)

        assert "present" in storage.nodes
        assert "absent" not in storage.nodes
        assert "absent" not in storage.graph
        assert "dangling" not in storage.edges
        assert any(
            "ignoring stored edge dangling" in m for m in storage_log()[logging.WARNING]
        )


class TestGraphStorageCRUD:
    """Tests for CRUD operations"""

    def test_add_single_node(self, temp_storage):
        """Test adding a single node"""
        node = Node(type=NodeType.ACTOR, name="New Actor")
        result = temp_storage.add_nodes([node], [])

        assert result.success is True
        assert len(result.added_node_ids) == 1
        assert temp_storage.get_node(node.id) is not None

    def test_add_node_with_edges(self, temp_storage):
        """Test adding nodes with edges"""
        node1 = Node(id="n1", type=NodeType.ACTOR, name="Actor")
        node2 = Node(id="n2", type=NodeType.INITIATIVE, name="Initiative")
        edge = Edge(source="n1", target="n2", type=RelationshipType.BELONGS_TO)

        result = temp_storage.add_nodes([node1, node2], [edge])

        assert result.success is True
        assert len(result.added_node_ids) == 2
        assert len(result.added_edge_ids) == 1

    @pytest.mark.usefixtures("block_relationship_rules")
    def test_add_edge_rejects_relationship_type_for_wrong_source_type(
        self, temp_storage
    ):
        """Single edge writes enforce directed source/target applicability."""
        actor = Node(id="actor", type=NodeType.ACTOR, name="Actor")
        legislation = Node(id="law", type=NodeType.LEGISLATION, name="Law")
        temp_storage.add_nodes([actor, legislation], [])

        with pytest.raises(ValueError, match="IMPLEMENTS"):
            temp_storage.add_edge(
                Edge(source="actor", target="law", type=RelationshipType.IMPLEMENTS)
            )

        assert len(temp_storage.edges) == 0

    @pytest.mark.usefixtures("block_relationship_rules")
    def test_add_nodes_rejects_relationship_type_for_wrong_target_type(
        self, temp_storage
    ):
        """Batch/import-style writes enforce relationship applicability."""
        initiative = Node(id="initiative", type=NodeType.INITIATIVE, name="Initiative")
        actor = Node(id="actor", type=NodeType.ACTOR, name="Actor")
        edge = Edge(
            source="initiative", target="actor", type=RelationshipType.IMPLEMENTS
        )

        result = temp_storage.add_nodes([initiative, actor], [edge])

        assert result.success is False
        assert "target type 'Actor' is not allowed" in result.message
        assert len(temp_storage.edges) == 0

    @pytest.mark.usefixtures("block_relationship_rules")
    def test_update_edge_rejects_inapplicable_type_change(self, temp_storage):
        """Changing an edge type is blocked when the endpoints do not apply."""
        actor = Node(id="actor", type=NodeType.ACTOR, name="Actor")
        legislation = Node(id="law", type=NodeType.LEGISLATION, name="Law")
        temp_storage.add_nodes([actor, legislation], [])
        edge_id = temp_storage.add_edge(
            Edge(source="actor", target="law", type=RelationshipType.RELATES_TO)
        )

        with pytest.raises(ValueError, match="source type 'Actor' is not allowed"):
            temp_storage.update_edge(edge_id, {"type": "IMPLEMENTS"})

        assert temp_storage.edges[edge_id].type_str == "RELATES_TO"

    def test_relationship_type_without_rules_remains_global(self, temp_storage):
        """Relationship types with no source/target rules preserve legacy behavior."""
        actor = Node(id="actor", type=NodeType.ACTOR, name="Actor")
        initiative = Node(id="initiative", type=NodeType.INITIATIVE, name="Initiative")
        result = temp_storage.add_nodes(
            [actor, initiative],
            [
                Edge(
                    source="actor",
                    target="initiative",
                    type=RelationshipType.BELONGS_TO,
                )
            ],
        )

        assert result.success is True
        assert len(result.added_edge_ids) == 1

    def test_audit_relationship_applicability_reports_legacy_violations(self):
        """Loading legacy data is permissive; the audit reports violations read-only."""
        data = {
            "nodes": [
                {"id": "actor", "type": "Actor", "name": "Actor"},
                {"id": "law", "type": "Legislation", "name": "Law"},
            ],
            "edges": [
                {
                    "id": "legacy-edge",
                    "source": "actor",
                    "target": "law",
                    "type": "IMPLEMENTS",
                }
            ],
            "metadata": {"version": "1.0"},
        }
        storage = GraphStorage(persistence_backend=InMemoryPersistenceBackend(data))

        violations = storage.audit_relationship_applicability()

        assert len(violations) == 1
        assert violations[0]["edge_id"] == "legacy-edge"
        assert "source type 'Actor' is not allowed" in violations[0]["message"]
        assert "legacy-edge" in storage.edges
        storage.flush()

    def test_add_edge_by_name(self, temp_storage):
        """Test that edges can reference nodes by name"""
        node1 = Node(type=NodeType.ACTOR, name="Actor One")
        node2 = Node(type=NodeType.INITIATIVE, name="Initiative One")
        # Edge references nodes by name, not ID
        edge = Edge(
            source="Actor One",
            target="Initiative One",
            type=RelationshipType.BELONGS_TO,
        )

        result = temp_storage.add_nodes([node1, node2], [edge])

        assert result.success is True
        # Verify edge source/target were resolved to IDs
        added_edge = temp_storage.edges[result.added_edge_ids[0]]
        assert added_edge.source == node1.id
        assert added_edge.target == node2.id

    def test_add_duplicate_node_fails(self, storage_with_data):
        """Test that adding a duplicate node ID fails"""
        duplicate = Node(id="actor-1", type=NodeType.ACTOR, name="Duplicate")
        result = storage_with_data.add_nodes([duplicate], [])

        assert result.success is False
        assert "already exists" in result.message

    def test_add_edge_invalid_source_fails(self, temp_storage):
        """Test that adding edge with invalid source fails"""
        node = Node(id="n1", type=NodeType.ACTOR, name="Actor")
        edge = Edge(source="nonexistent", target="n1", type=RelationshipType.RELATES_TO)

        result = temp_storage.add_nodes([node], [edge])

        assert result.success is False
        assert "Source node" in result.message

    @pytest.mark.parametrize("end", ["source", "target"])
    @pytest.mark.parametrize("by_name", [False, True])
    @pytest.mark.parametrize("same_call", [False, True])
    def test_add_nodes_can_refuse_federated_endpoints_atomically(
        self, temp_storage, monkeypatch, end, by_name, same_call
    ):
        """A restricted write refuses resolved reference ids before adding anything."""
        embedded = []
        monkeypatch.setattr(
            temp_storage.vector_store, "update_nodes_embeddings", embedded.append
        )
        reference = Node(id="federated::g2::ref", name="Reference", type="Actor")
        existing = set()
        if not same_call:
            temp_storage.add_nodes([reference], [])
            existing = {reference.id}
            embedded.clear()
        supplied = [reference] if same_call else []
        edge = Edge(source="new", target="new", type="RELATES_TO")
        setattr(edge, end, reference.name if by_name else reference.id)
        result = temp_storage.add_nodes(
            supplied + [Node(id="new", name="New", type="Actor")],
            [edge],
            allow_federated_endpoints=False,
        )
        assert result.success is False
        assert result.added_node_ids == result.added_edge_ids == []
        assert set(temp_storage.nodes) == existing
        assert not temp_storage.edges
        assert embedded == []

        allowed = temp_storage.add_nodes(
            supplied + [Node(id="new", name="New", type="Actor")], [edge]
        )
        assert allowed.success is True
        assert getattr(temp_storage.edges[edge.id], end) == reference.id

    @pytest.mark.parametrize("by_name", [False, True])
    def test_add_nodes_checks_resolved_endpoint_visibility(
        self, temp_storage, monkeypatch, by_name
    ):
        """Storage gives invisible and missing endpoints the same refusal."""
        embedded = []
        monkeypatch.setattr(
            temp_storage.vector_store, "update_nodes_embeddings", embedded.append
        )
        hidden = Node(
            id="hidden", name="Hidden", type="Actor", metadata={"origin_graph_id": "g2"}
        )
        temp_storage.add_nodes([hidden], [])
        embedded.clear()
        results = [
            temp_storage.add_nodes(
                [Node(id="new", name="New", type="Actor")],
                [Edge(source="new", target=endpoint, type="RELATES_TO")],
                node_visible=lambda node: not node.metadata.get("origin_graph_id"),
            )
            for endpoint in (hidden.name if by_name else hidden.id, "missing")
        ]
        assert results[0].success is False
        assert results[0].message == results[1].message
        assert set(temp_storage.nodes) == {hidden.id}
        assert not temp_storage.edges
        assert embedded == []

    def test_add_nodes_checks_endpoint_visibility_under_the_insertion_lock(
        self, temp_storage, monkeypatch
    ):
        """No other thread can change the graph between endpoint check and insert."""
        monkeypatch.setattr(
            temp_storage.vector_store, "update_nodes_embeddings", lambda nodes: None
        )
        temp_storage.add_nodes([Node(id="old", name="Old", type="Actor")], [])
        lock_free_elsewhere = []

        def visible(node):
            def probe():
                acquired = temp_storage._lock.acquire(blocking=False)
                if acquired:
                    temp_storage._lock.release()
                lock_free_elsewhere.append(acquired)

            thread = threading.Thread(target=probe)
            thread.start()
            thread.join()
            return True

        result = temp_storage.add_nodes(
            [Node(id="new", name="New", type="Actor")],
            [Edge(source="new", target="old", type="RELATES_TO")],
            node_visible=visible,
        )
        assert result.success is True
        assert lock_free_elsewhere == [False]

    @pytest.mark.parametrize("hidden_first", [False, True])
    def test_add_nodes_checks_the_same_duplicate_named_endpoint_it_inserts(
        self, temp_storage, monkeypatch, hidden_first
    ):
        """Visibility is checked on the node a duplicate name later resolves to."""
        monkeypatch.setattr(
            temp_storage.vector_store, "update_nodes_embeddings", lambda nodes: None
        )
        visible = Node(id="visible", name="Dup", type="Actor")
        hidden = Node(
            id="hidden", name="Dup", type="Actor", metadata={"origin_graph_id": "g2"}
        )
        temp_storage.add_nodes(
            [hidden, visible] if hidden_first else [visible, hidden], []
        )
        result = temp_storage.add_nodes(
            [Node(id="new", name="New", type="Actor")],
            [Edge(source="new", target="Dup", type="RELATES_TO")],
            node_visible=lambda node: not node.metadata.get("origin_graph_id"),
        )
        # The later duplicate wins name resolution; the check must follow it.
        assert result.success is hidden_first
        if result.success:
            assert temp_storage.edges[result.added_edge_ids[0]].target == "visible"
        else:
            assert set(temp_storage.nodes) == {"visible", "hidden"}
            assert not temp_storage.edges

    def test_get_node(self, storage_with_data):
        """Test getting a node by ID"""
        node = storage_with_data.get_node("actor-1")

        assert node is not None
        assert node.name == "Test Actor 1"

    def test_get_node_not_found(self, storage_with_data):
        """Test getting a non-existent node returns None"""
        node = storage_with_data.get_node("nonexistent")
        assert node is None

    def test_get_all_nodes(self, storage_with_data):
        """Test getting all nodes"""
        nodes = storage_with_data.get_all_nodes()
        assert len(nodes) == 4

    def test_get_all_edges(self, storage_with_data):
        """Test getting all edges"""
        edges = storage_with_data.get_all_edges()
        assert len(edges) == 3

    def test_update_node(self, storage_with_data):
        """Test updating a node"""
        updated = storage_with_data.update_node(
            "actor-1", {"description": "Updated description", "tags": ["new-tag"]}
        )

        assert updated is not None
        assert updated.description == "Updated description"
        assert "new-tag" in updated.tags

    def test_update_node_not_found(self, storage_with_data):
        """Test updating non-existent node returns None"""
        result = storage_with_data.update_node("nonexistent", {"name": "New"})
        assert result is None

    def test_update_node_replaces_metadata_by_default(self, storage_with_data):
        """Legacy default: an explicit metadata dict replaces the whole object."""
        storage_with_data.update_node("actor-1", {"metadata": {"a": 1, "b": 2}})
        updated = storage_with_data.update_node("actor-1", {"metadata": {"a": 9}})
        assert updated.metadata == {"a": 9}

    def test_update_node_metadata_merge_keeps_other_keys(self, storage_with_data):
        """Merge mode updates a single key without dropping the rest."""
        storage_with_data.update_node("actor-1", {"metadata": {"a": 1, "b": 2}})
        updated = storage_with_data.update_node(
            "actor-1", {"metadata": {"a": 9}}, metadata_merge=True
        )
        assert updated.metadata == {"a": 9, "b": 2}

    def test_update_node_metadata_merge_removes_key_with_none(self, storage_with_data):
        """Merge mode: a null value removes just that key (RFC 7386)."""
        storage_with_data.update_node("actor-1", {"metadata": {"a": 1, "b": 2}})
        updated = storage_with_data.update_node(
            "actor-1", {"metadata": {"a": None}}, metadata_merge=True
        )
        assert updated.metadata == {"b": 2}

    def test_update_node_metadata_merge_removes_extra_field_with_none(
        self, storage_with_data
    ):
        """Merge mode applies null-deletion to schema-extra fields too, not just
        the metadata dict — the consistency the docstring/docs promise."""
        storage_with_data.update_node("actor-1", {"metadata": {"a": 1}})
        # `custom_field` is a schema-extra key folded into metadata.
        storage_with_data.update_node(
            "actor-1", {"custom_field": "keep"}, metadata_merge=True
        )
        updated = storage_with_data.update_node(
            "actor-1", {"custom_field": None}, metadata_merge=True
        )
        assert "custom_field" not in updated.metadata
        assert updated.metadata == {"a": 1}

    def test_update_node_metadata_none_rejected_in_replace_mode(
        self, storage_with_data
    ):
        """Default replace path: metadata=None with no extra fields is rejected by
        model validation, exactly as before merge mode existed (no silent blank)."""
        with pytest.raises(ValueError):
            storage_with_data.update_node("actor-1", {"metadata": None})

    def test_update_node_optimistic_concurrency_accepts_fresh(self, storage_with_data):
        """A write whose expected_updated_at still matches is accepted."""
        node = storage_with_data.get_node("actor-1")
        fresh = node.updated_at.isoformat()
        updated = storage_with_data.update_node(
            "actor-1", {"summary": "ok"}, expected_updated_at=fresh
        )
        assert updated is not None
        assert updated.summary == "ok"

    def test_update_node_optimistic_concurrency_rejects_stale(self, storage_with_data):
        """A write whose expected_updated_at is stale raises StaleUpdateError."""
        from backend.core import StaleUpdateError

        node = storage_with_data.get_node("actor-1")
        stale = node.updated_at.isoformat()
        # A concurrent write advances updated_at.
        storage_with_data.update_node("actor-1", {"summary": "first"})
        with pytest.raises(StaleUpdateError):
            storage_with_data.update_node(
                "actor-1", {"summary": "second"}, expected_updated_at=stale
            )
        # The stale write must not have applied.
        assert storage_with_data.get_node("actor-1").summary == "first"

    def test_delete_node(self, storage_with_data):
        """Test deleting a node"""
        result = storage_with_data.delete_nodes(["actor-1"], confirmed=True)

        assert result.success is True
        assert "actor-1" in result.deleted_node_ids
        assert storage_with_data.get_node("actor-1") is None
        # Edge should also be deleted
        assert "edge-1" in result.affected_edge_ids

    def test_delete_node_requires_confirmation(self, storage_with_data):
        """Test that deletion requires confirmation"""
        result = storage_with_data.delete_nodes(["actor-1"], confirmed=False)

        assert result.success is False
        assert "confirmed" in result.message.lower()
        # Node should still exist
        assert storage_with_data.get_node("actor-1") is not None

    def test_delete_edge(self, storage_with_data):
        """Test deleting a single edge."""
        deleted = storage_with_data.delete_edge("edge-1")

        assert deleted is True
        assert "edge-1" not in storage_with_data.edges

    def test_delete_edges_bulk(self, storage_with_data):
        """Test deleting multiple edges in one call."""
        result = storage_with_data.delete_edges(["edge-1", "edge-2"])

        assert result.success is True
        assert set(result.deleted_edge_ids) == {"edge-1", "edge-2"}
        assert "edge-1" not in storage_with_data.edges
        assert "edge-2" not in storage_with_data.edges

    def test_delete_max_10_nodes(self, storage_with_data):
        """Test that max 10 nodes can be deleted at once"""
        node_ids = [f"node-{i}" for i in range(15)]
        result = storage_with_data.delete_nodes(node_ids, confirmed=True)

        assert result.success is False
        assert "Max 10" in result.message


def _without_generation(monkeypatch, storage):
    """Make embedding generation unavailable, as in an env with no model."""

    def no_generation(nodes):
        raise RuntimeError("no embedding model")

    monkeypatch.setattr(storage.vector_store, "update_nodes_embeddings", no_generation)


class TestRejectedAddNodesLeavesNoInlineVector:
    """A rejected add_nodes keeps whatever landed before the rejection, and a
    node that landed must hold its supplied vector in the index, never on the
    object: every later event builds its payload from that object, and the
    event path has no by-name filter for `embedding`."""

    @staticmethod
    def _events(storage):
        seen = []
        storage.add_system_listener(seen.append)
        return seen

    @pytest.mark.parametrize("repeat_existing", [False, True])
    def test_a_landed_node_carries_no_embedding_into_later_events(
        self, temp_storage, repeat_existing
    ):
        if repeat_existing:
            temp_storage.add_nodes(
                [Node(id="old", type=NodeType.ACTOR, name="Old")], []
            )
        rejected_id = "old" if repeat_existing else "a"
        result = temp_storage.add_nodes(
            [
                Node(id="a", type=NodeType.ACTOR, name="Alpha", embedding=[0.25, 0.5]),
                Node(id=rejected_id, type=NodeType.ACTOR, name="Again"),
            ],
            [],
        )
        assert result.success is False
        assert temp_storage.get_node("a") is not None
        seen = self._events(temp_storage)

        temp_storage.update_node("a", {"description": "changed"})

        [event] = [e for e in seen if e.entity.id == "a"]
        assert (event.entity.before or {}).get("embedding") is None
        assert (event.entity.after or {}).get("embedding") is None

    def test_a_landed_node_keeps_its_supplied_vector(self, temp_storage, monkeypatch):
        _without_generation(monkeypatch, temp_storage)
        temp_storage.add_nodes(
            [
                Node(id="a", type=NodeType.ACTOR, name="Alpha", embedding=[0.25, 0.5]),
                Node(id="a", type=NodeType.ACTOR, name="Again"),
            ],
            [],
        )

        assert temp_storage.get_node("a").embedding is None
        assert temp_storage.vector_store.get_vector_list("a") == pytest.approx(
            [0.25, 0.5]
        )

    def test_an_external_upsert_of_a_landed_node_emits_no_embedding(self, temp_storage):
        temp_storage.add_nodes(
            [
                Node(id="a", type=NodeType.ACTOR, name="Alpha", embedding=[0.25, 0.5]),
                Node(id="a", type=NodeType.ACTOR, name="Again"),
            ],
            [],
        )
        temp_storage.flush()
        seen = self._events(temp_storage)
        payload = temp_storage.get_node("a").to_dict()
        payload.update(name="Renamed", updated_at="2999-01-01T00:00:00+00:00")

        temp_storage.apply_external_change(
            ExternalChange.entities([EntityOperation.upsert_node(payload)])
        )

        [event] = [e for e in seen if e.entity.id == "a"]
        assert event.entity.before is not None
        assert event.entity.before.get("embedding") is None

    @staticmethod
    def _raise_on_second_node(monkeypatch, storage):
        build = storage._build_match_fields

        def build_or_raise(node):
            if node.id == "boom":
                raise RuntimeError("index build failed")
            return build(node)

        monkeypatch.setattr(storage, "_build_match_fields", build_or_raise)

    def test_a_raise_mid_batch_settles_the_landed_vector(
        self, temp_storage, monkeypatch
    ):
        _without_generation(monkeypatch, temp_storage)
        self._raise_on_second_node(monkeypatch, temp_storage)

        result = temp_storage.add_nodes(
            [
                Node(id="a", type=NodeType.ACTOR, name="Alpha", embedding=[0.25, 0.5]),
                Node(id="boom", type=NodeType.ACTOR, name="Boom"),
            ],
            [],
        )

        assert result.success is False
        assert temp_storage.get_node("a").embedding is None
        assert temp_storage.vector_store.get_vector_list("a") == pytest.approx(
            [0.25, 0.5]
        )

    def test_a_failed_adoption_still_strips_the_landed_node(
        self, temp_storage, monkeypatch
    ):
        def refuse(nodes):
            raise RuntimeError("index unavailable")

        monkeypatch.setattr(temp_storage, "_adopt_supplied_vectors", refuse)

        result = temp_storage.add_nodes(
            [
                Node(id="a", type=NodeType.ACTOR, name="Alpha", embedding=[0.25, 0.5]),
                Node(id="a", type=NodeType.ACTOR, name="Again"),
            ],
            [],
        )
        assert result.success is False
        assert temp_storage.get_node("a").embedding is None
        seen = self._events(temp_storage)

        temp_storage.update_node("a", {"description": "changed"})

        [event] = [e for e in seen if e.entity.id == "a"]
        assert (event.entity.before or {}).get("embedding") is None
        assert (event.entity.after or {}).get("embedding") is None

    @pytest.mark.parametrize("failure", ["duplicate_id", "raise"])
    def test_the_settled_vector_survives_a_reload(
        self, temp_storage, monkeypatch, failure
    ):
        _without_generation(monkeypatch, temp_storage)
        if failure == "raise":
            self._raise_on_second_node(monkeypatch, temp_storage)
        second_id = "a" if failure == "duplicate_id" else "boom"

        result = temp_storage.add_nodes(
            [
                Node(id="a", type=NodeType.ACTOR, name="Alpha", embedding=[0.25, 0.5]),
                Node(id=second_id, type=NodeType.ACTOR, name="Second"),
            ],
            [],
        )
        assert result.success is False
        temp_storage.flush()

        reloaded = GraphStorage(
            json_path=str(temp_storage.json_path),
            embeddings_path=str(temp_storage._embedding_sidecar.path),
        )

        assert reloaded.get_node("a") is not None
        assert reloaded.vector_store.get_vector_list("a") == pytest.approx([0.25, 0.5])

    def test_settling_after_a_successful_adoption_keeps_the_vector(
        self, temp_storage, monkeypatch
    ):
        _without_generation(monkeypatch, temp_storage)

        result = temp_storage.add_nodes(
            [Node(id="a", type=NodeType.ACTOR, name="Alpha", embedding=[0.25, 0.5])],
            [Edge(source="a", target="missing", type=RelationshipType.RELATES_TO)],
        )

        assert result.success is False
        assert "does not exist" in result.message
        assert temp_storage.get_node("a").embedding is None
        assert temp_storage.vector_store.get_vector_list("a") == pytest.approx(
            [0.25, 0.5]
        )

    def test_every_landed_vector_in_a_batch_is_settled(self, temp_storage, monkeypatch):
        _without_generation(monkeypatch, temp_storage)
        result = temp_storage.add_nodes(
            [
                Node(id="a", type=NodeType.ACTOR, name="Alpha", embedding=[0.25, 0.5]),
                Node(id="b", type=NodeType.ACTOR, name="Beta", embedding=[0.75, 1.0]),
                Node(id="a", type=NodeType.ACTOR, name="Again"),
            ],
            [],
        )

        assert result.success is False
        for node_id, vector in (("a", [0.25, 0.5]), ("b", [0.75, 1.0])):
            assert temp_storage.get_node(node_id).embedding is None
            assert temp_storage.vector_store.get_vector_list(node_id) == pytest.approx(
                vector
            )

    def test_a_supplied_vector_replaces_an_orphan_index_vector_for_a_new_id(
        self, temp_storage, monkeypatch
    ):
        _without_generation(monkeypatch, temp_storage)
        temp_storage.vector_store.load_vectors({"a": [0.75, 1.0]})

        result = temp_storage.add_nodes(
            [
                Node(id="a", type=NodeType.ACTOR, name="Alpha", embedding=[0.25, 0.5]),
                Node(id="a", type=NodeType.ACTOR, name="Again"),
            ],
            [],
        )

        assert result.success is False
        assert temp_storage.get_node("a").embedding is None
        assert temp_storage.vector_store.get_vector_list("a") == pytest.approx(
            [0.25, 0.5]
        )


class TestAdoptionKeepsVectorsIfTheIndexRaises:
    """A supplied vector's only copy is the node object until the index export
    and load have returned, so a raise there must not take it off the node
    first - not even one the index would have refused for its width."""

    @pytest.mark.parametrize("failing", ["export_vectors", "load_vectors"])
    def test_a_raise_in_the_index_leaves_the_vector_on_the_node(
        self, temp_storage, monkeypatch, failing
    ):
        def fail(*args, **kwargs):
            raise RuntimeError(f"{failing} failed")

        monkeypatch.setattr(temp_storage.vector_store, failing, fail)
        node = Node(id="a", type=NodeType.ACTOR, name="Alpha", embedding=[0.25, 0.5])

        with pytest.raises(RuntimeError):
            temp_storage._adopt_supplied_vectors([node])

        assert node.embedding == pytest.approx([0.25, 0.5])

    def test_a_transient_load_failure_in_add_nodes_does_not_lose_the_vector(
        self, temp_storage, monkeypatch
    ):
        _without_generation(monkeypatch, temp_storage)
        load = temp_storage.vector_store.load_vectors
        calls = []

        def fail_once(vectors):
            calls.append(vectors)
            if len(calls) == 1:
                raise RuntimeError("load failed")
            load(vectors)

        monkeypatch.setattr(temp_storage.vector_store, "load_vectors", fail_once)

        result = temp_storage.add_nodes(
            [Node(id="a", type=NodeType.ACTOR, name="Alpha", embedding=[0.25, 0.5])],
            [],
        )

        assert result.success is False
        assert "load failed" in result.message
        assert temp_storage.get_node("a") is not None
        assert len(calls) == 2
        assert temp_storage.get_node("a").embedding is None
        assert temp_storage.vector_store.get_vector_list("a") == pytest.approx(
            [0.25, 0.5]
        )

    @pytest.mark.parametrize("failing", ["export_vectors", "load_vectors"])
    def test_a_raise_in_an_anchored_index_leaves_every_vector_on_its_node(
        self, temp_storage, monkeypatch, failing
    ):
        temp_storage.vector_store.load_vectors({"anchor": [1.0, 0.0]})

        def fail(*args, **kwargs):
            raise RuntimeError(f"{failing} failed")

        monkeypatch.setattr(temp_storage.vector_store, failing, fail)
        fits = Node(id="a", type=NodeType.ACTOR, name="Alpha", embedding=[0.25, 0.5])
        too_wide = Node(
            id="b", type=NodeType.ACTOR, name="Beta", embedding=[0.1, 0.2, 0.3]
        )

        with pytest.raises(RuntimeError):
            temp_storage._adopt_supplied_vectors([fits, too_wide])

        assert fits.embedding == pytest.approx([0.25, 0.5])
        assert too_wide.embedding == pytest.approx([0.1, 0.2, 0.3])


class TestFailedAddNodesGeneratesLandedVectors:
    """A node that lands in a failed add_nodes stays and is persisted, so it
    gets a generated vector exactly as on success - once per call, and never
    at the cost of the failure result the caller is owed."""

    @staticmethod
    def _recording_generation(monkeypatch, storage, fail=False):
        calls = []

        def generate(nodes):
            calls.append([node.id for node in nodes])
            if fail:
                raise RuntimeError("no embedding model")
            storage.vector_store.absorb_embeddings(
                {node.id: [1.0, float(len(node.id))] for node in nodes}
            )

        monkeypatch.setattr(storage.vector_store, "update_nodes_embeddings", generate)
        return calls

    @staticmethod
    def _add_existing(storage, monkeypatch):
        monkeypatch.setattr(
            storage.vector_store, "update_nodes_embeddings", lambda nodes: None
        )
        assert storage.add_nodes(
            [Node(id="old", type=NodeType.ACTOR, name="Old")], []
        ).success
        monkeypatch.undo()

    @staticmethod
    def _raise_on_node(monkeypatch, storage, node_id):
        build = storage._build_match_fields

        def build_or_raise(node):
            if node.id == node_id:
                raise RuntimeError("index build failed")
            return build(node)

        monkeypatch.setattr(storage, "_build_match_fields", build_or_raise)

    @pytest.mark.parametrize("exit_kind", ["failure", "success"])
    def test_a_generated_vector_wins_over_a_supplied_one(
        self, temp_storage, monkeypatch, exit_kind
    ):
        self._add_existing(temp_storage, monkeypatch)
        calls = self._recording_generation(monkeypatch, temp_storage)
        landed = Node(id="a", type=NodeType.ACTOR, name="Alpha", embedding=[0.25, 0.5])
        batch = [landed]
        if exit_kind == "failure":
            batch.append(Node(id="old", type=NodeType.ACTOR, name="Again"))

        result = temp_storage.add_nodes(batch, [])

        assert result.success is (exit_kind == "success")
        assert calls == [["a"]]
        assert landed.embedding is None
        assert temp_storage.vector_store.get_vector_list("a") == pytest.approx(
            [1.0, 1.0]
        )

    def test_a_rejected_duplicate_id_still_generates_for_the_landed_nodes(
        self, temp_storage, monkeypatch
    ):
        self._add_existing(temp_storage, monkeypatch)
        calls = self._recording_generation(monkeypatch, temp_storage)

        result = temp_storage.add_nodes(
            [
                Node(id="a", type=NodeType.ACTOR, name="Alpha"),
                Node(id="bb", type=NodeType.ACTOR, name="Beta"),
                Node(id="old", type=NodeType.ACTOR, name="Again"),
            ],
            [],
        )

        assert result.success is False
        assert "already exists" in result.message
        assert calls == [["a", "bb"]]
        assert temp_storage.vector_store.get_vector_list("a") == pytest.approx(
            [1.0, 1.0]
        )
        assert temp_storage.vector_store.get_vector_list("bb") == pytest.approx(
            [1.0, 2.0]
        )
        assert temp_storage.vector_store.get_vector_list("old") is None

    def test_a_raise_mid_batch_still_generates_for_the_landed_nodes(
        self, temp_storage, monkeypatch
    ):
        calls = self._recording_generation(monkeypatch, temp_storage)
        self._raise_on_node(monkeypatch, temp_storage, "boom")

        result = temp_storage.add_nodes(
            [
                Node(id="a", type=NodeType.ACTOR, name="Alpha"),
                Node(id="boom", type=NodeType.ACTOR, name="Boom"),
            ],
            [],
        )

        assert result.success is False
        assert "index build failed" in result.message
        assert calls == [["a"]]
        assert temp_storage.vector_store.get_vector_list("a") == pytest.approx(
            [1.0, 1.0]
        )

    def test_a_raise_in_adoption_still_generates_for_the_landed_nodes(
        self, temp_storage, monkeypatch
    ):
        calls = self._recording_generation(monkeypatch, temp_storage)

        def refuse(nodes):
            raise RuntimeError("index unavailable")

        monkeypatch.setattr(temp_storage, "_adopt_supplied_vectors", refuse)

        result = temp_storage.add_nodes(
            [Node(id="a", type=NodeType.ACTOR, name="Alpha")], []
        )

        assert result.success is False
        assert "index unavailable" in result.message
        assert calls == [["a"]]
        assert temp_storage.vector_store.get_vector_list("a") == pytest.approx(
            [1.0, 1.0]
        )

    @pytest.mark.parametrize("edge_failure", ["missing_endpoint", "duplicate_id"])
    def test_an_edge_failure_does_not_generate_a_second_time(
        self, temp_storage, monkeypatch, edge_failure
    ):
        self._add_existing(temp_storage, monkeypatch)
        existing = Edge(source="old", target="old", type=RelationshipType.RELATES_TO)
        if edge_failure == "duplicate_id":
            monkeypatch.setattr(
                temp_storage.vector_store, "update_nodes_embeddings", lambda n: None
            )
            assert temp_storage.add_nodes([], [existing]).success
            monkeypatch.undo()
            edge = Edge(
                id=existing.id,
                source="a",
                target="old",
                type=RelationshipType.RELATES_TO,
            )
        else:
            edge = Edge(source="a", target="missing", type=RelationshipType.RELATES_TO)
        calls = self._recording_generation(monkeypatch, temp_storage)

        result = temp_storage.add_nodes(
            [Node(id="a", type=NodeType.ACTOR, name="Alpha")], [edge]
        )

        assert result.success is False
        assert calls == [["a"]]
        assert temp_storage.vector_store.get_vector_list("a") == pytest.approx(
            [1.0, 1.0]
        )

    def test_a_failing_generator_is_called_once_across_an_edge_failure(
        self, temp_storage, monkeypatch
    ):
        self._add_existing(temp_storage, monkeypatch)
        calls = self._recording_generation(monkeypatch, temp_storage, fail=True)

        result = temp_storage.add_nodes(
            [Node(id="a", type=NodeType.ACTOR, name="Alpha")],
            [Edge(source="a", target="missing", type=RelationshipType.RELATES_TO)],
        )

        assert result.success is False
        assert "does not exist" in result.message
        assert calls == [["a"]]
        assert temp_storage.get_node("a") is not None
        assert temp_storage.get_node("a").embedding is None
        assert temp_storage.vector_store.get_vector_list("a") is None

    def test_a_generation_failure_on_a_failed_add_keeps_its_result(
        self, temp_storage, monkeypatch
    ):
        self._add_existing(temp_storage, monkeypatch)
        calls = self._recording_generation(monkeypatch, temp_storage, fail=True)

        result = temp_storage.add_nodes(
            [
                Node(id="a", type=NodeType.ACTOR, name="Alpha"),
                Node(id="old", type=NodeType.ACTOR, name="Again"),
            ],
            [],
        )

        assert result.success is False
        assert result.message == "Node with ID old already exists"
        assert calls == [["a"]]
        assert temp_storage.get_node("a") is not None
        assert temp_storage.vector_store.get_vector_list("a") is None

    def test_a_first_node_rejected_generates_nothing(self, temp_storage, monkeypatch):
        self._add_existing(temp_storage, monkeypatch)
        calls = self._recording_generation(monkeypatch, temp_storage)

        result = temp_storage.add_nodes(
            [Node(id="old", type=NodeType.ACTOR, name="Again")], []
        )

        assert result.success is False
        assert calls == []


class TestAdoptionSettlesSuppliedVectors:
    """On success every supplied vector leaves its node: the index holds the
    ones it accepts, and the ones it cannot use are cleared rather than left
    for later events to carry."""

    @pytest.mark.parametrize("unusable", [[0.1, 0.2, 0.3], []])
    def test_an_unusable_vector_is_cleared_from_the_node(
        self, temp_storage, monkeypatch, unusable
    ):
        _without_generation(monkeypatch, temp_storage)
        temp_storage.vector_store.load_vectors({"anchor": [1.0, 0.0]})

        result = temp_storage.add_nodes(
            [Node(id="b", type=NodeType.ACTOR, name="Beta", embedding=unusable)],
            [],
        )

        assert result.success is True
        assert temp_storage.get_node("b").embedding is None
        assert temp_storage.vector_store.get_vector_list("b") is None
        assert temp_storage.vector_store.get_vector_list("anchor") == pytest.approx(
            [1.0, 0.0]
        )

    @pytest.mark.parametrize("order", [("z", "y", "b"), ("b", "z", "y")])
    def test_a_zero_length_vector_does_not_block_the_rest_of_the_batch(
        self, temp_storage, monkeypatch, order
    ):
        # Zero-length vectors outnumber the real one, so without the filter
        # they would set the width whatever the tie-break or node order.
        _without_generation(monkeypatch, temp_storage)
        vectors = {"z": [], "y": [], "b": [0.1, 0.2]}

        result = temp_storage.add_nodes(
            [
                Node(
                    id=node_id,
                    type=NodeType.ACTOR,
                    name=node_id,
                    embedding=vectors[node_id],
                )
                for node_id in order
            ],
            [],
        )

        assert result.success is True
        assert temp_storage.vector_store.get_vector_list("b") == pytest.approx(
            [0.1, 0.2]
        )
        for node_id in order:
            assert temp_storage.get_node(node_id).embedding is None
        for node_id in ("z", "y"):
            assert temp_storage.vector_store.get_vector_list(node_id) is None

    @pytest.mark.parametrize("order", [("z", "b"), ("b", "z")])
    def test_a_zero_length_vector_does_not_win_a_width_tie(
        self, temp_storage, monkeypatch, order
    ):
        # One zero-length vector against one real one ties on count, so without
        # the filter the width seen first would decide the batch.
        _without_generation(monkeypatch, temp_storage)
        vectors = {"z": [], "b": [0.1, 0.2]}

        result = temp_storage.add_nodes(
            [
                Node(
                    id=node_id,
                    type=NodeType.ACTOR,
                    name=node_id,
                    embedding=vectors[node_id],
                )
                for node_id in order
            ],
            [],
        )

        assert result.success is True
        assert temp_storage.vector_store.get_vector_list("b") == pytest.approx(
            [0.1, 0.2]
        )
        assert temp_storage.vector_store.get_vector_list("z") is None
        for node_id in order:
            assert temp_storage.get_node(node_id).embedding is None

    def test_a_supplied_vector_replaces_an_orphan_index_vector_for_a_new_id(
        self, temp_storage, monkeypatch
    ):
        _without_generation(monkeypatch, temp_storage)
        temp_storage.vector_store.load_vectors({"a": [0.75, 1.0]})

        result = temp_storage.add_nodes(
            [Node(id="a", type=NodeType.ACTOR, name="Alpha", embedding=[0.25, 0.5])],
            [],
        )

        assert result.success is True
        assert temp_storage.get_node("a").embedding is None
        assert temp_storage.vector_store.get_vector_list("a") == pytest.approx(
            [0.25, 0.5]
        )

    def test_nodes_passed_as_an_iterator_are_adopted_and_cleared(self, temp_storage):
        node = Node(id="a", type=NodeType.ACTOR, name="Alpha", embedding=[0.25, 0.5])

        temp_storage._adopt_supplied_vectors(iter([node]))

        assert node.embedding is None
        assert temp_storage.vector_store.get_vector_list("a") == pytest.approx(
            [0.25, 0.5]
        )


class TestGraphStorageSearch:
    """Tests for search functionality"""

    def test_search_by_name(self, storage_with_data):
        """Test searching nodes by name"""
        results = storage_with_data.search_nodes("Test Actor 1")

        assert len(results) >= 1
        assert any(n.name == "Test Actor 1" for n in results)

    def test_search_by_description(self, storage_with_data):
        """Test searching nodes by description"""
        results = storage_with_data.search_nodes("First test actor")

        assert len(results) >= 1
        assert any(n.id == "actor-1" for n in results)

    def test_search_filter_by_type(self, storage_with_data):
        """Test filtering search by node type"""
        results = storage_with_data.search_nodes("Test", node_types=[NodeType.ACTOR])

        assert len(results) >= 1
        assert all(n.type == NodeType.ACTOR for n in results)

    def test_search_wildcard_returns_all(self, storage_with_data):
        """Test that empty query returns all nodes"""
        results = storage_with_data.search_nodes("")

        assert len(results) == 4

    def test_search_limit(self, storage_with_data):
        """Test search result limit"""
        results = storage_with_data.search_nodes("", limit=2)
        assert len(results) <= 2

    def test_search_case_insensitive(self, storage_with_data):
        """Test that search is case-insensitive"""
        results1 = storage_with_data.search_nodes("TEST ACTOR")
        results2 = storage_with_data.search_nodes("test actor")

        assert len(results1) == len(results2)

    def test_search_matches_alias(self, temp_storage):
        """A node is found when the query matches only one of its aliases."""
        node = Node(
            id="ec",
            type=NodeType.ACTOR,
            name="European Commission",
            aliases=["EC", "EU Commission"],
        )
        temp_storage.add_nodes([node], [])
        results = temp_storage.search_nodes("EU Commission")
        assert any(n.id == "ec" for n in results)

    def test_search_alias_case_insensitive(self, temp_storage):
        """Alias matching ignores case."""
        node = Node(
            id="ec", type=NodeType.ACTOR, name="European Commission", aliases=["EC"]
        )
        temp_storage.add_nodes([node], [])
        assert any(n.id == "ec" for n in temp_storage.search_nodes("ec"))

    def test_update_node_sets_aliases(self, temp_storage):
        """update_node persists aliases and they become searchable."""
        node = Node(id="ec", type=NodeType.ACTOR, name="European Commission")
        temp_storage.add_nodes([node], [])
        temp_storage.update_node("ec", {"aliases": ["EC"]})
        assert temp_storage.nodes["ec"].aliases == ["EC"]
        assert any(n.id == "ec" for n in temp_storage.search_nodes("EC"))

    def test_any_term_caps_distinct_terms_after_ordered_deduplication(
        self, temp_storage
    ):
        """Only the first capped distinct terms participate in any_term matching."""
        cap = storage_search.MAX_ANY_TERM_TERMS
        ordered_terms = [f"term{i:02d}x" for i in range(cap + 1)]
        query = "  " + " \n ".join(
            [ordered_terms[0], ordered_terms[1], ordered_terms[0], *ordered_terms[2:]]
        )
        nodes = [
            Node(
                id="within-cap",
                type=NodeType.THEME,
                name="Within cap",
                description=f"matches {ordered_terms[cap - 1]}",
            ),
            Node(
                id="past-cap",
                type=NodeType.THEME,
                name="Past cap",
                description=f"matches {ordered_terms[cap]}",
            ),
        ]

        temp_storage.add_nodes(nodes, [])
        results = temp_storage.search_nodes(
            query, match_mode=storage_search.MATCH_MODE_ANY_TERM
        )

        assert [node.id for node in results] == ["within-cap"]

    def test_any_term_cap_does_not_change_substring_or_match_all(self, temp_storage):
        """The term cap is only for non-wildcard any_term queries."""
        cap = storage_search.MAX_ANY_TERM_TERMS
        long_query = " ".join(f"term{i:02d}x" for i in range(cap + 1))
        nodes = [
            Node(id="one", type=NodeType.THEME, name="One"),
            Node(id="two", type=NodeType.ACTOR, name="Two"),
            Node(
                id="phrase",
                type=NodeType.THEME,
                name="Phrase",
                description=long_query,
            ),
        ]

        temp_storage.add_nodes(nodes, [])

        assert [
            node.id
            for node in temp_storage.search_nodes(
                long_query, match_mode=storage_search.MATCH_MODE_SUBSTRING
            )
        ] == ["phrase"]
        assert (
            len(
                temp_storage.search_nodes(
                    "*", match_mode=storage_search.MATCH_MODE_ANY_TERM
                )
            )
            == 3
        )


class TestSearchRanking:
    """Tests for search result ranking/prioritization."""

    @pytest.fixture
    def ranking_storage(self, temp_storage):
        """Storage with nodes designed to test ranking order."""
        nodes = [
            # Exact name match – should rank #1 when searching "esam"
            Node(
                id="exact",
                type=NodeType.THEME,
                name="eSam",
                description="Unrelated description",
            ),
            # Name starts with query – should rank #2
            Node(
                id="prefix",
                type=NodeType.THEME,
                name="eSam collaboration",
                description="Unrelated description",
            ),
            # Name contains query – should rank #3
            Node(
                id="contains",
                type=NodeType.THEME,
                name="Nordic eSam initiative",
                description="Unrelated description",
            ),
            # Only description matches – should rank last
            Node(
                id="desc-only",
                type=NodeType.ACTOR,
                name="Unrelated actor",
                description="This actor is part of the eSam network",
            ),
        ]
        temp_storage.add_nodes(nodes, [])
        return temp_storage

    def test_exact_name_match_ranks_first(self, ranking_storage):
        results = ranking_storage.search_nodes("esam")
        assert results[0].id == "exact"

    def test_name_prefix_ranks_before_name_contains(self, ranking_storage):
        results = ranking_storage.search_nodes("esam")
        ids = [n.id for n in results]
        assert ids.index("prefix") < ids.index("contains")

    def test_name_match_ranks_before_description_only(self, ranking_storage):
        results = ranking_storage.search_nodes("esam")
        ids = [n.id for n in results]
        assert ids.index("exact") < ids.index("desc-only")

    def test_name_contains_ranks_before_description_only(self, ranking_storage):
        results = ranking_storage.search_nodes("esam")
        ids = [n.id for n in results]
        assert ids.index("contains") < ids.index("desc-only")

    def test_type_match_ranks_above_description(self, temp_storage):
        """A node whose type matches the query should rank above a description-only match."""
        nodes = [
            Node(
                id="type-match",
                type=NodeType.ACTOR,
                name="Unrelated name",
                description="something else",
            ),
            Node(
                id="desc-match",
                type=NodeType.THEME,
                name="Another name",
                description="actor responsible for this initiative",
            ),
        ]
        temp_storage.add_nodes(nodes, [])
        results = temp_storage.search_nodes("actor")
        ids = [n.id for n in results]
        assert ids.index("type-match") < ids.index("desc-match")

    def test_localized_type_label_ranks_between_name_and_description(
        self, temp_storage
    ):
        """The Swedish label of a legacy enum type is a type-tier signal: it
        must surface the node, above a description-only mention but below a
        name match on another type."""
        nodes = [
            Node(id="type-label", type=NodeType.ACTOR, name="Unrelated"),
            Node(id="name-match", type=NodeType.THEME, name="Aktör"),
            Node(
                id="desc-match",
                type=NodeType.THEME,
                name="Other",
                description="en aktör i nätverket",
            ),
        ]
        temp_storage.add_nodes(nodes, [])
        ids = [n.id for n in temp_storage.search_nodes("aktör")]
        assert ids == ["name-match", "type-label", "desc-match"]

    def test_localized_type_label_stays_below_the_alias_band(self, temp_storage):
        """The type label is a type-tier signal, not an alternative name: a
        node whose alias merely contains the term must outrank a node that only
        matches through its type's localized label."""
        nodes = [
            Node(id="type-label", type=NodeType.ACTOR, name="Unrelated"),
            Node(
                id="alias-substring",
                type=NodeType.THEME,
                name="Other",
                aliases=["huvudaktör"],
            ),
        ]
        temp_storage.add_nodes(nodes, [])
        ids = [n.id for n in temp_storage.search_nodes("aktör")]
        assert ids == ["alias-substring", "type-label"]
        assert temp_storage._score_node_match(nodes[0], "aktör") < 200_000

    def test_ranking_respects_limit(self, ranking_storage):
        """Ranked results still respect the limit parameter."""
        results = ranking_storage.search_nodes("esam", limit=2)
        assert len(results) == 2
        # First result should still be the best match
        assert results[0].id == "exact"

    def test_score_node_match_exact_name(self, ranking_storage):
        """_score_node_match returns the highest primary-tier score for an exact name match."""
        node = ranking_storage.nodes["exact"]
        score = ranking_storage._score_node_match(node, "esam")
        assert score >= 500_000

    def test_score_node_match_prefix_less_than_exact(self, ranking_storage):
        exact_node = ranking_storage.nodes["exact"]
        prefix_node = ranking_storage.nodes["prefix"]
        exact_score = ranking_storage._score_node_match(exact_node, "esam")
        prefix_score = ranking_storage._score_node_match(prefix_node, "esam")
        assert exact_score > prefix_score

    def test_exact_name_beats_prefix_plus_description(self, temp_storage):
        """Exact name match must rank above prefix+description even though additive scores
        would have exceeded 100 in the old single-band scheme (90+20=110 vs 100)."""
        nodes = [
            Node(id="exact", type=NodeType.THEME, name="esam", description="unrelated"),
            # prefix + description hit — would score 110 with old scheme, should still lose
            Node(
                id="prefix-desc",
                type=NodeType.THEME,
                name="esam collaboration",
                description="part of the esam network",
            ),
        ]
        temp_storage.add_nodes(nodes, [])
        results = temp_storage.search_nodes("esam")
        assert results[0].id == "exact"

    def test_exact_name_beats_multi_secondary_match(self, temp_storage):
        """Exact name match must rank above a node with no name match but many
        secondary hits (type + tags + description)."""
        nodes = [
            Node(id="exact", type=NodeType.ACTOR, name="esam", description="unrelated"),
            Node(
                id="multi",
                type=NodeType.THEME,
                name="Nordic collaboration",
                description="part of the esam network",
                tags=["esam"],
                subtypes=["esam working group"],
            ),
        ]
        temp_storage.add_nodes(nodes, [])
        results = temp_storage.search_nodes("esam")
        assert results[0].id == "exact"

    def test_alias_match_ranks_above_description_only(self, temp_storage):
        """An exact alias match must rank above a description-only hit."""
        nodes = [
            Node(
                id="alias",
                type=NodeType.ACTOR,
                name="Unrelated name",
                description="unrelated",
                aliases=["esam"],
            ),
            Node(
                id="desc",
                type=NodeType.THEME,
                name="Another unrelated name",
                description="part of the esam network",
            ),
        ]
        temp_storage.add_nodes(nodes, [])
        results = temp_storage.search_nodes("esam")
        ids = [n.id for n in results]
        assert ids.index("alias") < ids.index("desc")

    def test_real_name_ranks_above_alias(self, temp_storage):
        """A node whose real name matches must rank above a node matching only via alias."""
        nodes = [
            Node(
                id="name",
                type=NodeType.THEME,
                name="Nordic esam initiative",
                description="unrelated",
            ),
            Node(
                id="alias",
                type=NodeType.ACTOR,
                name="Unrelated name",
                description="unrelated",
                aliases=["esam"],
            ),
        ]
        temp_storage.add_nodes(nodes, [])
        results = temp_storage.search_nodes("esam")
        ids = [n.id for n in results]
        assert ids.index("name") < ids.index("alias")

    def test_alias_does_not_lift_node_above_stronger_name_match(self, temp_storage):
        """A node matching on both its name (contains) and an exact alias must not
        outrank another node whose name is an exact match — alias and name score
        are combined with max(), not summed."""
        nodes = [
            Node(
                id="name-plus-alias",
                type=NodeType.THEME,
                name="Global esam network",
                description="unrelated",
                aliases=["esam"],
            ),
            Node(
                id="exact-name",
                type=NodeType.THEME,
                name="esam",
                description="unrelated",
            ),
        ]
        temp_storage.add_nodes(nodes, [])
        results = temp_storage.search_nodes("esam")
        assert results[0].id == "exact-name"

    def test_alias_match_beats_multi_secondary_match(self, temp_storage):
        """An exact alias match must rank above a node with many secondary hits but no
        name/alias match."""
        nodes = [
            Node(
                id="alias",
                type=NodeType.ACTOR,
                name="Unrelated name",
                description="unrelated",
                aliases=["esam"],
            ),
            Node(
                id="multi",
                type=NodeType.THEME,
                name="Nordic collaboration",
                description="part of the esam network",
                tags=["esam"],
                subtypes=["esam working group"],
            ),
        ]
        temp_storage.add_nodes(nodes, [])
        results = temp_storage.search_nodes("esam")
        assert results[0].id == "alias"

    def test_subtype_match_ranks_above_description_only(self, temp_storage):
        """A subtype hit (400 pts) should rank above a description-only hit (200 pts)."""
        nodes = [
            Node(
                id="subtype",
                type=NodeType.INITIATIVE,
                name="Unrelated name",
                description="unrelated",
                subtypes=["esam working group"],
            ),
            Node(
                id="desc",
                type=NodeType.ACTOR,
                name="Another unrelated name",
                description="part of the esam network",
            ),
        ]
        temp_storage.add_nodes(nodes, [])
        results = temp_storage.search_nodes("esam")
        ids = [n.id for n in results]
        assert ids.index("subtype") < ids.index("desc")

    def test_tag_exact_match_ranks_above_tag_substring(self, temp_storage):
        """An exact tag match (500 pts) should rank above a partial tag match (450 pts)."""
        nodes = [
            Node(
                id="exact-tag",
                type=NodeType.THEME,
                name="Unrelated name",
                description="unrelated",
                tags=["esam"],
            ),
            Node(
                id="partial-tag",
                type=NodeType.THEME,
                name="Another unrelated name",
                description="unrelated",
                tags=["nordic-esam-initiative"],
            ),
        ]
        temp_storage.add_nodes(nodes, [])
        results = temp_storage.search_nodes("esam")
        ids = [n.id for n in results]
        assert ids.index("exact-tag") < ids.index("partial-tag")


class TestGraphStorageRelated:
    """Tests for get_related_nodes"""

    def test_get_related_nodes_depth_1(self, storage_with_data):
        """Test getting directly related nodes"""
        result = storage_with_data.get_related_nodes("actor-1", depth=1)

        assert len(result["nodes"]) >= 2  # actor-1 and init-1
        assert len(result["edges"]) >= 1  # edge-1

    def test_get_related_nodes_depth_2(self, storage_with_data):
        """Test getting nodes at depth 2"""
        result = storage_with_data.get_related_nodes("actor-1", depth=2)

        # Should reach theme-1 through init-1
        node_ids = [n.id for n in result["nodes"]]
        assert "theme-1" in node_ids

    def test_get_related_nodes_filter_by_relationship(self, storage_with_data):
        """Test filtering by relationship type"""
        result = storage_with_data.get_related_nodes(
            "actor-1", relationship_types=[RelationshipType.BELONGS_TO], depth=1
        )

        # Should only follow BELONGS_TO edges
        edge_types = [e.type for e in result["edges"]]
        assert all(t == RelationshipType.BELONGS_TO for t in edge_types)

    def test_get_related_nodes_not_found(self, storage_with_data):
        """Test getting related nodes for non-existent node"""
        result = storage_with_data.get_related_nodes("nonexistent")

        assert len(result["nodes"]) == 0
        assert len(result["edges"]) == 0


class TestGraphStorageSimilarity:
    """Tests for similarity search"""

    def test_find_similar_by_name(self, storage_with_data):
        """Test finding similar nodes by name"""
        results = storage_with_data.find_similar_nodes("Test Actor", threshold=0.5)

        assert len(results) >= 1
        # Check that results are SimilarNode objects
        assert hasattr(results[0], "similarity_score")
        assert hasattr(results[0], "match_reason")

    def test_find_similar_filter_by_type(self, storage_with_data):
        """Test filtering similar nodes by type"""
        results = storage_with_data.find_similar_nodes(
            "Test", node_type=NodeType.INITIATIVE, threshold=0.3
        )

        # All results should be initiatives
        assert all(r.node.type == NodeType.INITIATIVE for r in results)

    def test_find_similar_batch(self, storage_with_data):
        """Test batch similarity search"""
        names = ["Test Actor", "Test Initiative", "Unknown"]
        results = storage_with_data.find_similar_nodes_batch(names, threshold=0.5)

        assert "Test Actor" in results
        assert "Test Initiative" in results
        assert "Unknown" in results

    def test_similarity_score_range(self, storage_with_data):
        """Test that similarity scores are in valid range"""
        results = storage_with_data.find_similar_nodes("Test Actor", threshold=0.0)

        for r in results:
            assert 0.0 <= r.similarity_score <= 1.0


class TestGraphStorageStats:
    """Tests for statistics"""

    def test_get_node_count(self, storage_with_data):
        """get_node_count returns the plain total without building per-type breakdowns."""
        assert storage_with_data.get_node_count() == 4

    def test_get_stats(self, storage_with_data):
        """Test getting graph statistics"""
        stats = storage_with_data.get_stats()

        assert stats.total_nodes == 4
        assert stats.total_edges == 3
        assert "Actor" in stats.nodes_by_type
        assert stats.nodes_by_type["Actor"] == 2

    def test_get_stats_counts_by_type(self, storage_with_data):
        """Test that stats correctly count nodes by type"""
        stats = storage_with_data.get_stats()

        assert "Theme" in stats.nodes_by_type
        assert stats.nodes_by_type["Theme"] == 1

    def test_get_stats_counts_edges_by_type(self, storage_with_data):
        """Test that stats include edge counts by relationship type."""
        stats = storage_with_data.get_stats()

        assert stats.edges_by_type == {
            "BELONGS_TO": 1,
            "RELATES_TO": 1,
            "PART_OF": 1,
        }


class TestGraphStorageSubtypes:
    """Tests for subtypes functionality"""

    def test_add_node_with_subtypes(self, temp_storage):
        """Test adding a node with subtypes"""
        node = Node(
            id="actor-sub-1",
            type=NodeType.ACTOR,
            name="Test Agency",
            subtypes=["Government agency", "Regulatory body"],
        )
        temp_storage.add_nodes([node], [])
        stored = temp_storage.get_node("actor-sub-1")
        assert stored.subtypes == ["Government agency", "Regulatory body"]

    def test_update_node_subtypes(self, temp_storage):
        """Test updating subtypes on an existing node"""
        node = Node(id="actor-sub-2", type=NodeType.ACTOR, name="Test Org")
        temp_storage.add_nodes([node], [])

        temp_storage.update_node("actor-sub-2", {"subtypes": ["Municipality"]})
        updated = temp_storage.get_node("actor-sub-2")
        assert updated.subtypes == ["Municipality"]

    @pytest.mark.parametrize("endpoint", ["source", "target", "both"])
    @pytest.mark.usefixtures("block_relationship_rules")
    def test_a_subtype_update_cannot_invalidate_incident_edges(
        self, temp_storage, monkeypatch, endpoint
    ):
        """Subtype validation precedes every mutation, including self-loops."""
        from backend.config import config_loader

        rules = config_loader.RelationshipTypeConfig(
            source_types=["Agency"] if endpoint != "target" else [],
            target_types=["Agency"] if endpoint != "source" else [],
        )
        monkeypatch.setitem(
            config_loader._get_loader().config.schema_.relationship_types,
            "SUBTYPE_LINK",
            rules,
        )
        temp_storage.add_nodes(
            [
                Node(id="a", type="Actor", name="A", subtypes=["Agency"]),
                Node(id="b", type="Actor", name="B"),
            ],
            [
                Edge(
                    id="ab",
                    source="a" if endpoint != "target" else "b",
                    target="a" if endpoint != "source" else "b",
                    type="SUBTYPE_LINK",
                )
            ],
        )
        temp_storage.flush()
        before = temp_storage.get_node("a").to_dict()
        with pytest.raises(ValueError, match="SUBTYPE_LINK"):
            temp_storage.update_node("a", {"subtypes": [], "name": "Rejected"})
        assert temp_storage.get_node("a").to_dict() == before
        assert temp_storage.edges["ab"].type_str == "SUBTYPE_LINK"
        assert temp_storage.update_node(
            "a", {"subtypes": ["Agency", "Municipality"]}
        ).subtypes == ["Agency", "Municipality"]

    def test_get_subtypes_by_node_type(self, temp_storage):
        """Test getting subtypes grouped by node type"""
        nodes = [
            Node(
                id="s1", type=NodeType.ACTOR, name="A1", subtypes=["Government agency"]
            ),
            Node(
                id="s2",
                type=NodeType.ACTOR,
                name="A2",
                subtypes=["Municipality", "Government agency"],
            ),
            Node(
                id="s3",
                type=NodeType.INITIATIVE,
                name="I1",
                subtypes=["Research project"],
            ),
            Node(id="s4", type=NodeType.ACTOR, name="A3"),  # No subtypes
        ]
        temp_storage.add_nodes(nodes, [])

        result = temp_storage.get_subtypes_by_node_type()
        assert "Actor" in result
        assert sorted(result["Actor"]) == ["Government agency", "Municipality"]
        assert "Initiative" in result
        assert result["Initiative"] == ["Research project"]

    def test_get_subtypes_filtered_by_type(self, temp_storage):
        """Test filtering subtypes by a specific node type"""
        nodes = [
            Node(
                id="f1", type=NodeType.ACTOR, name="A1", subtypes=["Government agency"]
            ),
            Node(
                id="f2", type=NodeType.INITIATIVE, name="I1", subtypes=["Pilot program"]
            ),
        ]
        temp_storage.add_nodes(nodes, [])

        result = temp_storage.get_subtypes_by_node_type("Actor")
        assert "Actor" in result
        assert "Initiative" not in result

    def test_search_includes_subtypes(self, temp_storage):
        """Test that search matches against subtypes"""
        node = Node(
            id="search-sub-1",
            type=NodeType.ACTOR,
            name="Test Entity",
            subtypes=["Steering group"],
        )
        temp_storage.add_nodes([node], [])

        results = temp_storage.search_nodes("steering group")
        assert len(results) == 1
        assert results[0].id == "search-sub-1"

    def test_get_stats_with_string_typed_nodes_does_not_crash(self, temp_storage):
        """get_stats must not crash when nodes have string types (e.g. EventSubscription).

        Config-defined node types such as EventSubscription and Agent are stored
        as plain strings rather than NodeType enum members.  Before the fix,
        calling node.type.value on a string raised AttributeError.
        """
        nodes = [
            Node(id="sub-1", type="EventSubscription", name="My Subscription"),
            Node(id="agent-1", type="Agent", name="My Agent"),
            Node(id="actor-1", type=NodeType.ACTOR, name="An Actor"),
        ]
        temp_storage.add_nodes(nodes, [])

        stats = temp_storage.get_stats()

        assert stats.total_nodes == 3
        assert stats.nodes_by_type.get("EventSubscription") == 1
        assert stats.nodes_by_type.get("Agent") == 1
        assert stats.nodes_by_type.get("Actor") == 1

    def test_get_stats_with_string_typed_edges_does_not_crash(self, temp_storage):
        """get_stats must not crash when edges have config-defined string types.

        Mirrors test_get_stats_with_string_typed_nodes_does_not_crash: a
        relationship type defined only in schema_config.json (not the
        RelationshipType enum) is stored as a plain string.
        """
        nodes = [
            Node(id="agent-1", type="Agent", name="My Agent"),
            Node(id="skill-1", type="Skill", name="My Skill"),
        ]
        edges = [
            Edge(id="edge-1", source="agent-1", target="skill-1", type="USES_SKILL"),
        ]
        temp_storage.add_nodes(nodes, edges)

        stats = temp_storage.get_stats()

        assert stats.edges_by_type.get("USES_SKILL") == 1


class TestGraphStoragePersistence:
    """Tests for data persistence"""

    def test_uses_file_backend_by_default(self, temp_storage):
        """Standalone mode should still default to the file-backed adapter."""
        assert isinstance(
            temp_storage._persistence_backend, FileGraphPersistenceBackend
        )
        assert temp_storage._persistence_backend.json_path == temp_storage.json_path

    def test_persistence_backend_can_be_injected(self):
        """GraphStorage should delegate load/save through the persistence seam."""
        backend = InMemoryPersistenceBackend(
            initial_data={
                "nodes": [
                    {
                        "id": "persist-backend-1",
                        "type": NodeType.ACTOR.value,
                        "name": "Injected Backend Node",
                        "description": "Loaded via custom backend",
                        "summary": "",
                        "tags": [],
                        "subtypes": [],
                        "metadata": {},
                    }
                ],
                "edges": [],
                "metadata": {"version": "1.0"},
            }
        )

        storage = GraphStorage(persistence_backend=backend)

        assert backend.load_calls == 1
        assert storage.get_node("persist-backend-1") is not None
        assert storage.get_graph_name() == "in-memory-graph"

        storage.add_nodes(
            [Node(id="persist-backend-2", type=NodeType.ACTOR, name="Saved Node")], []
        )
        storage.flush()  # Wait for async save before reading backend state

        assert backend.save_calls >= 1
        persisted_ids = {node["id"] for node in backend.data["nodes"]}
        assert {"persist-backend-1", "persist-backend-2"}.issubset(persisted_ids)
        assert backend.data["metadata"]["graph_name"] == "in-memory-graph"

    def test_save_through_non_file_backend_does_not_claim_graph_json(self, storage_log):
        """The save log line named graph.json even through a backend that
        never wrote a file at all (e.g. PostgreSQL) — see
        smallfix-oc-storage-logs-graph-json-for-every-backend. A backend with
        no `json_path` of its own must be described by its own identity, not
        by the file backend's default path."""
        backend = InMemoryPersistenceBackend(
            initial_data={"nodes": [], "edges": [], "metadata": {"version": "1.0"}}
        )
        storage = GraphStorage(persistence_backend=backend)
        storage_log()  # discard the initial load's own log line

        storage.add_nodes(
            [Node(id="non-file-node", type=NodeType.ACTOR, name="Non-file Node")], []
        )
        storage.flush()

        logged = storage_log()
        assert not [m for ms in logged.values() for m in ms if "graph.json" in m]
        saved = [m for m in logged[logging.INFO] if "Saved 1 nodes and 0 edges" in m]
        assert saved and all("in-memory-graph" in m for m in saved), logged

    def test_save_through_file_backend_still_names_its_path(
        self, temp_storage, storage_log
    ):
        """The fix for the non-file case must not regress the common one:
        the file backend's own whole-graph save still names the real
        json_path. (The file backend is incremental, so add_nodes takes the
        journal path rather than this one — call save() directly to reach
        the same _do_save_to_disk log line the non-file test exercises.)"""
        temp_storage.add_nodes(
            [Node(id="file-backed-node", type=NodeType.ACTOR, name="File Node")], []
        )
        temp_storage.flush()
        storage_log()  # discard everything up to here

        temp_storage.save().result()

        assert (
            f"Saved 1 nodes and 0 edges to {temp_storage.json_path}"
            in storage_log()[logging.INFO]
        )

    def test_load_through_non_file_backend_does_not_claim_graph_json(self, storage_log):
        backend = InMemoryPersistenceBackend(
            initial_data={"nodes": [], "edges": [], "metadata": {"version": "1.0"}}
        )

        GraphStorage(persistence_backend=backend)

        logged = storage_log()
        assert not [m for ms in logged.values() for m in ms if "graph.json" in m]
        loaded = [m for m in logged[logging.INFO] if "Loaded 0 nodes and 0 edges" in m]
        assert loaded and all("in-memory-graph" in m for m in loaded), logged

    def test_missing_non_file_backend_does_not_claim_graph_json(self, storage_log):
        backend = InMemoryPersistenceBackend(initial_data=None)

        GraphStorage(persistence_backend=backend)

        logged = storage_log()
        assert not [m for ms in logged.values() for m in ms if "graph.json" in m]
        created = [m for m in logged[logging.INFO] if "No graph data found" in m]
        assert created and all("in-memory-graph" in m for m in created), logged

    def test_save_and_reload(self, temp_storage):
        """Test that data persists across storage instances"""
        # Add data
        node = Node(id="persist-1", type=NodeType.ACTOR, name="Persistent Node")
        temp_storage.add_nodes([node], [])

        # Flush pending async saves before reloading from disk
        temp_storage.flush()

        # Get path before closing
        json_path = str(temp_storage.json_path)

        # Create new instance
        new_storage = GraphStorage(json_path=json_path)

        # Verify data loaded
        loaded_node = new_storage.get_node("persist-1")
        assert loaded_node is not None
        assert loaded_node.name == "Persistent Node"

    def test_json_format(self, storage_with_data):
        """Test that JSON file has correct format"""
        with open(storage_with_data.json_path, "r") as f:
            data = json.load(f)

        assert "nodes" in data
        assert "edges" in data
        assert "metadata" in data
        assert "version" in data["metadata"]
        assert "last_updated" in data["metadata"]


class TestGraphStorageEdgeHelpers:
    """Tests for edge helper methods"""

    def test_get_edges_between_nodes(self, storage_with_data):
        """Test getting edges between specific nodes"""
        edges = storage_with_data.get_edges_between_nodes(["actor-1", "init-1"])

        assert len(edges) == 1
        assert edges[0].id == "edge-1"

    def test_get_edges_for_node(self, storage_with_data):
        """Test getting all edges for a node"""
        edges = storage_with_data.get_edges_for_node("init-1")

        # init-1 has 3 edges: edge-1, edge-2 (incoming) and edge-3 (outgoing)
        assert len(edges) == 3


class TestGraphStorageConcurrency:
    """Tests for concurrent access safety.

    These tests verify that multiple threads can safely access the storage
    without data loss or corruption.
    """

    def test_concurrent_add_nodes_no_data_loss(self, temp_storage):
        """
        Test that concurrent add_nodes operations don't lose data.

        Multiple threads adding nodes simultaneously should result in
        all nodes being present in the final graph.
        """
        import threading
        import uuid

        num_threads = 10
        nodes_per_thread = 5
        errors = []
        added_ids = []
        lock = threading.Lock()

        def add_nodes_worker(thread_id):
            try:
                for i in range(nodes_per_thread):
                    node_id = f"concurrent-{thread_id}-{i}-{uuid.uuid4().hex[:8]}"
                    node = Node(
                        id=node_id,
                        type=NodeType.ACTOR,
                        name=f"Thread {thread_id} Node {i}",
                        description=f"Created by thread {thread_id}",
                    )
                    result = temp_storage.add_nodes([node], [])
                    if result.success:
                        with lock:
                            added_ids.extend(result.added_node_ids)
                    else:
                        with lock:
                            errors.append(f"Thread {thread_id}: {result.message}")
            except Exception as e:
                with lock:
                    errors.append(f"Thread {thread_id} exception: {e}")

        # Start all threads
        threads = []
        for t_id in range(num_threads):
            t = threading.Thread(target=add_nodes_worker, args=(t_id,))
            threads.append(t)
            t.start()

        # Wait for all threads to complete
        for t in threads:
            t.join()

        # Verify results
        assert len(errors) == 0, f"Errors occurred: {errors}"

        expected_count = num_threads * nodes_per_thread
        assert len(added_ids) == expected_count, (
            f"Expected {expected_count} nodes added, got {len(added_ids)}"
        )

        # Verify all nodes are actually in storage
        for node_id in added_ids:
            assert temp_storage.get_node(node_id) is not None, (
                f"Node {node_id} was added but not found in storage"
            )

        # Flush all pending async saves before reloading from disk
        temp_storage.flush()

        # Verify persistence - reload and check
        json_path = str(temp_storage.json_path)
        reloaded = GraphStorage(json_path=json_path)
        assert len(reloaded.nodes) == expected_count, (
            f"After reload: expected {expected_count} nodes, got {len(reloaded.nodes)}"
        )

    def test_concurrent_update_nodes_no_data_loss(self, temp_storage):
        """
        Test that concurrent update operations don't lose changes.

        Multiple threads updating the same node should all apply their changes
        (though order may vary due to race conditions).
        """
        import threading

        # First add a node to update
        node = Node(
            id="update-target", type=NodeType.ACTOR, name="Update Target", tags=[]
        )
        temp_storage.add_nodes([node], [])

        num_threads = 10
        errors = []
        lock = threading.Lock()

        def update_worker(thread_id):
            try:
                # Each thread adds its own tag
                result = temp_storage.update_node(
                    "update-target", {"tags": [f"tag-{thread_id}"]}
                )
                if result is None:
                    with lock:
                        errors.append(f"Thread {thread_id}: update returned None")
            except Exception as e:
                with lock:
                    errors.append(f"Thread {thread_id} exception: {e}")

        # Start all threads
        threads = []
        for t_id in range(num_threads):
            t = threading.Thread(target=update_worker, args=(t_id,))
            threads.append(t)
            t.start()

        # Wait for all threads
        for t in threads:
            t.join()

        # Verify no errors
        assert len(errors) == 0, f"Errors occurred: {errors}"

        # The final state should have ONE tag (last write wins)
        # But critically, the node should still exist and be valid
        final_node = temp_storage.get_node("update-target")
        assert final_node is not None, "Node was lost during concurrent updates"
        assert final_node.name == "Update Target", "Node name was corrupted"

    def test_concurrent_mixed_operations(self, temp_storage):
        """
        Test mixed concurrent operations (add, update, delete, read).

        This simulates real-world usage where different users perform
        different operations simultaneously.
        """
        import threading
        import uuid
        import random
        import time

        # First add some base nodes
        base_nodes = []
        for i in range(5):
            node = Node(id=f"base-{i}", type=NodeType.ACTOR, name=f"Base Node {i}")
            base_nodes.append(node)
        temp_storage.add_nodes(base_nodes, [])

        num_threads = 20
        operations_per_thread = 10
        errors = []
        lock = threading.Lock()

        def mixed_worker(thread_id):
            try:
                for _ in range(operations_per_thread):
                    op = random.choice(["add", "read", "update", "search"])

                    if op == "add":
                        node_id = f"mixed-{thread_id}-{uuid.uuid4().hex[:8]}"
                        node = Node(
                            id=node_id, type=NodeType.ACTOR, name=f"Mixed {node_id}"
                        )
                        temp_storage.add_nodes([node], [])

                    elif op == "read":
                        # Read a random base node
                        node_id = f"base-{random.randint(0, 4)}"
                        temp_storage.get_node(node_id)

                    elif op == "update":
                        # Update a random base node
                        node_id = f"base-{random.randint(0, 4)}"
                        temp_storage.update_node(
                            node_id, {"description": f"Updated by thread {thread_id}"}
                        )

                    elif op == "search":
                        temp_storage.search_nodes("Node", limit=10)

                    # Small random delay to increase interleaving
                    time.sleep(random.uniform(0, 0.01))

            except Exception as e:
                with lock:
                    errors.append(f"Thread {thread_id} exception: {e}")

        # Start all threads
        threads = []
        for t_id in range(num_threads):
            t = threading.Thread(target=mixed_worker, args=(t_id,))
            threads.append(t)
            t.start()

        # Wait for all threads
        for t in threads:
            t.join()

        # Verify no errors
        assert len(errors) == 0, f"Errors occurred: {errors}"

        # Verify base nodes still exist and are valid
        for i in range(5):
            node = temp_storage.get_node(f"base-{i}")
            assert node is not None, f"Base node {i} was lost"
            assert node.name == f"Base Node {i}", f"Base node {i} name was corrupted"

        # Verify graph is still loadable. The writes are queued on a
        # background thread; without a flush the reload races them and can
        # see the file before they land.
        temp_storage.flush()
        json_path = str(temp_storage.json_path)
        reloaded = GraphStorage(json_path=json_path)
        assert len(reloaded.nodes) >= 5, (
            "Graph is corrupted after concurrent operations"
        )
        reloaded.shutdown_events()

    def test_snapshots_land_in_capture_order(self, temp_storage):
        """save() submits its snapshot under the same lock it captured it
        with. Two callers racing on save() must land in the order they
        captured, or the older image is what ends up on disk.

        The interleaving is forced: the first save's lock release lets a
        newer mutation and a second save in before the first save can go
        on (which, submitted after the release, would put it last).
        """
        import threading

        temp_storage.add_nodes([Node(id="n", type=NodeType.ACTOR, name="v1")], [])
        temp_storage.flush()

        real_lock = temp_storage._lock
        released_once = threading.Event()
        newer_write_queued = threading.Event()
        state = {"armed": False, "depth": 0}

        class HoldAfterRelease:
            # Every release path is hooked, not just the with-statement's, so
            # a save that let go of the lock by hand around its submit would
            # still meet the hold.
            def __enter__(self):
                return self.acquire()

            def __exit__(self, *exc):
                self.release()

            def acquire(self, *args, **kwargs):
                got = real_lock.acquire(*args, **kwargs)
                if got:
                    state["depth"] += 1
                return got

            def release(self):
                state["depth"] -= 1
                real_lock.release()
                if state["armed"] and state["depth"] == 0:
                    state["armed"] = False
                    released_once.set()
                    assert newer_write_queued.wait(5)

        temp_storage._lock = HoldAfterRelease()
        try:
            state["armed"] = True
            first = {}

            def first_save():
                try:
                    first["future"] = temp_storage.save()
                except BaseException as exc:  # reported by the test, not the hook
                    first["error"] = exc

            thread = threading.Thread(target=first_save)
            thread.start()
            assert released_once.wait(5)
            temp_storage.update_node("n", {"name": "v2"})
            second = temp_storage.save()
            # Changed in memory only, after the second capture: a save that
            # captured again after its release would land this instead.
            temp_storage.nodes["n"].name = "v3"
            newer_write_queued.set()
            thread.join(5)
            assert not thread.is_alive()
            assert "error" not in first, first.get("error")
            first["future"].result()
            second.result()
        finally:
            temp_storage._lock = real_lock

        temp_storage._io_executor.submit(lambda: None).result()
        reloaded = GraphStorage(json_path=str(temp_storage.json_path))
        assert reloaded.nodes["n"].name == "v2"
        reloaded.shutdown_events()

    def test_a_failed_write_is_never_erased_by_the_save_that_issued_it(
        self, temp_storage
    ):
        """save() clears _resync_pending under the lock, before it submits.
        A write that fails sets the flag from the worker; cleared after the
        submit, the caller could erase that and lose the heal. Run the write
        inline to make the order observable without timing."""
        from concurrent.futures import Future

        class InlineExecutor:
            def submit(self, fn, *args, **kwargs):
                future = Future()
                try:
                    future.set_result(fn(*args, **kwargs))
                except BaseException as exc:
                    future.set_exception(exc)
                return future

        def failing_save(data):
            raise OSError("disk full")

        real_executor = temp_storage._io_executor
        real_executor.submit(lambda: None).result()
        backend = temp_storage._persistence_backend
        temp_storage._io_executor = InlineExecutor()
        backend.save_graph_data = failing_save
        try:
            future = temp_storage.save()
        finally:
            temp_storage._io_executor = real_executor
            del backend.save_graph_data  # back to the class's method
        with pytest.raises(OSError, match="disk full"):
            future.result()
        assert temp_storage._resync_pending is True

    def test_atomic_save_prevents_corruption(self, temp_storage):
        """
        Test that the atomic save mechanism prevents file corruption.

        Even if multiple saves happen simultaneously, the JSON file
        should always be valid and parseable.
        """
        import threading
        import json as json_module

        num_threads = 20
        saves_per_thread = 10
        errors = []
        lock = threading.Lock()

        # Add initial data
        for i in range(10):
            node = Node(id=f"atomic-{i}", type=NodeType.ACTOR, name=f"Atomic Node {i}")
            temp_storage.add_nodes([node], [])

        def save_worker(thread_id):
            try:
                for i in range(saves_per_thread):
                    # Force a save and wait for the background write to complete
                    # before reading the file — save() is async.
                    temp_storage.save().result()

                    # Immediately try to read and parse the JSON file
                    try:
                        with open(temp_storage.json_path, "r") as f:
                            data = json_module.load(f)
                            # Verify structure is valid
                            assert "nodes" in data
                            assert "edges" in data
                    except json_module.JSONDecodeError as e:
                        with lock:
                            errors.append(
                                f"Thread {thread_id} save {i}: JSON decode error - {e}"
                            )
                    except Exception as e:
                        with lock:
                            errors.append(f"Thread {thread_id} save {i}: {e}")

            except Exception as e:
                with lock:
                    errors.append(f"Thread {thread_id} exception: {e}")

        # Start all threads
        threads = []
        for t_id in range(num_threads):
            t = threading.Thread(target=save_worker, args=(t_id,))
            threads.append(t)
            t.start()

        # Wait for all threads
        for t in threads:
            t.join()

        # Verify no errors
        assert len(errors) == 0, f"Corruption detected: {errors}"

        # Final verification
        with open(temp_storage.json_path, "r") as f:
            final_data = json_module.load(f)
            assert len(final_data["nodes"]) == 10

    def test_reload_during_concurrent_writes(self, temp_storage):
        """
        Test that reload() works correctly during concurrent writes.

        This tests the scenario where one thread calls reload() while
        other threads are writing.
        """
        import threading
        import uuid

        errors = []
        lock = threading.Lock()

        # Add initial data and flush so the file is on disk before reader threads start
        node = Node(id="reload-test", type=NodeType.ACTOR, name="Reload Test")
        temp_storage.add_nodes([node], [])
        temp_storage.flush()

        def writer_thread(thread_id):
            try:
                for i in range(20):
                    node_id = f"writer-{thread_id}-{i}-{uuid.uuid4().hex[:8]}"
                    node = Node(
                        id=node_id, type=NodeType.ACTOR, name=f"Writer {thread_id}"
                    )
                    temp_storage.add_nodes([node], [])
            except Exception as e:
                with lock:
                    errors.append(f"Writer {thread_id}: {e}")

        def reader_thread():
            try:
                for _ in range(10):
                    temp_storage.reload()
                    # After reload, graph should be valid
                    assert temp_storage.get_node("reload-test") is not None
            except Exception as e:
                with lock:
                    errors.append(f"Reader: {e}")

        # Start threads
        threads = []
        for t_id in range(3):
            t = threading.Thread(target=writer_thread, args=(t_id,))
            threads.append(t)
            t.start()

        reader = threading.Thread(target=reader_thread)
        threads.append(reader)
        reader.start()

        # Wait for all
        for t in threads:
            t.join()

        assert len(errors) == 0, f"Errors: {errors}"

    def test_reload_keeps_a_write_still_queued_for_the_store(
        self, temp_storage, monkeypatch
    ):
        """reload() reads the store only after this instance's queued writes."""
        import time

        temp_storage.add_nodes([Node(id="n", type=NodeType.ACTOR, name="N")], [])
        temp_storage.flush()
        backend = temp_storage._persistence_backend
        upsert = backend.upsert_node

        def slow_upsert(node):
            time.sleep(0.2)
            upsert(node)

        monkeypatch.setattr(backend, "upsert_node", slow_upsert)
        temp_storage.set_nodes_archived(["n"], True)
        temp_storage.reload()
        assert temp_storage.get_node("n").archived is True


class TestGraphStorageIncidentEdges:
    """Tests for get_incident_edges"""

    def test_get_incident_edges(self, storage_with_data):
        """Test getting edges for a list of nodes"""
        # actor-1 has edge-1 (outgoing)
        # init-1 has edge-1 (incoming), edge-2 (incoming), edge-3 (outgoing)
        edges = storage_with_data.get_incident_edges(["actor-1", "init-1"])

        edge_ids = sorted([e.id for e in edges])
        # Should include edge-1, edge-2, edge-3
        # edge-1 connects actor-1 and init-1 (internal to the set) - should appear once
        # edge-2 connects actor-2 -> init-1 (incoming to set)
        # edge-3 connects init-1 -> community-1 (outgoing from set)

        assert len(edges) == 3
        assert "edge-1" in edge_ids
        assert "edge-2" in edge_ids
        assert "edge-3" in edge_ids

    def test_get_incident_edges_no_edges(self, temp_storage):
        """Test with node having no edges"""
        node = Node(type=NodeType.ACTOR, name="Lonely Node")
        temp_storage.add_nodes([node], [])

        edges = temp_storage.get_incident_edges([node.id])
        assert len(edges) == 0

    def test_get_incident_edges_nonexistent_node(self, storage_with_data):
        """Test with non-existent node"""
        edges = storage_with_data.get_incident_edges(["nonexistent"])
        assert len(edges) == 0


class TestUpdateNodeFieldLimits:
    """update_node must validate field limits on write, not silently bypass them.

    Regression: update_node used setattr, which does not re-run pydantic field
    validators, so an over-limit description/tags/aliases update persisted and only
    failed at the next graph load. It must be rejected atomically instead.
    """

    def _seed(self, storage):
        storage.add_nodes(
            [Node(id="n-1", type=NodeType.ACTOR, name="Seed", description="ok")], []
        )

    def test_update_over_limit_description_rejected_and_no_mutation(self, temp_storage):
        self._seed(temp_storage)
        with pytest.raises(ValueError):
            temp_storage.update_node("n-1", {"description": "x" * 2001})
        # live node untouched
        assert temp_storage.get_node("n-1").description == "ok"

    def test_update_over_limit_tags_rejected(self, temp_storage):
        self._seed(temp_storage)
        with pytest.raises(ValueError):
            temp_storage.update_node("n-1", {"tags": ["x" * 100] * 25})
        assert temp_storage.get_node("n-1").tags == []

    def test_valid_update_applies(self, temp_storage):
        self._seed(temp_storage)
        node = temp_storage.update_node(
            "n-1", {"description": "y" * 2000, "tags": ["a", "b"]}
        )
        assert node is not None
        assert len(node.description) == 2000
        assert node.tags == ["a", "b"]

    def test_update_missing_node_returns_none(self, temp_storage):
        assert temp_storage.update_node("nope", {"description": "x"}) is None
