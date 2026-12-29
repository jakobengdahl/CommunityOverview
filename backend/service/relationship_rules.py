"""Which edges break the schema's relationship applicability rules, for the
audit and for the warnings on a write result."""

from typing import Any, Callable, Dict, List, Optional

from backend.core.models import Edge, Node
from backend.core.storage import edge_applicability_error


def applicability_violations(
    edges: List[Edge], get_node: Callable[[str], Optional[Node]]
) -> List[Dict[str, Any]]:
    """``GraphStorage.audit_relationship_applicability`` over the given edges."""
    violations = []
    for edge in edges:
        source, target = get_node(edge.source), get_node(edge.target)
        if source is None or target is None:
            message = "Edge references a missing source or target node."
        else:
            message = edge_applicability_error(edge.type_str, source, target)
            if not message:
                continue
        violations.append(
            {
                "edge_id": edge.id,
                "type": edge.type_str,
                "source": edge.source,
                "target": edge.target,
                "source_type": source.type_str if source else None,
                "target_type": target.type_str if target else None,
                "message": message,
            }
        )
    return violations


# Warnings listed on one write result; the audit lists every violation.
MAX_RULE_WARNINGS = 20
RELATIONSHIP_RULE_WARNING = "relationship_rule"


def rule_warnings(
    edges: List[Edge], get_node: Callable[[str], Optional[Node]]
) -> Dict[str, Any]:
    """The ``warnings`` part of a write result: which of ``edges`` were saved
    although they break a relationship rule. Empty when none did."""
    # An endpoint a concurrent write has deleted since breaks no rule.
    violations = [
        v
        for v in applicability_violations(edges, get_node)
        if v["source_type"] is not None and v["target_type"] is not None
    ]
    if not violations:
        return {}
    return {
        "warnings": [
            {"code": RELATIONSHIP_RULE_WARNING, **violation}
            for violation in violations[:MAX_RULE_WARNINGS]
        ],
        "warning_count": len(violations),
    }
