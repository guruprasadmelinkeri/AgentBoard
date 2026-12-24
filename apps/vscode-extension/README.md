# AgentBoard for VS Code

This extension is the VS Code approval surface for Module 9. It lists tasks assigned to the paired bridge, asks the owner to approve the current task revision, waits for the API's approval receipt, then starts Codex locally. A failed, rejected, or stale approval never starts Codex.

## Pair the extension

1. In the AgentBoard project board, pair this computer and copy the one-time pairing JSON.
2. In VS Code, run **AgentBoard: Configure Bridge** and paste the JSON into the masked input.
3. The extension stores the API URL, project ID, bridge ID, and credential using VS Code `SecretStorage`; it stores the configured repository root in local extension state.
4. Open the linked repository folder in VS Code. Run **AgentBoard: Show Connection Status** to verify the API connection and see how many tasks await approval.
5. Run **AgentBoard: Review Tasks**, choose a task, review its scope and acceptance criteria, then choose **Approve and start**. The extension creates a separate managed worktree and starts Codex there.
6. Use **AgentBoard: Link Codex Session** to explicitly share a running session, or **Unlink Codex Session** to stop the link. Only assistant output received after the server confirms the link enters the transcript outbox.
7. After review, run **AgentBoard: Review and Publish Task Branch**. Inspect the branch, changed paths, and diff summary. The extension stages, commits, and pushes only that task branch after you explicitly confirm. Pull request creation remains on the project board.
8. **AgentBoard: Unlink Bridge and Stop Repository Sharing** stops the repository observer and removes local credentials. Revoke the server credential from the project board to prevent future bridge requests.

The extension submits approval to `POST /bridges/{bridgeId}/tasks/{taskId}/approval` with the current `taskRevision`. The server validates bridge ownership, project, task revision, and status before returning `InProgress`; only then does the extension start Codex. Stale or revoked credentials fail closed.

## Codex integration

The adapter starts the user's local `codex app-server` over stdio, probes `codex --version`, initializes JSON-RPC, opens a thread in the task worktree, and starts a turn with the task scope and selected context. Codex authentication stays local and is not sent to AgentBoard. The adapter uses workspace-write/on-request policy and declines additional Codex permission requests; it never auto-approves shell or file access. Progress output is normalized into activity events. Session links are explicit and recorded through the bridge API. Assistant message deltas upload as private transcript artifacts only after the server confirms the link. They use a persistent retry queue with stable event IDs. Reasoning events are ignored; the extension does not scrape private VS Code state.

## Repository activity and task worktrees

The extension starts a Git status observer for the configured repository and each task worktree. It respects ignore rules, filters generated paths, redacts bounded diff content, and sends events through the local durable outbox. Task branches use a deterministic name and live in a managed directory under the user's home folder. The observer stops when VS Code deactivates the extension or the bridge is unlinked.

Codex app-server is experimental and can change across versions. A compatible CLI/protocol pair is required. If the local version or server startup is incompatible, the task will not start successfully; reconnect and retry only after checking the task state on the board.

## Development

From the repository root:

```sh
npm run typecheck --prefix apps/vscode-extension
npm test --prefix apps/vscode-extension
```

Tests use fake bridge and app-server boundaries; they do not require a live Codex account or workspace.
