# Project Orchestrator — walkthrough

This walkthrough uses the example project shipped in `graph.json`. Everything
in it is fictional; it is there so you can see the profile work before you
model your own project. Operator setup is in [README.md](README.md).

## The example project

**Atlas customer portal relaunch** replaces a legacy self-service site. It
starts on 2027-03-01 and is planned for go-live on 2027-05-17 (day 77). The
status date of the example is 2027-03-29.

| Workstream | Owner | Tasks |
| --- | --- | --- |
| Platform | Platform team | environments, customer API, identity, load testing |
| Data migration | Data team | profiling, field mapping, migration scripts, trial run, cut-over |
| Portal experience | Experience team | user research, design, front end, accessibility |
| Change and training | Customer service team | change plan, staff training, hypercare rota |

Four milestones — Architecture sign-off (done), Integration test complete,
Pilot launch and Go-live — wait on work across the workstreams through
DEPENDS_ON edges. Three risks, one open issue (a test environment quota that
blocks load testing), one decision taken (freeze API v1 scope) and one open
(which customers join the pilot), two stakeholders and one status update
complete the picture.

## Model your own project

1. Create one **Project**, then a **Workstream** per parallel stream, each
   PART_OF the project and OWNED_BY a **Team**.
2. Add **Tasks** PART_OF a workstream with `duration_days` and `status`, and
   **Milestones** PART_OF the project with a `target_date`.
3. Connect work with **DEPENDS_ON**, pointing from the later item to the item
   it waits for. Only finish-to-start dependencies are modelled.
4. Record **Risks** and **Issues** with AFFECTS or BLOCKS edges to the work
   they threaten, and **Decisions** with AFFECTS edges.
5. Keep owners as teams or roles. Do not put personal data in the graph.

You can ask the assistant to do each step from a description; it asks before
writing anything.

## Views

The profile ships two read-only templates:

- **Critical path to go-live** — the eight items on the critical path, left
  to right.
- **Dependencies by workstream** — every task and milestone in one lane per
  workstream, in columns ordered by earliest start, with DEPENDS_ON edges.

Insert a view into a session **by reference** (`insert_template` with
`mode: "reference"`) to show the example's own nodes; this changes only the
session. The default copy insertion creates new graph nodes with only the
name, type, summary, description, tags and subtypes of each item: templates
never carry `duration_days`, `status`, `percent_complete` or `target_date`.
The critical-path, slip and status procedures cannot run on a copy until you
add that data, so ask them about the example's own nodes. The views fit the
example project; save your own templates for your project.

## Worked scenario

Try these with the example loaded. The expected answers follow from the seed
data; an assistant's answer should agree with them.

**1. "What is the critical path to go-live?"** Go-live is reached on day 77
(2027-05-17), on target. The critical path runs through three workstreams:

1. Profile legacy customer data (Data migration, 8 days, done)
2. Define field mapping (Data migration, 10 days, done)
3. Architecture sign-off (milestone, day 18, done)
4. Build customer API layer (Platform, 25 days, in progress)
5. Build portal front end (Portal experience, 20 days)
6. Train support staff (Change and training, 10 days)
7. Set up hypercare rota (Change and training, 4 days)
8. Go-live

Near-critical: Final cut-over migration and Pilot launch have 1 day of slack,
Load and performance testing 3 days. The open risk "Customer API scope growth"
affects an item on the path and is mitigated by the decision to freeze API v1
scope.

**2. "What happens if the customer API slips five days?"** It has no slack, so
go-live moves five days, to day 82 (2027-05-22). Pilot launch also moves five
days.

**3. "Load testing stays blocked by the quota for four more days. What
moves?"** Load testing then finishes on day 75. Its slack is 2 days to the
pilot and 3 days to go-live, so Pilot launch moves 2 days (to day 75) and
Go-live 1 day (to day 78), through Final cut-over migration.

**4. "Draft this week's status update."** Amber: the next milestones are on
time, but the critical-path API is 40% done with a scope risk open, and load
testing is blocked with only a few days of slack. Decision needed: the pilot
customer segment, owned by the project office, affecting Pilot launch. The
assistant records the update only when you confirm it.

**5. "Which work has no owner or duration?"** None in the example. Add a task
without `duration_days` and ask again: the assistant should name it as a gap
instead of guessing a duration.

## Demo scenarios

- **Steering group in five minutes:** insert *Dependencies by workstream*,
  ask scenario 1, then scenario 3, then scenario 4.
- **New risk:** ask the assistant to add a risk that the identity provider
  contract renewal is late, affecting *Integrate identity provider*; then ask
  whether it threatens go-live (it does not: 41 days of slack).
- **Re-plan:** ask what changes if *Train support staff* can start from the
  designs instead of the built front end, i.e. depend on *Design system and
  screens*; ask for the new critical path before agreeing to the change.

More prompts: [prompts/orchestration-prompts.md](prompts/orchestration-prompts.md).
