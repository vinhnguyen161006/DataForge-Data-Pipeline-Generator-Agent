import { type SubmitEvent, useState } from "react";
import { ApiError, addMember } from "../../api/client";
import type { MemberAdd, ProjectRole } from "../../api/types";
import { LoadError } from "./LoadError";

const HTTP_NOT_FOUND = 404;

const ROLE_HELP: Record<ProjectRole, string> = {
  engineer: "Engineer: uploads data, approves the design at Gate 1 and edits the code.",
  reviewer: "Reviewer: approves or returns the code at Gate 2.",
};

function memberError(caught: unknown): unknown {
  return caught instanceof ApiError && caught.status === HTTP_NOT_FOUND
    ? new Error("No account uses this email. Ask your administrator to create it first.")
    : caught;
}

export function AddMemberForm({ projectId, onAdded }: { projectId: string; onAdded: () => void }) {
  const [email, setEmail] = useState("");
  const [role, setRole] = useState<ProjectRole>("reviewer");
  const [added, setAdded] = useState<MemberAdd | null>(null);
  const [error, setError] = useState<unknown>(null);
  const [submitting, setSubmitting] = useState(false);

  const onSubmit = async (event: SubmitEvent<HTMLFormElement>) => {
    event.preventDefault();
    const member = { email: email.trim(), role };
    setSubmitting(true);
    setError(null);
    setAdded(null);
    try {
      await addMember(projectId, member);
      setAdded(member);
      onAdded();
    } catch (caught) {
      setError(memberError(caught));
    } finally {
      setSubmitting(false);
    }
  };

  return (
    <form
      className="ws-panel ws-form"
      aria-labelledby="add-member-title"
      aria-busy={submitting}
      onSubmit={onSubmit}
    >
      <h2 id="add-member-title" className="ws-h2">
        Add a team member
      </h2>
      {error !== null && <LoadError error={error} />}
      <div className="ws-form-grid">
        <label className="ws-field">
          <span>Account email</span>
          <input
            className="ws-input"
            type="email"
            required
            value={email}
            disabled={submitting}
            placeholder="name@company.com"
            onChange={(event) => setEmail(event.target.value)}
          />
        </label>
        <label className="ws-field">
          <span>Role</span>
          <select
            className="ws-input"
            value={role}
            disabled={submitting}
            onChange={(event) => setRole(event.target.value as ProjectRole)}
          >
            <option value="reviewer">Reviewer</option>
            <option value="engineer">Engineer</option>
          </select>
        </label>
      </div>
      <p className="ws-help">{ROLE_HELP[role]} One person cannot hold both roles.</p>
      <div className="ws-actions">
        <button type="submit" className="lp-button small" disabled={submitting}>
          {submitting ? "Adding..." : "Add member"}
        </button>
      </div>
      {added && (
        <p role="status" className="ws-help">
          {added.email} was added as {added.role}.
        </p>
      )}
    </form>
  );
}
