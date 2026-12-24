"use client";

import { useCallback, useEffect, useRef, useState } from "react";

type Activity = { eventId: string; cursor: string; projectId: string; eventType: string; occurredAt: string; payload: Record<string, unknown> };
type Page = { items: Activity[]; nextCursor: string | null; hasMore: boolean };
const apiBase = process.env.NEXT_PUBLIC_API_BASE_URL ?? "http://localhost:8000";

export function ActivityFeed({ projectId }: { projectId: string }) {
  const [items, setItems] = useState<Activity[]>([]);
  const [hasMore, setHasMore] = useState(false);
  const [error, setError] = useState("");
  const cursor = useRef<string | null>(null);
  const known = useRef(new Set<string>());

  const add = useCallback((events: Activity[]) => {
    const fresh = events.filter((event) => !known.current.has(event.eventId));
    fresh.forEach((event) => known.current.add(event.eventId));
    if (fresh.length) setItems((current) => [...current, ...fresh]);
    if (events.length) cursor.current = events[events.length - 1].cursor;
  }, []);

  const load = useCallback(async () => {
    const query = new URLSearchParams({ projectId, limit: "100" });
    if (cursor.current) query.set("after", cursor.current);
    const response = await fetch(`${apiBase}/api/v1/activity?${query}`, { credentials: "include" });
    if (!response.ok) throw new Error(`Activity request failed (${response.status})`);
    const page = (await response.json()) as Page;
    add(page.items);
    setHasMore(page.hasMore);
  }, [add, projectId]);

  useEffect(() => {
    let active = true;
    let socket: WebSocket | undefined;
    let retry: ReturnType<typeof setTimeout>;
    const connect = async () => {
      try { await load(); } catch (reason) { if (active) setError((reason as Error).message); }
      if (!active) return;
      const url = new URL("/api/v1/realtime", apiBase);
      url.protocol = url.protocol === "https:" ? "wss:" : "ws:";
      socket = new WebSocket(url);
      socket.onopen = () => socket?.send(JSON.stringify({ type: "subscribe", projectId, ...(cursor.current ? { after: cursor.current } : {}) }));
      socket.onmessage = (message) => {
        try {
          const value = JSON.parse(message.data) as Activity & { type?: string };
          if (value.type === "subscribed") void load().catch((reason: Error) => setError(reason.message));
          else if (value.eventId) add([value]);
        }
        catch { setError("Received an unreadable activity update."); }
      };
      socket.onclose = () => { if (active) retry = setTimeout(connect, 1500); };
    };
    void connect();
    return () => { active = false; clearTimeout(retry); socket?.close(); };
  }, [add, load, projectId]);

  return <section aria-label="Project activity"><h3>Activity</h3>{error && <p className="error" role="status">{error}</p>}{items.length ? <ul>{items.map((event) => {
    const artifactId = typeof event.payload.artifactId === "string" ? event.payload.artifactId : null;
    const pullRequestUrl = typeof event.payload.url === "string" ? event.payload.url : null;
    return <li key={event.eventId}><strong>{event.eventType}</strong><small> {new Date(event.occurredAt).toLocaleString()}</small><pre>{JSON.stringify(event.payload, null, 2)}</pre>{event.eventType === "artifact.uploaded" && artifactId && <a href={`${apiBase}/api/v1/artifacts/${encodeURIComponent(artifactId)}`}>Open private artifact</a>}{event.eventType === "task.pull_request_created" && pullRequestUrl && <a href={pullRequestUrl} target="_blank" rel="noreferrer">Open pull request</a>}</li>;
  })}</ul> : <p className="muted">No project activity yet.</p>}{hasMore && <button className="secondary-button" onClick={() => void load()}>Load more activity</button>}</section>;
}
