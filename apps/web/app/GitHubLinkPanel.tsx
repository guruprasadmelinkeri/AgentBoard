"use client";

import { useEffect, useState } from "react";

type Team = { id: string; name: string; role: "owner" | "admin" | "member" };
type GitHubRepository = { id: number; fullName: string; defaultBranch: string };
type LinkedRepository = GitHubRepository & {
  projectId: string;
  status: "connected" | "access_revoked" | "unavailable";
};

const apiBase = process.env.NEXT_PUBLIC_API_BASE_URL ?? "http://localhost:8000";

async function api<T>(path: string, init?: RequestInit): Promise<T> {
  const response = await fetch(`${apiBase}${path}`, {
    ...init,
    credentials: "include",
    headers: { "Content-Type": "application/json", ...init?.headers },
  });
  if (!response.ok) {
    if (response.status === 404) {
      throw new Error("GitHub access is missing or has been revoked. Connect the GitHub App again.");
    }
    throw new Error(response.status === 403 ? "You do not have permission to manage this team’s GitHub link." : `GitHub request failed (${response.status}).`);
  }
  return response.json() as Promise<T>;
}

export function GitHubLinkPanel({
  team,
  projectIds,
  onLinked,
}: {
  team: Team;
  projectIds: string[];
  onLinked: () => Promise<void>;
}) {
  const [repositories, setRepositories] = useState<GitHubRepository[]>([]);
  const [linked, setLinked] = useState<LinkedRepository | null>(null);
  const [projectLinks, setProjectLinks] = useState<LinkedRepository[]>([]);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState("");
  const canManage = team.role === "owner" || team.role === "admin";

  async function loadRepositories() {
    setLoading(true);
    setError("");
    try {
      setRepositories(await api<GitHubRepository[]>(`/api/v1/teams/${team.id}/github/repositories`));
    } catch (reason) {
      setRepositories([]);
      setError((reason as Error).message);
    } finally {
      setLoading(false);
    }
  }

  const projectKey = projectIds.join(",");
  useEffect(() => {
    void loadRepositories();
    const ids = projectKey ? projectKey.split(",") : [];
    void Promise.allSettled(ids.map((id) => api<LinkedRepository>(`/api/v1/projects/${id}/repository`)))
      .then((results) => setProjectLinks(results.flatMap((result) => result.status === "fulfilled" ? [result.value] : [])));
  }, [team.id, projectKey]);

  async function linkRepository(repositoryId: number) {
    setError("");
    try {
      const result = await api<LinkedRepository>(
        `/api/v1/teams/${team.id}/github/repositories/${repositoryId}/link`,
        { method: "POST" },
      );
      setLinked(result);
      await onLinked();
    } catch (reason) {
      setError((reason as Error).message);
    }
  }

  function connectGitHub() {
    window.location.assign(`${apiBase}/api/v1/teams/${team.id}/github/install`);
  }

  return <section className="github-panel" aria-labelledby="github-heading">
    <h3 id="github-heading">GitHub repository</h3>
    <p className="muted">Connect the team’s GitHub App installation and choose an existing repository to create a project.</p>
    {error && <p className="error" role="alert">{error}</p>}
    {linked && <p className={linked.status === "connected" ? "connected" : "error"} role="status">
      {linked.status === "connected" ? `Connected: ${linked.fullName}` : `Access status: ${linked.status}. Reconnect GitHub to restore access.`}
    </p>}
    {projectLinks.filter((item) => item.status !== "connected").map((item) => <p className="error" role="alert" key={item.projectId}>
      {item.fullName} access is {item.status}. Ask a team admin to reconnect or restore repository access.
    </p>)}
    {canManage && <button onClick={connectGitHub}>Connect or update GitHub App</button>}
    <button className="secondary-button" onClick={() => void loadRepositories()} disabled={loading}>
      {loading ? "Loading repositories…" : "Refresh available repositories"}
    </button>
    {repositories.length > 0 && <ul className="repository-list">{repositories.map((repository) => <li key={repository.id}>
      <span>{repository.fullName}<small>Default branch: {repository.defaultBranch}</small></span>
      {canManage && <button onClick={() => void linkRepository(repository.id)}>Link repository</button>}
    </li>)}</ul>}
    {!loading && !error && repositories.length === 0 && <p className="muted">No repositories are available. Install the AgentBoard GitHub App for this team, then refresh.</p>}
  </section>;
}
