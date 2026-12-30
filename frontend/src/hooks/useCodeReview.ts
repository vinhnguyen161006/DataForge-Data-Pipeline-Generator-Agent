import { useCallback, useEffect, useState } from "react";
import { getCode, getEvidence } from "../api/client";
import type { CodeView, Evidence } from "../api/types";

export interface CodeReviewState {
  review: { code: CodeView; evidence: Evidence } | null;
  error: unknown;
  retry: () => void;
}

export function useCodeReview(projectId: string, runId: string): CodeReviewState {
  const [review, setReview] = useState<CodeReviewState["review"]>(null);
  const [error, setError] = useState<unknown>(null);

  const load = useCallback(() => {
    setError(null);
    Promise.all([getCode(projectId, runId), getEvidence(projectId, runId)]).then(
      ([code, evidence]) => setReview({ code, evidence }),
      setError,
    );
  }, [projectId, runId]);

  useEffect(load, [load]);

  return { review, error, retry: load };
}
