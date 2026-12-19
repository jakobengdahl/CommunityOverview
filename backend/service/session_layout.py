"""Relationship-aware default arrangement for a visualization session.

``get_visualization_layout`` offers this as ``suggested_positions`` so an agent
asked to tidy a view keeps related cards together instead of sorting them into
columns by node type, which separates a card from the cards it relates to.
"""

from collections import deque
from typing import Dict, Iterable, List, Mapping, Optional, Tuple

Position = Dict[str, float]


def _components(node_ids: List[str], adjacency: Mapping[str, set]) -> List[List[str]]:
    seen: set = set()
    components = []
    for start in node_ids:
        if start in seen:
            continue
        seen.add(start)
        members, queue = [], deque([start])
        while queue:
            current = queue.popleft()
            members.append(current)
            for neighbour in sorted(adjacency[current]):
                if neighbour not in seen:
                    seen.add(neighbour)
                    queue.append(neighbour)
        components.append(members)
    return components


def _layers(
    members: List[str], adjacency: Mapping[str, set]
) -> List[List[Tuple[int, str]]]:
    """Breadth-first layers from the best-connected card, so each card sits one
    column from the cards it links to, as ``(row, node_id)`` per column.

    A card takes the row nearest the mean row of its neighbours in the previous
    column, so a card stays level with the card it hangs off rather than with
    whichever card came first in the session.
    """
    order = {node_id: i for i, node_id in enumerate(members)}
    root = max(members, key=lambda n: (len(adjacency[n]), -order[n]))
    depth = {root: 0}
    queue = deque([root])
    while queue:
        current = queue.popleft()
        for neighbour in sorted(adjacency[current], key=order.__getitem__):
            if neighbour not in depth:
                depth[neighbour] = depth[current] + 1
                queue.append(neighbour)
    layers: List[List[str]] = [[] for _ in range(max(depth.values()) + 1)]
    for node_id in members:
        layers[depth[node_id]].append(node_id)

    row = {root: 0}
    columns: List[List[Tuple[int, str]]] = [[(0, root)]]
    for layer in layers[1:]:
        # Computed before this layer gets rows, so only the previous layer's
        # cards count; every card past the root has one there (its BFS parent).
        wanted = {}
        for node_id in layer:
            parent_rows = [row[m] for m in adjacency[node_id] if m in row]
            wanted[node_id] = sum(parent_rows) / len(parent_rows)
        column, next_free = [], 0
        for node_id in sorted(layer, key=lambda n: (wanted[n], order[n])):
            row[node_id] = max(round(wanted[node_id]), next_free)
            next_free = row[node_id] + 1
            column.append((row[node_id], node_id))
        columns.append(column)
    return columns


def suggest_layout(
    node_ids: Iterable[str],
    edges: Iterable[Tuple[str, str]],
    *,
    column_pitch: float,
    row_pitch: float,
    origin: Optional[Position] = None,
    max_row_width: Optional[float] = None,
) -> Dict[str, Position]:
    """Top-left positions that keep connected cards close.

    Each connected cluster is laid out left to right in breadth-first layers;
    clusters are placed side by side, largest first, wrapping to a new band
    past ``max_row_width``, with unconnected cards in a compact grid after them.
    Edges to cards outside ``node_ids`` are ignored.
    """
    ids = list(dict.fromkeys(node_ids))
    adjacency: Dict[str, set] = {node_id: set() for node_id in ids}
    for source, target in edges:
        if source in adjacency and target in adjacency and source != target:
            adjacency[source].add(target)
            adjacency[target].add(source)

    components = _components(ids, adjacency)
    clusters = sorted(
        (c for c in components if len(c) > 1), key=len, reverse=True
    )  # stable, so equal sizes keep the session's order
    loose = [c[0] for c in components if len(c) == 1]
    blocks = [_layers(c, adjacency) for c in clusters]
    if loose:
        side = max(1, round(len(loose) ** 0.5))
        blocks.append(
            [list(enumerate(loose[i : i + side])) for i in range(0, len(loose), side)]
        )

    start_x = (origin or {}).get("x", 0.0)
    start_y = (origin or {}).get("y", 0.0)
    limit = max_row_width or column_pitch * 12
    positions: Dict[str, Position] = {}
    x, y, band_height = start_x, start_y, 0.0
    for columns in blocks:
        width = len(columns) * column_pitch
        height = (max(r for col in columns for r, _ in col) + 1) * row_pitch
        if x > start_x and x - start_x + width > limit:
            x, y, band_height = start_x, y + band_height + row_pitch, 0.0
        for c, column in enumerate(columns):
            for r, node_id in column:
                positions[node_id] = {
                    "x": float(x + c * column_pitch),
                    "y": float(y + r * row_pitch),
                }
        # One empty column between blocks keeps clusters visibly apart.
        x += width + column_pitch
        band_height = max(band_height, height)
    return positions
