import { useState } from "react";
import { ApiError, editCode } from "../api/client";
import type { CodeView, Run } from "../api/types";
import { useRunWork } from "./useRunWork";

type Edits = Record<string, string>;

const HTTP_CONFLICT = 409;

export interface CodeEdits {
  edits: Edits;
  count: number;
  revision: number;
  restoredAt: string | null;
  busy: boolean;
  error: unknown;
  change: (path: string, content: string) => void;
  discard: () => void;
  save: () => Promise<void>;
}

function isEdits(value: unknown): value is Edits {
  return (
    typeof value === "object" &&
    value !== null &&
    Object.values(value).every((content) => typeof content === "string")
  );
}

function noEdits(value: Edits): boolean {
  return Object.keys(value).length === 0;
}

export function useCodeEdits(
  projectId: string,
  runId: string,
  code: CodeView,
  onSaved: (run: Run) => void,
  onStale: () => void,
): CodeEdits {
  const work = useRunWork<Edits>(
    runId,
    `code:${code.code_version_id}`,
    () => ({}),
    isEdits,
    noEdits,
  );
  const [revision, setRevision] = useState(0);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<unknown>(null);

  const change = (path: string, content: string) => {
    const saved = code.files.find((file) => file.path === path)?.content;
    work.setValue(({ [path]: _previous, ...others }) =>
      content === saved ? others : { ...others, [path]: content },
    );
  };

  const discard = () => {
    work.setValue({});
    setError(null);
    setRevision((current) => current + 1);
  };

  const save = async () => {
    setBusy(true);
    setError(null);
    try {
      const next = await editCode(
        projectId,
        runId,
        Object.entries(work.value).map(([path, content]) => ({ path, content })),
      );
      work.clear();
      onSaved(next);
    } catch (caught) {
      setBusy(false);
      if (caught instanceof ApiError && caught.status === HTTP_CONFLICT) {
        onStale();
        return;
      }
      setError(caught);
    }
  };

  return {
    edits: work.value,
    count: Object.keys(work.value).length,
    revision,
    restoredAt: work.restoredAt,
    busy,
    error,
    change,
    discard,
    save,
  };
}
