import { useEffect, useState } from "react";
import { getApprovalHistory } from "../api/client";
import type { ApprovalHistory } from "../api/types";

interface ApprovalHistoryState {
  history: ApprovalHistory[];
  error: unknown;
}

const EMPTY: ApprovalHistoryState = { history: [], error: null };

export function useApprovalHistory(
  projectId: string,
  runId: string,
  gate: ApprovalHistory["gate"],
): ApprovalHistoryState {
  const [state, setState] = useState(EMPTY);
  useEffect(() => {
    let active = true;
    getApprovalHistory(projectId).then(
      (all) =>
        active &&
        setState({
          history: all
            .filter((entry) => entry.run_id === runId && entry.gate === gate)
            .sort((a, b) => b.created_at.localeCompare(a.created_at)),
          error: null,
        }),
      (error: unknown) => active && setState({ history: [], error }),
    );
    return () => {
      active = false;
    };
  }, [projectId, runId, gate]);
  return state;
}
