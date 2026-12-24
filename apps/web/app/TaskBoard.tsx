"use client";

import { FormEvent, useEffect, useRef, useState } from "react";

type TaskStatus = "Draft" | "Ready" | "AwaitingApproval" | "InProgress" | "NeedsInput" | "Review" | "Done" | "Cancelled";
type Task = { id: string; projectId: string; title: string; goal: string; acceptanceCriteria: string; ownerId: string | null; status: TaskStatus; revision: number; decisionIds: string[]; threadIds: string[] };
type Member = { id: string; displayName: string; email: string; role: string };
type Ref = { id: string; title: string };
type Page<T> = { items: T[]; nextOffset: number | null; hasMore: boolean };
type Context = { task: Task; decisions: Array<{ id: string; title: string }>; threads: Array<{ threadId: string; title: string; messages: Array<{ body: string; createdAt: string }> }> };
type TaskThread = { id: string; projectId: string; title: string; createdAt: string };
type ThreadMessage = { id: string; threadId: string; authorId: string; body: string; createdAt: string };
type PullRequest = { number: number; url: string; title: string; state: string; headBranch: string; baseBranch: string };
const apiBase = process.env.NEXT_PUBLIC_API_BASE_URL ?? "http://localhost:8000";
const statuses: TaskStatus[] = ["Draft", "Ready", "AwaitingApproval", "NeedsInput", "Review", "Done", "Cancelled"];

async function api<T>(path: string, init?: RequestInit): Promise<T> {
  const response = await fetch(`${apiBase}${path}`, { ...init, credentials: "include", headers: { "Content-Type": "application/json", ...init?.headers } });
  if (!response.ok) throw new Error(response.status === 403 ? "You do not have access to this project." : `Request failed (${response.status}).`);
  return response.json() as Promise<T>;
}

export function TaskBoard({ projectId }: { projectId: string }) {
  const [tasks, setTasks] = useState<Task[]>([]);
  const [members, setMembers] = useState<Member[]>([]);
  const [decisions, setDecisions] = useState<Ref[]>([]);
  const [threads, setThreads] = useState<Ref[]>([]);
  const [selected, setSelected] = useState<Task | null>(null);
  const [context, setContext] = useState<Context | null>(null);
  const [taskThreads, setTaskThreads] = useState<TaskThread[]>([]);
  const [activeThreadId, setActiveThreadId] = useState("");
  const [threadMessages, setThreadMessages] = useState<ThreadMessage[]>([]);
  const [newThreadTitle, setNewThreadTitle] = useState("");
  const [newThreadMessage, setNewThreadMessage] = useState("");
  const [prBranch, setPrBranch] = useState("");
  const [pullRequest, setPullRequest] = useState<PullRequest | null>(null);
  const [title, setTitle] = useState("");
  const [goal, setGoal] = useState("");
  const [criteria, setCriteria] = useState("");
  const [ownerId, setOwnerId] = useState("");
  const [decisionIds, setDecisionIds] = useState<string[]>([]);
  const [threadIds, setThreadIds] = useState<string[]>([]);
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(true);
  const contextRequest = useRef(0);
  const taskThreadsRequest = useRef(0);
  const messagesRequest = useRef(0);

  async function load() {
    setLoading(true); setError("");
    try {
      const [taskPage, teamMembers, decisionPage, threadPage] = await Promise.all([
        api<Page<Task>>(`/api/v1/projects/${projectId}/tasks?limit=100&offset=0`),
        api<Member[]>(`/api/v1/projects/${projectId}/members`),
        api<Page<{ id: string; title: string }>>(`/api/v1/projects/${projectId}/decisions?limit=100`),
        api<Page<{ id: string; title: string }>>(`/api/v1/projects/${projectId}/threads?limit=100`),
      ]);
      setTasks(taskPage.items); setMembers(teamMembers); setDecisions(decisionPage.items); setThreads(threadPage.items);
    } catch (reason) { setError((reason as Error).message); }
    finally { setLoading(false); }
  }

  useEffect(() => { void load(); }, [projectId]);

  async function refreshContext(task: Task) {
    const requestId = ++contextRequest.current;
    try {
      const result = await api<Context>(`/api/v1/tasks/${task.id}/context`);
      if (requestId !== contextRequest.current) return;
      setContext(result);
      setDecisionIds(result.decisions.map((decision) => decision.id));
      setThreadIds(result.threads.map((thread) => thread.threadId));
    }
    catch (reason) { if (requestId === contextRequest.current) setError((reason as Error).message); }
  }

  async function loadTaskThreads(taskId: string) {
    const requestId = ++taskThreadsRequest.current;
    try {
      const result = await api<TaskThread[]>(`/api/v1/tasks/${taskId}/threads`);
      if (requestId !== taskThreadsRequest.current) return;
      setTaskThreads(result); setActiveThreadId(result[0]?.id ?? "");
    } catch (reason) { if (requestId === taskThreadsRequest.current) setError((reason as Error).message); }
  }

  async function loadThreadMessages(threadId: string) {
    const requestId = ++messagesRequest.current;
    if (!threadId) { setThreadMessages([]); return; }
    try {
      const page = await api<Page<ThreadMessage>>(`/api/v1/threads/${threadId}/messages?limit=100&offset=0`);
      if (requestId !== messagesRequest.current) return;
      setThreadMessages(page.items);
    } catch (reason) { if (requestId === messagesRequest.current) setError((reason as Error).message); }
  }

  function selectTask(task: Task) {
    setContext(null); setTaskThreads([]); setActiveThreadId(""); setThreadMessages([]);
    setSelected(task); setTitle(task.title); setGoal(task.goal); setCriteria(task.acceptanceCriteria); setOwnerId(task.ownerId ?? "");
    setDecisionIds(task.decisionIds ?? []); setThreadIds(task.threadIds ?? []); void refreshContext(task);
    void loadTaskThreads(task.id);
  }

  async function createTask(event: FormEvent<HTMLFormElement>) {
    event.preventDefault(); setError("");
    try {
      const task = await api<Task>(`/api/v1/projects/${projectId}/tasks`, { method: "POST", body: JSON.stringify({ title: title.trim(), goal: goal.trim(), acceptanceCriteria: criteria.trim(), ownerId: ownerId || null }) });
      setTasks((current) => [task, ...current]); selectTask(task);
    } catch (reason) { setError((reason as Error).message); }
  }

  async function saveTask(event: FormEvent<HTMLFormElement>) {
    event.preventDefault(); if (!selected) return; setError("");
    try {
      const task = await api<Task>(`/api/v1/tasks/${selected.id}`, { method: "PATCH", body: JSON.stringify({ expectedRevision: selected.revision, title: title.trim(), goal: goal.trim(), acceptanceCriteria: criteria.trim(), ownerId: ownerId || null }) });
      setSelected(task); setTasks((current) => current.map((item) => item.id === task.id ? task : item));
    } catch (reason) { setError((reason as Error).message); }
  }

  async function saveContext() {
    if (!selected) return; setError("");
    try {
      const task = await api<Task>(`/api/v1/tasks/${selected.id}/context`, { method: "PUT", body: JSON.stringify({ expectedRevision: selected.revision, decisionIds, threadIds }) });
      setSelected(task); setTasks((current) => current.map((item) => item.id === task.id ? task : item)); await refreshContext(task);
    } catch (reason) { setError((reason as Error).message); }
  }

  async function transition(status: TaskStatus) {
    if (!selected) return; setError("");
    try {
      const task = await api<Task>(`/api/v1/tasks/${selected.id}/transition`, { method: "POST", body: JSON.stringify({ expectedRevision: selected.revision, status }) });
      setSelected(task); setTasks((current) => current.map((item) => item.id === task.id ? task : item));
    } catch (reason) { setError((reason as Error).message); }
  }

  async function createTaskThread(event: FormEvent<HTMLFormElement>) {
    event.preventDefault(); if (!selected) return;
    try {
      const thread = await api<TaskThread>(`/api/v1/tasks/${selected.id}/threads`, { method: "POST", body: JSON.stringify({ title: newThreadTitle.trim() }) });
      setTaskThreads((current) => [thread, ...current]); setActiveThreadId(thread.id); setNewThreadTitle("");
    } catch (reason) { setError((reason as Error).message); }
  }

  async function postThreadMessage(event: FormEvent<HTMLFormElement>) {
    event.preventDefault(); if (!activeThreadId) return;
    try {
      await api<ThreadMessage>(`/api/v1/threads/${activeThreadId}/messages`, { method: "POST", body: JSON.stringify({ body: newThreadMessage.trim() }) });
      setNewThreadMessage(""); await loadThreadMessages(activeThreadId);
    } catch (reason) { setError((reason as Error).message); }
  }

  async function createPullRequest(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!selected) return;
    setError("");
    try {
      const latest = await api<Task>(`/api/v1/tasks/${selected.id}`);
      const result = await api<PullRequest>(`/api/v1/projects/${latest.projectId}/tasks/${latest.id}/pull-request`, {
        method: "POST",
        body: JSON.stringify({
          taskRevision: latest.revision,
          headBranch: prBranch.trim(),
          title: latest.title,
          body: `Goal and scope:\n${latest.goal}\n\nAcceptance criteria:\n${latest.acceptanceCriteria}`,
        }),
      });
      setPullRequest(result);
    } catch (reason) { setError((reason as Error).message); }
  }

  useEffect(() => { void loadThreadMessages(activeThreadId); }, [activeThreadId]);

  return <section className="discussion-panel" aria-label="Project tasks">
    <h3>Tasks</h3>{error && <p className="error" role="alert">{error}</p>}
    {loading ? <p className="muted">Loading tasks…</p> : tasks.length ? <ul>{tasks.map((task) => <li key={task.id}><button type="button" className="team" onClick={() => selectTask(task)}>{task.title}<span>{task.status} · revision {task.revision}</span></button></li>)}</ul> : <p className="muted">No tasks yet.</p>}
    <form onSubmit={selected ? saveTask : createTask}>
      <label htmlFor={`task-title-${projectId}`}>{selected ? "Task title" : "Create a task"}</label><input id={`task-title-${projectId}`} value={title} onChange={(event) => setTitle(event.target.value)} required maxLength={200} placeholder="Task title"/>
      <label htmlFor={`task-goal-${projectId}`}>Goal and scope</label><textarea id={`task-goal-${projectId}`} value={goal} onChange={(event) => setGoal(event.target.value)} required maxLength={10000} rows={3}/>
      <label htmlFor={`task-criteria-${projectId}`}>Acceptance criteria</label><textarea id={`task-criteria-${projectId}`} value={criteria} onChange={(event) => setCriteria(event.target.value)} required maxLength={10000} rows={3}/>
      <label htmlFor={`task-owner-${projectId}`}>Individual owner</label><select id={`task-owner-${projectId}`} value={ownerId} onChange={(event) => setOwnerId(event.target.value)}><option value="">Unassigned</option>{members.map((member) => <option key={member.id} value={member.id}>{member.displayName} ({member.email})</option>)}</select>
      <button disabled={!title.trim() || !goal.trim() || !criteria.trim()}>{selected ? "Save task" : "Create draft"}</button>
    </form>
    {selected && <>
      <p className="muted">Status: {selected.status}. Changes require revision {selected.revision}. Awaiting Approval queues the task for its owner; it does not start execution.</p>
      <label htmlFor={`task-status-${projectId}`}>Move task to</label><select id={`task-status-${projectId}`} value="" onChange={(event) => { if (event.target.value) void transition(event.target.value as TaskStatus); }}><option value="">Choose status</option>{statuses.filter((status) => status !== selected.status).map((status) => <option key={status} value={status}>{status}</option>)}</select>
      <h4>Context references</h4><label>Decisions</label>{decisions.map((decision) => <label key={decision.id}><input type="checkbox" checked={decisionIds.includes(decision.id)} onChange={(event) => setDecisionIds((current) => event.target.checked ? [...current, decision.id] : current.filter((id) => id !== decision.id))}/>{decision.title}</label>)}
      <label>Discussion threads</label>{threads.map((thread) => <label key={thread.id}><input type="checkbox" checked={threadIds.includes(thread.id)} onChange={(event) => setThreadIds((current) => event.target.checked ? [...current, thread.id] : current.filter((id) => id !== thread.id))}/>{thread.title}</label>)}
      <button type="button" className="secondary-button" onClick={() => void saveContext()}>Save context</button>
      <h4>Selected context</h4>{context ? <div><p>{context.decisions.length} decisions · {context.threads.length} threads</p>{context.threads.map((thread) => <article key={thread.threadId}><strong>{thread.title}</strong>{thread.messages.map((message, index) => <p key={`${thread.threadId}-${index}`}>{message.body}</p>)}</article>)}</div> : <p className="muted">Loading selected context…</p>}
      <h4>Task discussion</h4>
      {taskThreads.length > 0 && <select aria-label="Task discussion thread" value={activeThreadId} onChange={(event) => setActiveThreadId(event.target.value)}>{taskThreads.map((thread) => <option key={thread.id} value={thread.id}>{thread.title}</option>)}</select>}
      {activeThreadId && <><ul>{threadMessages.map((item) => <li key={item.id}>{item.body}<small> {new Date(item.createdAt).toLocaleString()}</small></li>)}</ul><form onSubmit={postThreadMessage}><label htmlFor={`task-message-${selected.id}`}>Add to task discussion</label><textarea id={`task-message-${selected.id}`} rows={2} maxLength={10000} required value={newThreadMessage} onChange={(event) => setNewThreadMessage(event.target.value)}/><button disabled={!newThreadMessage.trim()}>Post message</button></form></>}
      <form onSubmit={createTaskThread}><label htmlFor={`task-thread-${selected.id}`}>Create task discussion thread</label><input id={`task-thread-${selected.id}`} maxLength={200} required value={newThreadTitle} onChange={(event) => setNewThreadTitle(event.target.value)} placeholder="Thread topic"/><button disabled={!newThreadTitle.trim()}>Create thread</button></form>
      {(selected.status === "InProgress" || selected.status === "Review") && <form onSubmit={createPullRequest}>
        <h4>Return task changes</h4>
        <p className="muted">Push the task branch from VS Code first. AgentBoard creates the pull request but does not push or merge code.</p>
        <label htmlFor={`task-pr-branch-${selected.id}`}>Pushed task branch</label>
        <input id={`task-pr-branch-${selected.id}`} value={prBranch} onChange={(event) => setPrBranch(event.target.value)} required maxLength={255} placeholder={`agentboard/task-${selected.id}`}/>
        <button disabled={!prBranch.trim()}>Create pull request</button>
        {pullRequest && <p role="status"><a href={pullRequest.url} target="_blank" rel="noreferrer">Pull request #{pullRequest.number}: {pullRequest.title}</a></p>}
      </form>}
    </>}
  </section>;
}
