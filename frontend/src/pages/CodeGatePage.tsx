import { useState } from "react";
import { decideCode, isConflict } from "../api/client";
import type { CodeDecision, CodeOrigin, CodeView, Evidence, Run } from "../api/types";
import { CodeFiles } from "../components/gate/CodeFiles";
import { EvidencePanel } from "../components/gate/EvidencePanel";
import { CODE_REVIEW, ReviewCard } from "../components/gate/ReviewCard";
import { LoadError } from "../components/workspace/LoadError";
import { useApprovalHistory } from "../hooks/useApprovalHistory";
import { useCodeEdits } from "../hooks/useCodeEdits";
import { useCodeReview } from "../hooks/useCodeReview";
import { clearWork } from "../progress";

const SHORT_FINGERPRINT = 12;

const ORIGIN: Record<CodeOrigin, string> = {
  codegen: "written by Codegen",
  optimizer: "with the rewrites the Optimizer proved",
  user_edit: "edited by an Engineer",
};

interface GateProps {
  projectId: string;
  runId: string;
  canDecide: boolean;
  canEdit: boolean;
  onDecided: (run: Run) => void;
  onStale: () => void;
}

function CodeReview({
  code,
  evidence,
  projectId,
  runId,
  canDecide,
  canEdit,
  onDecided,
  onStale,
}: GateProps & { code: CodeView; evidence: Evidence }) {
  const { history, error: historyError } = useApprovalHistory(projectId, runId, "code");
  const work = useCodeEdits(projectId, runId, code, onDecided, onStale);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<unknown>(null);
  const workScope = `return:${code.code_version_id}`;
  const outdated = history.some(
    (entry) => entry.decision === "approved" && entry.fingerprint !== evidence.fingerprint,
  );

  const decide = async (body: Omit<CodeDecision, "fingerprint">) => {
    setBusy(true);
    setError(null);
    try {
      const next = await decideCode(projectId, runId, {
        ...body,
        fingerprint: evidence.fingerprint,
      });
      clearWork(runId, workScope);
      onDecided(next);
    } catch (caught) {
      setBusy(false);
      if (isConflict(caught)) {
        onStale();
        return;
      }
      setError(caught);
    }
  };

  const blockReason = !evidence.passed
    ? "This version failed its build or tests, so it cannot be approved. Edit the code or return it to Codegen."
    : work.count > 0
      ? "Save or discard your edits first. Approval covers only the version that was tested."
      : null;

  return (
    <section className="ws-page rn-page">
      <div>
        <h1 className="ws-h1">Code and evidence</h1>
        <p className="ws-lede">
          Version <span className="lp-mono gt-ink">v{evidence.version}</span>,{" "}
          {ORIGIN[evidence.origin]}. Approval binds to fingerprint{" "}
          <span className="lp-mono gt-ink" title={evidence.fingerprint}>
            {evidence.fingerprint.slice(0, SHORT_FINGERPRINT)}
          </span>
          : this design, code, tests, batch, build and report.
        </p>
      </div>

      {outdated && (
        <div role="status" className="ws-banner notice">
          An earlier version of this run was approved. That approval does not cover v
          {evidence.version}: the code changed, was built and tested again, and needs its own
          approval.
        </div>
      )}

      <div role="status" className="ws-banner notice gt-gate-banner">
        <strong>Approval Gate 2</strong>
        <span>Nothing is published until a Reviewer approves this version.</span>
      </div>

      {historyError !== null && <LoadError error={historyError} />}

      <div className="cg-review">
        <ReviewCard
          copy={CODE_REVIEW}
          history={history}
          runId={runId}
          workScope={workScope}
          version={evidence.version}
          canDecide={canDecide}
          editing={false}
          blockReason={blockReason}
          busy={busy || work.busy}
          error={error}
          actions={{
            approve: () => decide({ decision: "approve" }),
            sendBack: (comment) => decide({ decision: "return", comment }),
          }}
        />
      </div>

      <CodeFiles code={code} work={work} canEdit={canEdit} />
      <EvidencePanel evidence={evidence} />
    </section>
  );
}

export function CodeGatePage(props: GateProps) {
  const { review, error, retry } = useCodeReview(props.projectId, props.runId);
  if (error !== null) {
    return <LoadError error={error} onRetry={retry} />;
  }
  if (review === null) {
    return <p className="ws-muted">Loading the code and its evidence...</p>;
  }
  return <CodeReview {...props} code={review.code} evidence={review.evidence} />;
}
