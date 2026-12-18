---
name: Slip Impact
description: Work out which milestones move, and by how much, if a task slips or is blocked.
when-to-use: Use when the user asks what happens if a task is late, takes longer, or stays blocked, or which milestones an issue or risk threatens.
allowed-tools: search_graph get_node_details get_related_nodes
effort: medium
version: "1.0"
---

## Goal

Translate a delay on one item into its effect on downstream milestones, using
slack so the answer is a number of days, not a list of everything connected.

## Steps

1. **Resolve the item and the delay.** Find the Task, Milestone, Issue or
   Risk with `search_graph`. For an Issue or Risk, the affected items are the
   targets of its BLOCKS and AFFECTS edges. Ask for the delay in days if the
   user gives none; for a blocking Issue, ask how long it is expected to stay
   open.
2. **Find downstream work.** Items that depend on the delayed one are the
   *sources* of DEPENDS_ON edges pointing at it. Walk them with
   `get_related_nodes` (`relationship_types: ["DEPENDS_ON"]`) until you reach
   milestones.
3. **Compute the effect.** Follow the Critical Path skill's forward pass once
   with the original durations and once with the delay added. A milestone
   moves by the difference in its finish. A delay no larger than the item's
   slack moves nothing.
4. **Name the levers.** For each milestone that moves, list the items on its
   new critical path that are not done, with owner team, so the user can see
   where time could be recovered. Mention decisions and mitigations already
   linked by MITIGATED_BY.

## Output format

- The delayed item, the assumed delay, and its slack before the delay.
- Each affected milestone: old finish, new finish, days moved.
- Milestones that do not move, with the remaining slack.
- Recovery levers.

Do not change dates, durations or status. If the user wants the delay recorded,
propose the exact `update_node` change and wait for confirmation.
