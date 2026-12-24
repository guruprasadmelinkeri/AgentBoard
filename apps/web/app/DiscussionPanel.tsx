"use client";

import { FormEvent, useCallback, useEffect, useRef, useState } from "react";

type Thread = { id: string; projectId: string; title: string; createdAt: string };
type Message = { id: string; threadId: string; authorId: string; body: string; createdAt: string };
type Decision = { id: string; projectId: string; title: string; decision: string; rationale: string | null; supersedesId: string | null; createdAt: string };
type Page<T> = { items: T[]; nextOffset: number | null; hasMore: boolean };
const apiBase = process.env.NEXT_PUBLIC_API_BASE_URL ?? "http://localhost:8000";

async function api<T>(path: string, init?: RequestInit): Promise<T> {
  const response = await fetch(`${apiBase}${path}`, {
    ...init,
    credentials: "include",
    headers: { "Content-Type": "application/json", ...init?.headers },
  });
  if (!response.ok) throw new Error(response.status === 403 ? "You do not have access to this project." : `Request failed (${response.status}).`);
  return response.json() as Promise<T>;
}

export function DiscussionPanel({ projectId }: { projectId: string }) {
  const [threads, setThreads] = useState<Thread[]>([]);
  const [threadOffset, setThreadOffset] = useState(0);
  const [threadMore, setThreadMore] = useState(false);
  const [messageOffset, setMessageOffset] = useState(0);
  const [messageMore, setMessageMore] = useState(false);
  const [decisionOffset, setDecisionOffset] = useState(0);
  const [decisionMore, setDecisionMore] = useState(false);
  const [threadId, setThreadId] = useState("");
  const [messages, setMessages] = useState<Message[]>([]);
  const [decisions, setDecisions] = useState<Decision[]>([]);
  const [threadTitle, setThreadTitle] = useState("");
  const [message, setMessage] = useState("");
  const [decisionTitle, setDecisionTitle] = useState("");
  const [decisionText, setDecisionText] = useState("");
  const [rationale, setRationale] = useState("");
  const [supersedesId, setSupersedesId] = useState("");
  const [error, setError] = useState("");
  const messageGeneration = useRef(0);

  const refreshThreads = useCallback(async (offset = 0, append = false) => {
    const page = await api<Page<Thread>>(`/api/v1/projects/${projectId}/threads?offset=${offset}&limit=100`);
    setThreads((current) => {
      const merged = append ? [...current, ...page.items] : [...page.items, ...current.filter((item) => !page.items.some((fresh) => fresh.id === item.id))];
      return Array.from(new Map(merged.map((item) => [item.id, item])).values());
    });
    setThreadOffset((current) => Math.max(current, page.nextOffset ?? offset));
    setThreadMore(page.hasMore);
    setThreadId((current) => current || page.items[0]?.id || "");
  }, [projectId]);
  const refreshMessages = useCallback(async (id: string, offset = 0, append = false) => {
    if (!id) { setMessages([]); setMessageOffset(0); setMessageMore(false); return; }
    const generation = messageGeneration.current;
    const page = await api<Page<Message>>(`/api/v1/threads/${id}/messages?offset=${offset}&limit=100`);
    if (generation !== messageGeneration.current) return;
    setMessages((current) => {
      const sameThread = current.filter((item) => item.threadId === id);
      const merged = append ? [...page.items, ...sameThread] : [...sameThread, ...page.items];
      return Array.from(new Map(merged.map((item) => [item.id, item])).values()).sort(
        (left, right) => left.createdAt.localeCompare(right.createdAt) || left.id.localeCompare(right.id),
      );
    });
    setMessageOffset((current) => Math.max(current, page.nextOffset ?? offset));
    setMessageMore(page.hasMore);
  }, []);
  const refreshDecisions = useCallback(async (offset = 0, append = false) => {
    const page = await api<Page<Decision>>(`/api/v1/projects/${projectId}/decisions?offset=${offset}&limit=100`);
    setDecisions((current) => {
      const merged = append ? [...page.items, ...current] : [...page.items, ...current.filter((item) => !page.items.some((fresh) => fresh.id === item.id))];
      return Array.from(new Map(merged.map((item) => [item.id, item])).values());
    });
    setDecisionOffset((current) => Math.max(current, page.nextOffset ?? offset));
    setDecisionMore(page.hasMore);
  }, [projectId]);

  useEffect(() => {
    setError("");
    void Promise.all([refreshThreads(), refreshDecisions()]).catch((reason: Error) => setError(reason.message));
  }, [refreshDecisions, refreshThreads]);
  useEffect(() => {
    void refreshMessages(threadId).catch((reason: Error) => setError(reason.message));
  }, [refreshMessages, threadId]);
  useEffect(() => {
    let active = true;
    let socket: WebSocket | undefined;
    let retry: ReturnType<typeof setTimeout>;
    const connect = () => {
      const url = new URL("/api/v1/realtime", apiBase);
      url.protocol = url.protocol === "https:" ? "wss:" : "ws:";
      socket = new WebSocket(url);
      socket.onopen = () => socket?.send(JSON.stringify({ type: "subscribe", projectId }));
      socket.onmessage = (event) => {
        try {
          const update = JSON.parse(event.data) as { type?: string; eventType?: string; payload?: { threadId?: string } };
          if (update.type === "subscribed") {
            void refreshMessages(threadId);
            void refreshDecisions();
          } else if (update.eventType === "discussion.thread_created") {
            void refreshThreads();
          } else if (update.eventType === "discussion.message" && update.payload?.threadId === threadId) {
            void refreshMessages(threadId);
          } else if (update.eventType === "decision.recorded") {
            void refreshDecisions();
          }
        } catch { /* Ignore non-event acknowledgements. */ }
      };
      socket.onclose = () => { if (active) retry = setTimeout(connect, 1500); };
    };
    connect();
    return () => { active = false; clearTimeout(retry); socket?.close(); };
  }, [projectId, refreshDecisions, refreshMessages, threadId]);

  async function createThread(event: FormEvent<HTMLFormElement>) {
    event.preventDefault(); setError("");
    try {
      const created = await api<Thread>(`/api/v1/projects/${projectId}/threads`, { method: "POST", body: JSON.stringify({ title: threadTitle.trim() }) });
      messageGeneration.current += 1; setMessages([]); setThreads((current) => [created, ...current.filter((thread) => thread.id !== created.id)]); setThreadId(created.id); setThreadTitle(""); void refreshThreads();
    } catch (reason) { setError((reason as Error).message); }
  }
  async function postMessage(event: FormEvent<HTMLFormElement>) {
    event.preventDefault(); setError("");
    try {
      await api<Message>(`/api/v1/threads/${threadId}/messages`, { method: "POST", body: JSON.stringify({ body: message.trim() }) });
      setMessage(""); await refreshMessages(threadId);
    } catch (reason) { setError((reason as Error).message); }
  }
  async function recordDecision(event: FormEvent<HTMLFormElement>) {
    event.preventDefault(); setError("");
    try {
      await api<Decision>(`/api/v1/projects/${projectId}/decisions`, { method: "POST", body: JSON.stringify({ title: decisionTitle.trim(), decision: decisionText.trim(), rationale: rationale.trim() || null, supersedesId: supersedesId || null }) });
      setDecisionTitle(""); setDecisionText(""); setRationale(""); setSupersedesId(""); await refreshDecisions();
    } catch (reason) { setError((reason as Error).message); }
  }

  return <section aria-label="Project discussion and decisions" className="discussion-panel">
    <h3>Discussion</h3>
    {error && <p className="error" role="alert">{error}</p>}
    <form onSubmit={createThread}><label htmlFor={`thread-title-${projectId}`}>Start a thread</label><div className="form-row"><input id={`thread-title-${projectId}`} value={threadTitle} onChange={(event) => setThreadTitle(event.target.value)} maxLength={200} required placeholder="Topic"/><button disabled={!threadTitle.trim()}>Create</button></div></form>
    {threads.length > 0 && <><label htmlFor={`thread-select-${projectId}`}>Thread</label><select id={`thread-select-${projectId}`} value={threadId} onChange={(event) => { messageGeneration.current += 1; setMessages([]); setMessageOffset(0); setMessageMore(false); setThreadId(event.target.value); }}>{threads.map((thread) => <option key={thread.id} value={thread.id}>{thread.title}</option>)}</select>{threadMore && <button type="button" className="secondary-button" onClick={() => void refreshThreads(threadOffset, true)}>Load more threads</button>}<ul className="discussion-messages">{messages.map((item) => <li key={item.id}><p>{item.body}</p><small>{new Date(item.createdAt).toLocaleString()}</small></li>)}</ul>{messageMore && <button type="button" className="secondary-button" onClick={() => void refreshMessages(threadId, messageOffset, true)}>Load more messages</button>}<form onSubmit={postMessage}><label htmlFor={`message-${projectId}`}>Add a message</label><textarea id={`message-${projectId}`} value={message} onChange={(event) => setMessage(event.target.value)} maxLength={10000} required rows={3}/><button disabled={!message.trim()}>Post message</button></form></>}
    <h3>Decisions</h3>
    {decisions.length ? <ul>{decisions.map((item) => <li key={item.id}><strong>{item.title}</strong><p>{item.decision}</p>{item.rationale && <p className="muted">Rationale: {item.rationale}</p>}{item.supersedesId && <small>Supersedes an earlier decision</small>}</li>)}</ul> : <p className="muted">No decisions recorded yet.</p>}{decisionMore && <button type="button" className="secondary-button" onClick={() => void refreshDecisions(decisionOffset, true)}>Load more decisions</button>}
    <form onSubmit={recordDecision}><label htmlFor={`decision-title-${projectId}`}>Record a decision</label><input id={`decision-title-${projectId}`} value={decisionTitle} onChange={(event) => setDecisionTitle(event.target.value)} maxLength={200} required placeholder="Decision title"/><textarea aria-label="Decision" value={decisionText} onChange={(event) => setDecisionText(event.target.value)} maxLength={10000} required rows={3} placeholder="What did the team decide?"/><textarea aria-label="Rationale (optional)" value={rationale} onChange={(event) => setRationale(event.target.value)} maxLength={10000} rows={2} placeholder="Rationale (optional)"/><label htmlFor={`supersedes-${projectId}`}>Supersedes (optional)</label><select id={`supersedes-${projectId}`} value={supersedesId} onChange={(event) => setSupersedesId(event.target.value)}><option value="">No earlier decision</option>{decisions.map((item) => <option key={item.id} value={item.id}>{item.title}</option>)}</select><button disabled={!decisionTitle.trim() || !decisionText.trim()}>Save decision</button></form>
  </section>;
}
