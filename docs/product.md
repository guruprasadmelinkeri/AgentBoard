# Product Vision and MVP

**Status: Agreed MVP baseline.** This document records the product boundaries and MVP scope agreed for initial implementation.

## Vision

Build a unified collaborative workspace for startups and small teams to discuss ideas, make decisions, divide work, and coordinate coding agents. The product reduces the time and friction of switching between coding tools and external channels such as Slack or Teams to share tasks and updates. The team's existing GitHub repository remains the source of truth for code and stays under the team's control.

## Users and Problem

Team members often work independently with coding agents on their own computers. Context, decisions, progress, and code changes can drift between people and agents, while coordination happens in separate tools. A central board should make project discussion, task ownership, agent questions, and repository activity visible to the team.

## Agreed MVP Boundaries

- **Audience:** Startups and small teams coordinating human work and local coding agents.
- **Task creation:** Humans discuss work and create and scope tasks. An in-product AI brainstorming participant or AI task author is a later feature, to be evaluated with paid pilot users.
- **First agent and IDE:** Start with Codex and VS Code. Design the local bridge so support for other agents and development environments can be added later.
- **Code hosting:** Teams connect an existing GitHub repository they own and maintain; the product does not host a replacement repository.
- **Execution approval:** A person must approve a task before their local Codex begins. VS Code is the first approval surface. Phone approval is later.
- **Visibility:** Board updates and explicitly linked agent transcripts are visible to the whole team in the MVP. Per-user or per-role viewing permissions are later.
- **Agent autonomy:** Agents may share context and ask questions through the board. Automatic agent-to-agent execution or changes are later.
- **Planning:** Do not use priority-based blocking. Split work into independently executable tasks during planning.

## Proposed MVP Workflow

1. A team connects its existing GitHub repository and each participant configures the corresponding local project folder or repository with the workspace and local bridge.
2. A central teammate or team lead discusses and delegates work to the team. Before local execution, each task has an individual teammate as its owner so the task reaches the right person's linked Codex setup.
3. A task includes a title, goal and scope, relevant discussion or decisions, and acceptance criteria. Keep it in draft until the team considers its scope clear enough to execute independently. The task owner approves it in VS Code; approval authorizes starting work, not accepting or merging the resulting code.
4. Codex receives task-specific context and begins only after approval. Suggested task states are **Draft**, **Ready**, **Awaiting Approval**, **In Progress**, **Needs Input**, **Review**, and **Done**. Questions and requests for another person's decision go to the board and wait for that human's response.
5. The board provides project-level discussion and decision records, plus task-specific discussion. Humans can brainstorm and decide on the board; agents can post questions, structured progress, blockers, decisions, and results there. External chat integrations and an AI discussion participant are out of MVP scope.
6. The bridge reports repository changes from the configured local project folder to the board whether they came from Codex or direct teammate edits. This reporting does not depend on a task being initiated from the board or a Codex session being linked. Batch rapid file events into readable change updates; include affected paths and change summaries, with diffs available as useful. No per-change approval is required after the teammate configures the folder.
7. Agent conversation transcripts are stored separately and shared team-wide only when a teammate explicitly links that session. Do not assume every agent exposes hidden internal reasoning; store the conversation and rationale it actually provides. Sharing transcripts with other agents is deferred.
8. For task work, use an isolated branch and return code changes through a pull request to the team's GitHub repository. Humans review and merge changes. Report direct local edits to the board, but do not automatically commit or push them on the teammate's behalf.

## Proposed Scope and Safety Decisions

- The configured local project folder is the boundary for automatic change reporting. Reporting covers direct and agent-made file changes there; work outside it is not captured. The folder configuration itself is the teammate's opt-in to team-visible reporting.
- The workspace should show activity in a useful feed rather than create one board message per keystroke or save. It should identify the person or linked agent when known and associate changes with a task or branch when possible; otherwise show them as project activity.
- The bridge should respect the repository's normal Git ignore rules and avoid treating Git metadata, dependency caches, or generated build output as meaningful code changes. Secret detection/redaction should be considered before transmitting diffs; exact behavior must be settled before implementation because updates are team-visible.
- If an agent identifies that work has expanded beyond task scope or may affect shared interfaces, configuration, or other features, it should post the risk and pause for human review before proceeding. The MVP need not promise automatic architectural impact detection. Every pull request remains subject to human review.
- If the assigned teammate's bridge is offline, keep the task waiting for that teammate; do not silently reroute it to someone else's machine or agent.
- Give agents relevant task details, related board discussion, and recorded project decisions rather than forwarding the entire board or all transcripts by default. Let agents request missing context through the board.

## Acceptance Criteria for the MVP

- A team can connect its existing GitHub project and a teammate can configure its local project folder and Codex bridge.
- A lead can create a scoped task, delegate it to the team, and identify an individual owner for execution.
- The owner receives an approval request in VS Code; Codex does not start until the owner approves.
- Humans can discuss project work and decisions on the board, and agents can ask questions and publish structured updates there.
- Changes made by Codex or directly by a teammate in the configured project folder appear as readable project activity without per-change approval; explicitly linked transcripts are stored separately and team-visible.
- Task code changes are isolated on a branch and returned as a pull request for human review.

## Later Features

An AI participant that joins brainstorming and proposes tasks; phone approval; user-specific permissions for updates and transcripts; broader agent and IDE integrations; automatic agent-to-agent execution; and priority-based scheduling are not part of the MVP.

## Pilot Learning Goals

The product's intended outcome is less coordination friction and time spent relaying work between coding tools and team communication channels. In paid pilots, learn whether teams can coordinate discussion, assignment, approvals, and updates in the workspace with less manual relaying. Establish a baseline and useful measures with pilot teams rather than assuming a numerical target now.
