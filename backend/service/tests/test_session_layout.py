import math

from backend.service.session_layout import suggest_layout

PITCH = {"column_pitch": 360, "row_pitch": 180}


def _distance(positions, a, b):
    return math.dist(
        (positions[a]["x"], positions[a]["y"]), (positions[b]["x"], positions[b]["y"])
    )


def test_connected_nodes_end_closer_than_unconnected_ones_whatever_their_order():
    # Two chains interleaved in the session's order, as type columns would
    # interleave them, plus one card with no edge.
    ids = ["initiative", "actor", "guide", "report", "loose"]
    edges = [("initiative", "guide"), ("actor", "report")]

    positions = suggest_layout(ids, edges, **PITCH)

    assert set(positions) == set(ids)
    linked = max(_distance(positions, a, b) for a, b in edges)
    unlinked = min(
        _distance(positions, a, b)
        for a, b in [
            ("initiative", "actor"),
            ("initiative", "report"),
            ("guide", "actor"),
            ("guide", "report"),
            ("loose", "initiative"),
            ("loose", "actor"),
        ]
    )
    assert linked < unlinked
    # No two cards share a spot.
    spots = {(p["x"], p["y"]) for p in positions.values()}
    assert len(spots) == len(ids)


def test_starts_at_the_origin_and_ignores_edges_to_cards_outside_the_view():
    positions = suggest_layout(
        ["a", "b"],
        [("a", "b"), ("a", "elsewhere")],
        origin={"x": 500, "y": 40},
        **PITCH,
    )

    assert positions["a"] == {"x": 500.0, "y": 40.0}
    assert positions["b"] == {"x": 500.0 + PITCH["column_pitch"], "y": 40.0}
