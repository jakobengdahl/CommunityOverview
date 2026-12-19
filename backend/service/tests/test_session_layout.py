import math

import pytest

from backend.service.session_layout import suggest_layout

PITCH = {"column_pitch": 360, "row_pitch": 180}


def _distance(positions, a, b):
    return math.dist(
        (positions[a]["x"], positions[a]["y"]), (positions[b]["x"], positions[b]["y"])
    )


@pytest.mark.parametrize(
    "ids, edges, linked, unlinked",
    [
        # Two chains interleaved in the session's order, as type columns would
        # interleave them, plus one card with no edge.
        (
            ["initiative", "actor", "guide", "report", "loose"],
            [("initiative", "guide"), ("actor", "report")],
            [("initiative", "guide"), ("actor", "report")],
            [
                ("initiative", "actor"),
                ("initiative", "report"),
                ("guide", "actor"),
                ("guide", "report"),
                ("loose", "initiative"),
                ("loose", "actor"),
            ],
        ),
        # d hangs off c, alone in its column: it must sit level with c, not
        # with b, which came first in the session.
        (
            ["a", "b", "c", "d"],
            [("a", "b"), ("a", "c"), ("c", "d")],
            [("c", "d")],
            [("b", "d")],
        ),
    ],
)
def test_connected_nodes_end_closer_than_unconnected_ones_whatever_their_order(
    ids, edges, linked, unlinked
):
    positions = suggest_layout(ids, edges, **PITCH)

    assert set(positions) == set(ids)
    assert max(_distance(positions, a, b) for a, b in linked) < min(
        _distance(positions, a, b) for a, b in unlinked
    )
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
