import { useState } from "react";
import { removeMember } from "../../api/client";
import { getAccountEmail } from "../../api/session";
import type { Member } from "../../api/types";
import { useMembers } from "../../hooks/useMembers";
import { AddMemberForm } from "./AddMemberForm";
import { LoadError } from "./LoadError";

function MemberRow({
  member,
  isYou,
  onRemove,
}: {
  member: Member;
  isYou: boolean;
  onRemove: (() => Promise<void>) | null;
}) {
  const [confirming, setConfirming] = useState(false);
  const [removing, setRemoving] = useState(false);

  const remove = async () => {
    setRemoving(true);
    await onRemove?.();
    setRemoving(false);
    setConfirming(false);
  };

  return (
    <tr>
      <td>
        <span className="ws-strong">{member.email}</span>
        {isYou && <span className="ws-muted"> (you)</span>}
      </td>
      <td className="pj-capitalize">{member.roles.join(" + ")}</td>
      <td className="ws-cta">
        {onRemove && !confirming && (
          <button
            type="button"
            className="ws-link pj-quiet"
            aria-label={`Remove ${member.email}`}
            onClick={() => setConfirming(true)}
          >
            Remove
          </button>
        )}
        {onRemove && confirming && (
          <span className="pj-confirm">
            <span className="ws-muted">Remove from this project?</span>
            <button
              type="button"
              className="ws-link pj-danger"
              disabled={removing}
              onClick={remove}
            >
              {removing ? "Removing..." : "Remove"}
            </button>
            <button
              type="button"
              className="ws-link"
              disabled={removing}
              onClick={() => setConfirming(false)}
            >
              Keep
            </button>
          </span>
        )}
      </td>
    </tr>
  );
}

export function TeamSection({ projectId, canManage }: { projectId: string; canManage: boolean }) {
  const { members, error, reload } = useMembers(projectId);
  const [removeError, setRemoveError] = useState<unknown>(null);
  const you = getAccountEmail()?.trim().toLowerCase();

  const remove = async (member: Member) => {
    setRemoveError(null);
    try {
      await removeMember(projectId, member.user_id);
      reload();
    } catch (caught) {
      setRemoveError(caught);
    }
  };

  return (
    <>
      <div>
        <h2 className="ws-h2">Members</h2>
        {error !== null && <LoadError error={error} onRetry={reload} />}
        {removeError !== null && <LoadError error={removeError} />}
        {members && (
          <div className="ws-table-wrap">
            <table className="ws-table">
              <thead>
                <tr>
                  <th scope="col">Account</th>
                  <th scope="col">Role</th>
                  <th scope="col">
                    <span className="visually-hidden">Actions</span>
                  </th>
                </tr>
              </thead>
              <tbody>
                {members.map((member) => (
                  <MemberRow
                    key={member.user_id}
                    member={member}
                    isYou={member.email === you}
                    onRemove={canManage && member.email !== you ? () => remove(member) : null}
                  />
                ))}
              </tbody>
            </table>
          </div>
        )}
      </div>
      {canManage && <AddMemberForm projectId={projectId} onAdded={reload} />}
    </>
  );
}
