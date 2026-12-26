# Review a sandbox task

For **Case review**, follow the [portal walkthrough](frontend.md#review-a-local-langgraph-investigation) or [inspect a CLI thread](multiagent-investigations.md#run-an-investigation). The LangGraph supervisor pauses at an interrupt. A reviewer can approve verified findings, reject the proposal or edit it for another audit.

The [classic investigator](architecture.md#the-demo-app) flags answers for review using `ledgerlens/verify/escalation.py` and `ledgerlens/policy_limits.py`. This page covers the separate `ledgerlens/review/` task model for a sandbox decision. The [queue simulator](queue.md) estimates waiting times from synthetic arrivals.

## The task

A task records the case, evidence, evidence hash, state, revision and history. The reviewer submits the hash of the evidence they read. Each accepted decision appends an event and advances the revision.

## The states

A task is in one of six states.

| The state | What it means |
| --- | --- |
| `queued` | the task awaits a reviewer |
| `in_review` | a reviewer has the task and is reading it |
| `approved_for_sandbox` | the reviewer approved the change for the branch of the sandbox |
| `rejected` | the reviewer refused the change |
| `request_more_evidence` | the reviewer asked for evidence that the case does not have |
| `escalated` | the reviewer sent the case further up |

The [transition table](../ledgerlens/review/state_machine.py) accepts `approved`, `rejected`, `request_more_evidence` or `escalated` from either `queued` or `in_review`. The caller supplies the starting state. Opening a task reads it without advancing its state.

## The checks before a transition

A refusal leaves the task and its history intact.

1. The request must carry a session. Supplying a separate reviewer identity causes a refusal.
2. The expected revision must match the task. A stale revision returns `conflict`.
3. The evidence hash must match. When the caller supplies a current snapshot digest, it must match the task's digest.
4. Every decision requires evidence and a reason from the reviewer. A cancelled run blocks the decision.

## The route

The [route helpers](../ledgerlens/review/routes.py) look up a case in the caller's task mapping. Both `open_task` and `decide` check the session owner. A successful decision returns the updated task for the caller to store. A refusal returns a code, a reason and `task: null`. The codes distinguish an unknown case from a case owned by another session.

| The code | What it means |
| --- | --- |
| `ok` | the task was served or the decision applied |
| `forbidden` | the session lacks access or the decision failed another validation check |
| `conflict` | the revision the decision was taken over is no longer the current one |
| `not_found` | there is no task for that case |

## Decision scope

The reviewer supplies the decision and its reason. Text inside an evidence record cannot approve a task. A decision references the existing run and does not trigger a new model call or move money.

The task helpers require a caller-supplied mapping. Escalation does not create a task automatically. An approval records the sandbox decision without applying a mutation to the branch. The LangGraph service stores its own decisions and checkpoints in PostgreSQL.

[ADR-087](decisions/ADR-087-the-review-is-a-typed-task-the-identity-of-the-reviewer-is-the-session-and-the-agent-never-decides.md)
defines the review task and
[ADR-088](decisions/ADR-088-the-queue-of-the-review-is-a-simulation-with-fictional-defaults-and-its-capacity-is-never-a-plan-of-a-team.md)
defines the simulator.
