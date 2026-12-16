---
name: Critical Path
description: Find the chain of dependent work that decides when a milestone can be reached, and the slack on everything else.
when-to-use: Use when the user asks for the critical path, what decides the end date, which tasks have slack, or what must not slip.
allowed-tools: search_graph get_node_details get_related_nodes
effort: medium
version: "1.0"
---

## Goal

Name the critical path to a milestone, its length in days, and the slack of
near-critical work, from the DEPENDS_ON edges and `duration_days` in the graph.

## Steps

1. **Resolve the milestone.** Use `search_graph` with node type `Milestone`.
   If the user names none, use the project's last milestone (the one no other
   work depends on). Ask when several projects match.
2. **Collect the network.** Call `get_related_nodes` on the milestone with
   `relationship_types: ["DEPENDS_ON"]` and enough depth to reach work with no
   dependencies (start at 10, raise it if the deepest nodes still have
   DEPENDS_ON edges). Keep only edges whose source depends on the target.
3. **Check the data.** List every Task without `duration_days` and every
   DEPENDS_ON cycle. Do not guess a duration: report the gap and compute with
   what is present only if the user agrees.
4. **Forward pass.** Earliest finish of an item = largest earliest finish among
   the items it depends on, plus its own `duration_days` (milestones add 0).
5. **Trace back.** From the milestone, repeatedly step to the dependency with
   the largest earliest finish. That chain is the critical path. On a tie,
   report both chains.
6. **Backward pass and slack.** The milestone's latest finish is its earliest
   finish. Any other item's latest finish = smallest (latest finish −
   `duration_days`) among the items that depend on it. Slack = latest finish −
   earliest finish; it is 0 on the critical path. Report items with slack of 5
   days or less as near-critical.

## Output format

- Milestone, its computed finish in days from project start, and its
  `target_date` if set.
- The critical path as a numbered list: name, workstream, duration, status.
- Near-critical items with their slack.
- Open Issue nodes that BLOCK, and Risk nodes that AFFECT, any item on the path.
- Data gaps found in step 3.

Do not change any node. Offer to show the path on the canvas.
