---
name: Status Update
description: Draft a dated status update for a project or workstream from the plan in the graph, and record it after confirmation.
when-to-use: Use when the user asks for a status report, a weekly update, a RAG status, or a summary for a sponsor or steering group.
allowed-tools: search_graph get_node_details get_related_nodes add_nodes
effort: medium
version: "1.0"
---

## Goal

Produce a short, evidence-based status update and, once the user confirms,
store it as a StatusUpdate node so status history stays in the graph.

## Steps

1. **Scope.** Resolve the Project or Workstream with `search_graph`. Read the
   most recent StatusUpdate that REPORTS_ON it, if any, to describe changes
   since then.
2. **Gather facts.**
   - Milestones of the project with `status` and `target_date`.
   - Tasks with `status: blocked`, and open Issue nodes with their BLOCKS
     targets.
   - Open Risk nodes rated `impact: high`, and the work they AFFECT.
   - Decision nodes with `status: proposed` that AFFECT the project's work.
3. **Check the end date.** Apply the Critical Path skill to the next open
   milestone and compare its computed finish with its `target_date`.
4. **Rate.** Green: next milestone on time and nothing blocked on its critical
   path. Amber: slack used up or a blocked item with slack left, or a
   high-impact risk open on the critical path. Red: a milestone is computed to
   miss its target date. State the reason in one sentence.
5. **Draft.** Present the update to the user before writing anything.
6. **Record on confirmation.** Only after the user confirms, call `add_nodes`
   with one StatusUpdate node (`reporting_date` today, `rag_status`) and one
   REPORTS_ON edge to the project or workstream. Never update older
   StatusUpdate nodes.

## Output format

- Headline: RAG status and the one-sentence reason.
- Progress since the previous update.
- Milestones: next one with computed finish versus target.
- Blockers and open issues, each with owner team.
- Decisions needed, each with owner and the milestone it affects.
- Top risks on the critical path.
