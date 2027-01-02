import "../upload.css";
import "../run.css";
import { type FormEvent, type ReactNode, useState } from "react";
import { ApiError, downloadZip, openPullRequest } from "../api/client";
import type { CodeView, Project, Run } from "../api/types";
import { CodeFiles } from "../components/gate/CodeFiles";
import { DashboardAction } from "../components/run/Published";
import { describeError, LoadError } from "../components/workspace/LoadError";
import { shortId } from "../format";
import { useApprovalHistory } from "../hooks/useApprovalHistory";
import { useCodeEdits } from "../hooks/useCodeEdits";
import { useCodeReview } from "../hooks/useCodeReview";
import { useProject } from "../hooks/useProjects";
import { useRunPolling } from "../hooks/useRunPolling";
import { navigate } from "../router";

const DEFAULT_BRANCH = "main";

function exportError(caught: unknown): ReactNode {
  return caught instanceof ApiError ? caught.message : describeError(caught);
}

function saveBlob(blob: Blob, filename: string): void {
  const url = URL.createObjectURL(blob);
  const link = document.createElement("a");
  link.href = url;
  link.download = filename;
  link.click();
  URL.revokeObjectURL(url);
}

function ZipDownload({
  projectId,
  runId,
  name,
}: {
  projectId: string;
  runId: string;
  name: string;
}) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<unknown>(null);
  const download = async () => {
    setBusy(true);
    setError(null);
    try {
      saveBlob(await downloadZip(projectId, runId), `${name}.zip`);
    } catch (caught) {
      setError(caught);
    } finally {
      setBusy(false);
    }
  };
  return (
    <section className="ws-panel ws-form" aria-labelledby="ex-zip-title">
      <h2 id="ex-zip-title" className="ws-h2">
        Download the project
      </h2>
      <p className="ws-help">
        The ZIP holds the dbt project, CSV loader, Postgres and Metabase scripts, a Compose file,
        the Airflow DAG and the verification report. It runs without calling DataForge.
      </p>
      <div className="ws-actions">
        <button type="button" className="lp-button small" disabled={busy} onClick={download}>
          {busy ? "Preparing..." : "Download ZIP"}
        </button>
      </div>
      {error !== null && (
        <div role="alert" className="ws-banner error">
          {exportError(error)}
        </div>
      )}
    </section>
  );
}

function PullRequestForm({ projectId, runId }: { projectId: string; runId: string }) {
  const [owner, setOwner] = useState("");
  const [repo, setRepo] = useState("");
  const [branch, setBranch] = useState(DEFAULT_BRANCH);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<unknown>(null);
  const [url, setUrl] = useState<string | null>(null);

  const submit = async (event: FormEvent) => {
    event.preventDefault();
    setBusy(true);
    setError(null);
    setUrl(null);
    try {
      const target = { owner: owner.trim(), repo: repo.trim(), base_branch: branch.trim() };
      setUrl((await openPullRequest(projectId, runId, target)).url);
    } catch (caught) {
      setError(caught);
    } finally {
      setBusy(false);
    }
  };

  return (
    <form className="ws-panel ws-form" aria-labelledby="ex-pr-title" onSubmit={submit}>
      <h2 id="ex-pr-title" className="ws-h2">
        Open a pull request
      </h2>
      <p className="ws-help">
        Sends the same files as the ZIP to a new branch. DataForge never merges it. Opening it again
        returns the same pull request.
      </p>
      <div className="ws-form-grid">
        <label className="ws-field">
          Repository owner
          <input
            className="ws-input lp-mono"
            required
            value={owner}
            onChange={(event) => setOwner(event.target.value)}
          />
        </label>
        <label className="ws-field">
          Repository name
          <input
            className="ws-input lp-mono"
            required
            value={repo}
            onChange={(event) => setRepo(event.target.value)}
          />
        </label>
        <label className="ws-field">
          Target branch
          <input
            className="ws-input lp-mono"
            required
            value={branch}
            onChange={(event) => setBranch(event.target.value)}
          />
        </label>
      </div>
      <div className="ws-actions">
        <button type="submit" className="ws-button-outline" disabled={busy}>
          {busy ? "Opening..." : "Open pull request"}
        </button>
      </div>
      {url && (
        <p role="status" className="ws-help">
          Pull request ready:{" "}
          <a href={url} target="_blank" rel="noreferrer">
            {url}
          </a>
        </p>
      )}
      {error !== null && (
        <div role="alert" className="ws-banner error">
          {exportError(error)}
        </div>
      )}
    </form>
  );
}

function PublishedFiles({
  projectId,
  runId,
  code,
  canEdit,
  onStale,
}: {
  projectId: string;
  runId: string;
  code: CodeView;
  canEdit: boolean;
  onStale: () => void;
}) {
  const openRun = () => navigate({ name: "run", projectId, runId });
  const work = useCodeEdits(projectId, runId, code, openRun, onStale);
  return <CodeFiles code={code} work={work} canEdit={canEdit} />;
}

function Published({
  project,
  run,
  onRunChange,
  onStale,
}: {
  project: Project;
  run: Run;
  onRunChange: (run: Run) => void;
  onStale: () => void;
}) {
  const { review, error, retry } = useCodeReview(project.id, run.id);
  const canEdit = project.roles.includes("engineer");
  if (error !== null) {
    return <LoadError error={error} onRetry={retry} />;
  }
  if (review === null) {
    return <p className="ws-muted">Loading the approved files...</p>;
  }
  return (
    <>
      <DashboardAction
        projectId={project.id}
        runId={run.id}
        url={review.evidence.dashboard_url}
        canRetry={canEdit}
        onRunChange={onRunChange}
      />
      <PublishedFiles
        projectId={project.id}
        runId={run.id}
        code={review.code}
        canEdit={canEdit}
        onStale={onStale}
      />
    </>
  );
}

function ExportBody({
  project,
  run,
  onRunChange,
  onStale,
}: {
  project: Project;
  run: Run;
  onRunChange: (run: Run) => void;
  onStale: () => void;
}) {
  const { history, error } = useApprovalHistory(project.id, run.id, "code");
  const published = run.status === "published";
  const approved = history.some((entry) => entry.decision === "approved");
  if (!published && error !== null) {
    return <LoadError error={error} />;
  }
  if (!published && !approved) {
    return (
      <p className="ws-muted">
        Nothing to export yet. The files appear here after a Reviewer approves a version at Gate 2.
      </p>
    );
  }
  return (
    <>
      {!published && (
        <div role="status" className="ws-banner notice">
          A newer version is in progress. The ZIP and pull request still hold the last approved one.
        </div>
      )}
      <div className="ex-ways">
        <ZipDownload projectId={project.id} runId={run.id} name={project.slug} />
        {project.roles.includes("engineer") && (
          <PullRequestForm projectId={project.id} runId={run.id} />
        )}
      </div>
      {published && (
        <Published project={project} run={run} onRunChange={onRunChange} onStale={onStale} />
      )}
    </>
  );
}

export function ExportPage({ projectId, runId }: { projectId: string; runId: string }) {
  const project = useProject(projectId);
  const { run, error, setRun, refresh } = useRunPolling(projectId, runId);
  return (
    <section className="ws-page rn-page">
      <div>
        <h1 className="ws-h1">Export</h1>
        <p className="ws-lede">
          Take the approved version of run <span className="lp-mono gt-ink">{shortId(runId)}</span>{" "}
          with you. The ZIP and the pull request hold the same files.
        </p>
      </div>
      {error !== null && <LoadError error={error} onRetry={refresh} />}
      {run && project ? (
        <ExportBody project={project} run={run} onRunChange={setRun} onStale={refresh} />
      ) : (
        error === null && <p className="ws-muted">Loading the run...</p>
      )}
    </section>
  );
}
