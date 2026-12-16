# Orchestration prompts

Prompts a user types into the assistant chat. They are suggestions, not
configuration: nothing here needs to be placed by an operator, and they carry
no extra permissions. The assistant still asks before any change to the graph.

## Set up a project

- "Create a project called <name> starting on <date> with workstreams <A>,
  <B> and <C>. Each workstream is owned by a team of the same name."
- "Add these tasks to the <workstream> workstream with durations in days:
  <list>. <Task X> depends on <Task Y>."
- "Add a milestone <name> on <date> that waits for <tasks>."
- "Here are my notes from the planning meeting: <paste>. Propose the tasks,
  dependencies, risks and decisions they imply, and check for existing nodes
  with similar names first."

## Understand the plan

- "What is the critical path to <milestone>? Show the chain and the durations
  you added."
- "Which tasks have five days of slack or less?"
- "Which work is blocked, and which milestones does it hold up?"
- "Which tasks are missing an owner, a duration or a status?"
- "Show me the dependencies of <workstream> on other workstreams."

## What if

- "What happens to go-live if <task> takes <n> days longer?"
- "If <issue> stays open for <n> days, which milestones move?"
- "Which risks affect work on the critical path, and how are they mitigated?"
- "What would the critical path be if <task> depended on <other task>
  instead? Do not change anything yet."

## Report and decide

- "Draft this week's status update for <project> with a RAG status."
- "List the decisions waiting for an owner and the milestones they affect."
- "Summarise what changed since the last status update."
- "Prepare three talking points for the sponsor about the go-live date."
