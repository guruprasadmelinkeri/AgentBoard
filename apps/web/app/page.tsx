"use client";

import { useEffect, useState } from "react";
import { ActivityFeed } from "./ActivityFeed";
import { BridgeSetupPanel } from "./BridgeSetupPanel";
import { DiscussionPanel } from "./DiscussionPanel";
import { GitHubLinkPanel } from "./GitHubLinkPanel";

type User = { id: string; email: string; displayName: string };
type Team = { id: string; name: string; role: "owner" | "admin" | "member" };
type Project = { id: string; teamId: string; name: string };

const apiBase = process.env.NEXT_PUBLIC_API_BASE_URL ?? "http://localhost:8000";

async function api<T>(path: string, init?: RequestInit): Promise<T> {
  const response = await fetch(`${apiBase}${path}`, {
    ...init,
    credentials: "include",
    headers: { "Content-Type": "application/json", ...init?.headers },
  });
  if (!response.ok) throw new Error(response.status === 401 ? "Sign in to continue." : `Request failed (${response.status}).`);
  if (response.status === 204) return undefined as T;
  return response.json() as Promise<T>;
}

export default function Home() {
  const [user, setUser] = useState<User | null>(null);
  const [teams, setTeams] = useState<Team[]>([]);
  const [projects, setProjects] = useState<Project[]>([]);
  const [teamName, setTeamName] = useState("");
  const [invitationToken, setInvitationToken] = useState("");
  const [newInvitation, setNewInvitation] = useState("");
  const [activeTeam, setActiveTeam] = useState<Team | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");

  useEffect(() => {
    api<User>("/api/v1/auth/me")
      .then(async (currentUser) => {
        setUser(currentUser);
        setTeams(await api<Team[]>("/api/v1/teams"));
      })
      .catch((reason: Error) => { if (!reason.message.startsWith("Request failed (404)")) setError(reason.message); })
      .finally(() => setLoading(false));
  }, []);

  async function createTeam(event: React.FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setError("");
    try {
      const team = await api<Team>("/api/v1/teams", { method: "POST", body: JSON.stringify({ name: teamName.trim() }) });
      setTeams((current) => [...current, team]);
      setTeamName("");
    } catch (reason) { setError((reason as Error).message); }
  }

  async function showProjects(team: Team) {
    setError("");
    try {
      setActiveTeam(team);
      setProjects(await api<Project[]>(`/api/v1/teams/${team.id}/projects`));
    }
    catch (reason) { setError((reason as Error).message); }
  }

  async function acceptInvitation(event: React.FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setError("");
    try {
      const team = await api<Team>("/api/v1/team-invitations/accept", {
        method: "POST",
        body: JSON.stringify({ token: invitationToken.trim() }),
      });
      setTeams((current) => current.some((item) => item.id === team.id) ? current : [...current, team]);
      setInvitationToken("");
    } catch (reason) { setError((reason as Error).message); }
  }

  async function createInvitation(team: Team) {
    setError("");
    setNewInvitation("");
    try {
      const invitation = await api<{ token: string }>(`/api/v1/teams/${team.id}/invitations`, { method: "POST" });
      setNewInvitation(invitation.token);
    } catch (reason) { setError((reason as Error).message); }
  }

  return <main className="workspace">
    <header><a className="brand" href="/">AgentBoard</a><span>Shared work, one place</span></header>
    <section className="hero">
      <p className="eyebrow">TEAM WORKSPACE</p>
      <h1>Keep the whole team in sync.</h1>
      <p>Bring project discussion, task ownership, and agent updates into a shared workspace.</p>
    </section>
    {loading ? <p className="status">Checking your session…</p> : user ? <section className="panel">
      <div className="welcome"><div><p className="eyebrow">SIGNED IN</p><h2>Welcome, {user.displayName}</h2><p>{user.email}</p></div></div>
      {error && <p className="error" role="alert">{error}</p>}
      <h3>Your teams</h3>
      {teams.length ? <ul>{teams.map((team) => <li key={team.id}><button className="team" onClick={() => showProjects(team)}>{team.name}<span>{team.role} →</span></button></li>)}</ul> : <p className="muted">You have not joined a team yet.</p>}
      <form onSubmit={createTeam}><label htmlFor="team-name">Create a team</label><div className="form-row"><input id="team-name" value={teamName} onChange={(event) => setTeamName(event.target.value)} required maxLength={100} placeholder="Team name"/><button disabled={!teamName.trim()}>Create team</button></div></form>
      <form onSubmit={acceptInvitation}><label htmlFor="invite-token">Join a team with an invitation</label><div className="form-row"><input id="invite-token" value={invitationToken} onChange={(event) => setInvitationToken(event.target.value)} required minLength={32} maxLength={128} placeholder="Paste invitation token"/><button disabled={invitationToken.trim().length < 32}>Join team</button></div></form>
      {activeTeam && <><h3>{activeTeam.name} projects</h3>{projects.length > 0 ? <ul>{projects.map((project) => <li key={project.id}><strong>{project.name}</strong><DiscussionPanel projectId={project.id}/><ActivityFeed projectId={project.id}/><BridgeSetupPanel projectId={project.id}/></li>)}</ul> : <p className="muted">No projects are linked to this team yet.</p>}<GitHubLinkPanel team={activeTeam} projectIds={projects.map((project) => project.id)} onLinked={() => showProjects(activeTeam)}/><button onClick={() => createInvitation(activeTeam)}>Create team invitation</button>{newInvitation && <p className="invite-token"><strong>Copy this one-use token and share it with your teammate:</strong><br/><code>{newInvitation}</code></p>}</>}
    </section> : <section className="signin"><h2>Start with your team</h2><p>Sign in to open your workspace or create a team.</p>{error && !error.includes("401") && <p className="error" role="alert">{error}</p>}<a className="button" href={`${apiBase}/api/v1/auth/login`}>Sign in</a></section>}
    <footer>AgentBoard · A shared workspace for people and their coding agents</footer>
  </main>;
}
