import { useEffect, useState } from "react";
import { getApprovalHistory } from "../api/client";
import type { ApprovalHistory } from "../api/types";

export function useApprovalHistory(
  projectId: string,
  runId: string,
  gate: ApprovalHistory["gate"],
): ApprovalHistory[] {
  const [history, setHistory] = useState<ApprovalHistory[]>([]);
  useEffect(() => {
    let active = true;
    getApprovalHistory(projectId).then(
      (all) =>
        active &&
        setHistory(
          all
            .filter((entry) => entry.run_id === runId && entry.gate === gate)
            .sort((a, b) => b.created_at.localeCompare(a.created_at)),
        ),
      () => undefined,
    );
    return () => {
      active = false;
    };
  }, [projectId, runId, gate]);
  return history;
}
