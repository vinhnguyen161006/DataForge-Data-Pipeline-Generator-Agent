import { useState } from "react";
import { retryDashboard } from "../../api/client";
import type { Run } from "../../api/types";
import { useCodeReview } from "../../hooks/useCodeReview";
import { navigate } from "../../router";
import { LoadError } from "../workspace/LoadError";

export function RetryButton({
  label,
  retry,
  onRunChange,
}: {
  label: string;
  retry: () => Promise<Run>;
  onRunChange: (run: Run) => void;
}) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<unknown>(null);
  const run = async () => {
    setBusy(true);
    setError(null);
    try {
      onRunChange(await retry());
    } catch (caught) {
      setError(caught);
    }
    setBusy(false);
  };
  return (
    <>
      <button type="button" className="ws-button-outline" disabled={busy} onClick={run}>
        {busy ? "Starting..." : label}
      </button>
      {error !== null && <LoadError error={error} />}
    </>
  );
}

export function DashboardAction({
  projectId,
  runId,
  url,
  canRetry,
  onRunChange,
}: {
  projectId: string;
  runId: string;
  url: string | null;
  canRetry: boolean;
  onRunChange: (run: Run) => void;
}) {
  return (
    <div className="rn-actions">
      {url && (
        <a className="lp-button small cg-button-link" href={url} target="_blank" rel="noreferrer">
          Open dashboard
        </a>
      )}
      {canRetry && (
        <RetryButton
          label="Rebuild dashboard"
          retry={() => retryDashboard(projectId, runId)}
          onRunChange={onRunChange}
        />
      )}
    </div>
  );
}

export function Published({
  projectId,
  runId,
  canRetry,
  onRunChange,
}: {
  projectId: string;
  runId: string;
  canRetry: boolean;
  onRunChange: (run: Run) => void;
}) {
  const { review, error, retry } = useCodeReview(projectId, runId);
  return (
    <section className="ws-page rn-page">
      <div>
        <h1 className="ws-h1">Published</h1>
        <p className="ws-lede">
          {review ? `Version v${review.evidence.version}` : "The approved version"} is live in the
          warehouse. New batches marked ready are picked up by the scheduled pipeline.
        </p>
      </div>
      {error !== null && <LoadError error={error} onRetry={retry} />}
      {review && (
        <DashboardAction
          projectId={projectId}
          runId={runId}
          url={review.evidence.dashboard_url}
          canRetry={canRetry}
          onRunChange={onRunChange}
        />
      )}
      <div className="rn-actions">
        <button
          type="button"
          className="ws-link"
          onClick={() => navigate({ name: "export", projectId, runId })}
        >
          Export or edit the code
        </button>
      </div>
    </section>
  );
}
