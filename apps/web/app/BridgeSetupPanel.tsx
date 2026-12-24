"use client";

import { FormEvent, useEffect, useState } from "react";

type Bridge = {
  id: string;
  name: string;
  memberId: string;
  protocolVersion: string;
  lastSeenAt: string | null;
  revokedAt: string | null;
};
type PairedBridge = Bridge & { projectId: string; credential: string };

const apiBase = process.env.NEXT_PUBLIC_API_BASE_URL ?? "http://localhost:8000";

async function api<T>(path: string, init?: RequestInit): Promise<T> {
  const response = await fetch(`${apiBase}${path}`, {
    ...init,
    credentials: "include",
    headers: { "Content-Type": "application/json", ...init?.headers },
  });
  if (!response.ok) throw new Error(`Bridge request failed (${response.status}).`);
  if (response.status === 204) return undefined as T;
  return response.json() as Promise<T>;
}

export function BridgeSetupPanel({ projectId }: { projectId: string }) {
  const [bridges, setBridges] = useState<Bridge[]>([]);
  const [name, setName] = useState("My VS Code");
  const [paired, setPaired] = useState<PairedBridge | null>(null);
  const [error, setError] = useState("");
  const [copied, setCopied] = useState(false);

  async function refresh() {
    try {
      setBridges(await api<Bridge[]>(`/api/v1/projects/${projectId}/bridges`));
    } catch (reason) {
      setError((reason as Error).message);
    }
  }

  useEffect(() => { void refresh(); }, [projectId]);

  async function pair(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setError("");
    setCopied(false);
    try {
      const result = await api<PairedBridge>(`/api/v1/projects/${projectId}/bridges`, {
        method: "POST",
        body: JSON.stringify({ name: name.trim(), protocolVersion: "1" }),
      });
      setPaired(result);
      setBridges((current) => [result, ...current]);
    } catch (reason) {
      setError((reason as Error).message);
    }
  }

  async function copyCredential() {
    if (!paired) return;
    try {
      await navigator.clipboard.writeText(JSON.stringify({
        apiBaseUrl: `${apiBase.replace(/\/$/, "")}/api/v1`,
        projectId,
        bridgeId: paired.id,
        credential: paired.credential,
      }));
      setCopied(true);
    } catch {
      setError("Clipboard access was blocked. Copy the one-time setup data below.");
    }
  }

  async function revoke(bridgeId: string) {
    setError("");
    try {
      await api<void>(`/api/v1/bridges/${bridgeId}`, { method: "DELETE" });
      setBridges((current) => current.map((bridge) => bridge.id === bridgeId
        ? { ...bridge, revokedAt: new Date().toISOString() }
        : bridge));
      if (paired?.id === bridgeId) setPaired(null);
    } catch (reason) {
      setError((reason as Error).message);
    }
  }

  return <section aria-label="Local bridge setup" className="bridge-setup">
    <h3>Connect a local VS Code bridge</h3>
    <p className="muted">The bridge makes outbound connections and can only report activity from the configured project. Pairing grants access to this project for the selected teammate.</p>
    {error && <p className="error" role="alert">{error}</p>}
    <form onSubmit={pair}>
      <label htmlFor={`bridge-name-${projectId}`}>Bridge name</label>
      <div className="form-row">
        <input id={`bridge-name-${projectId}`} value={name} onChange={(event) => setName(event.target.value)} required maxLength={120}/>
        <button disabled={!name.trim()}>Pair bridge</button>
      </div>
    </form>
    {paired && <div className="invite-token" role="status">
      <strong>Copy this one-time credential into AgentBoard: Pair Bridge in VS Code.</strong>
      <p>It is shown only now. If you lose it, revoke this bridge and pair again.</p>
      <code>{JSON.stringify({ apiBaseUrl: `${apiBase.replace(/\/$/, "")}/api/v1`, projectId, bridgeId: paired.id, credential: paired.credential })}</code>
      <button type="button" className="secondary-button" onClick={() => void copyCredential()}>{copied ? "Copied" : "Copy setup data"}</button>
    </div>}
    {bridges.length > 0 && <ul>{bridges.map((bridge) => <li key={bridge.id}>
      <span>{bridge.name} · {bridge.revokedAt ? "revoked" : bridge.lastSeenAt ? `seen ${new Date(bridge.lastSeenAt).toLocaleString()}` : "not connected yet"}</span>
      {!bridge.revokedAt && <button type="button" className="secondary-button" onClick={() => void revoke(bridge.id)}>Revoke</button>}
    </li>)}</ul>}
  </section>;
}
