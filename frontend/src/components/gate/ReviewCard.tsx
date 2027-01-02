import { ApiError } from "../../api/client";
import type { ApprovalHistory } from "../../api/types";
import { formatDateTime } from "../../format";
import { useRunWork } from "../../hooks/useRunWork";
import { LoadError } from "../workspace/LoadError";

export interface ReviewCopy {
  title: string;
  question: string;
  placeholder: string;
  sendBack: string;
  denied: string;
}

export const DESIGN_REVIEW: ReviewCopy = {
  title: "Design review",
  question: "What should the Modeler change?",
  placeholder: "Grain should be order line, not order.",
  sendBack: "Send back to the Modeler",
  denied: "Design approval is an Engineer action under this project policy.",
};

export const CODE_REVIEW: ReviewCopy = {
  title: "Code review",
  question: "What should Codegen change?",
  placeholder: "Revenue must exclude cancelled orders.",
  sendBack: "Send back to Codegen",
  denied: "Only a Reviewer of this project can approve or return the code.",
};

interface ReturnDraft {
  returning: boolean;
  comment: string;
}

function isReturnDraft(value: unknown): value is ReturnDraft {
  return (
    typeof value === "object" &&
    value !== null &&
    "returning" in value &&
    typeof value.returning === "boolean" &&
    "comment" in value &&
    typeof value.comment === "string"
  );
}

function noReturn(value: ReturnDraft): boolean {
  return !value.returning && value.comment.trim() === "";
}

export interface ReviewActions {
  approve: () => void;
  startEdit?: () => void;
  cancelEdit?: () => void;
  sendBack: (comment: string) => void;
}

const HTTP_FORBIDDEN = 403;

function decisionError(caught: unknown): unknown {
  return caught instanceof ApiError && caught.status === HTTP_FORBIDDEN
    ? new Error(caught.message)
    : caught;
}

export function ReviewCard({
  copy,
  history,
  runId,
  workScope,
  version,
  canDecide,
  editing,
  blockReason,
  busy,
  error,
  actions,
}: {
  copy: ReviewCopy;
  history: ApprovalHistory[];
  runId: string;
  workScope: string;
  version: number;
  canDecide: boolean;
  editing: boolean;
  blockReason: string | null;
  busy: boolean;
  error: unknown;
  actions: ReviewActions;
}) {
  const work = useRunWork<ReturnDraft>(
    runId,
    workScope,
    () => ({ returning: false, comment: "" }),
    isReturnDraft,
    noReturn,
  );
  const { returning, comment } = work.value;
  const setReturning = (next: boolean) =>
    work.setValue((current) => ({ ...current, returning: next }));
  const setComment = (next: string) => work.setValue((current) => ({ ...current, comment: next }));

  return (
    <div className="gt-review">
      <div className="gt-review-head">
        <span className="gt-review-title">{copy.title}</span>
        <span className="lp-mono gt-faint">
          v{version}
          {editing && " (edited)"}
        </span>
      </div>

      {canDecide && !returning && (
        <div className="gt-review-actions">
          <button
            type="button"
            className="lp-button small"
            disabled={blockReason !== null || busy}
            onClick={actions.approve}
          >
            {busy ? "Saving..." : editing ? `Approve edited v${version}` : `Approve v${version}`}
          </button>
          {editing && actions.cancelEdit && (
            <button
              type="button"
              className="ws-button-outline"
              disabled={busy}
              onClick={actions.cancelEdit}
            >
              Discard edits
            </button>
          )}
          {!editing && actions.startEdit && (
            <button
              type="button"
              className="ws-button-outline"
              disabled={busy}
              onClick={actions.startEdit}
            >
              Edit design
            </button>
          )}
          {!editing && (
            <button
              type="button"
              className="lp-button-peach gt-small"
              disabled={busy}
              onClick={() => setReturning(true)}
            >
              Return for revision
            </button>
          )}
        </div>
      )}

      {canDecide && returning && (
        <div className="gt-return">
          <label htmlFor="return-comment" className="up-label">
            {copy.question} <span className="up-required">*</span>
          </label>
          <textarea
            id="return-comment"
            className="up-textarea"
            rows={3}
            value={comment}
            disabled={busy}
            placeholder={copy.placeholder}
            onChange={(event) => setComment(event.target.value)}
          />
          <div className="gt-review-actions">
            <button
              type="button"
              className="lp-button small"
              disabled={comment.trim().length === 0 || busy}
              onClick={() => actions.sendBack(comment.trim())}
            >
              {busy ? "Sending..." : copy.sendBack}
            </button>
            <button
              type="button"
              className="ws-link"
              disabled={busy}
              onClick={() => setReturning(false)}
            >
              Cancel
            </button>
          </div>
        </div>
      )}

      {canDecide && blockReason && !returning && <p className="gt-hint">{blockReason}</p>}
      {!canDecide && <p className="gt-hint">{copy.denied}</p>}
      {error !== null && <LoadError error={decisionError(error)} />}

      {history.length > 0 && (
        <div className="gt-history">
          {history.map((entry) => (
            <span key={entry.id}>
              {entry.decision === "approved" ? "Approved" : "Returned"} &middot;{" "}
              {formatDateTime(entry.created_at)}
              {entry.review_note && <> &middot; {entry.review_note}</>}
              {entry.comment && <> &mdash; &ldquo;{entry.comment}&rdquo;</>}
            </span>
          ))}
        </div>
      )}
    </div>
  );
}
