import { lazy, Suspense, useState } from "react";
import type { CodeFile, CodeView } from "../../api/types";
import type { CodeEdits } from "../../hooks/useCodeEdits";
import { formatSavedAt } from "../../hooks/useRunWork";
import { LoadError } from "../workspace/LoadError";

const CodeDiff = lazy(() => import("./CodeDiff"));

const COPIED_MS = 2000;

type FileState = "edited" | "new" | "removed" | "changed" | "unchanged";

function stateOf(file: CodeFile, code: CodeView, edits: Record<string, string>): FileState {
  if (file.path in edits) {
    return "edited";
  }
  if (file.content === null) {
    return "removed";
  }
  if (code.previous_version === null || file.content === file.previous) {
    return "unchanged";
  }
  return file.previous === null ? "new" : "changed";
}

function firstFile(code: CodeView): CodeFile | undefined {
  const changed = code.files.filter((file) => stateOf(file, code, {}) !== "unchanged");
  return (
    changed.find((file) => file.editable) ??
    changed[0] ??
    code.files.find((file) => file.editable) ??
    code.files[0]
  );
}

function CopyButton({ text }: { text: string }) {
  const [state, setState] = useState<"idle" | "copied" | "failed">("idle");
  const copy = async () => {
    try {
      await navigator.clipboard.writeText(text);
      setState("copied");
    } catch {
      setState("failed");
    }
    window.setTimeout(() => setState("idle"), COPIED_MS);
  };
  const label = { idle: "Copy file", copied: "Copied", failed: "Copy was blocked" }[state];
  return (
    <button type="button" className="ws-link" aria-live="polite" onClick={copy}>
      {label}
    </button>
  );
}

function EditBar({ work }: { work: CodeEdits }) {
  return (
    <div className="cg-edit-bar">
      <span className="cg-edit-text">
        {work.count} edited file{work.count === 1 ? "" : "s"}
        {work.restoredAt && `, restored from ${formatSavedAt(work.restoredAt)}`}. Saving creates a
        new version that is built, tested and reviewed again.
      </span>
      <div className="gt-review-actions">
        <button type="button" className="lp-button small" disabled={work.busy} onClick={work.save}>
          {work.busy ? "Saving..." : "Save as new version"}
        </button>
        <button type="button" className="ws-link" disabled={work.busy} onClick={work.discard}>
          Discard edits
        </button>
      </div>
      {work.error !== null && <LoadError error={work.error} />}
    </div>
  );
}

export function CodeFiles({
  code,
  work,
  canEdit,
}: {
  code: CodeView;
  work: CodeEdits;
  canEdit: boolean;
}) {
  const compared = code.previous_version !== null;
  const [selected, setSelected] = useState(() => firstFile(code)?.path);
  const [showAll, setShowAll] = useState(!compared);
  const file = code.files.find((item) => item.path === selected);
  const listed = code.files.filter(
    (item) => showAll || item.path === selected || stateOf(item, code, work.edits) !== "unchanged",
  );
  const editable = canEdit && file?.editable === true && !work.busy;
  const content = file ? (work.edits[file.path] ?? file.content ?? "") : "";

  return (
    <section aria-labelledby="cg-files-title">
      <h2 id="cg-files-title" className="ws-h2">
        {compared
          ? `Files of v${code.version}, compared with v${code.previous_version}`
          : `Files of v${code.version}`}
      </h2>
      <div className="cg-files">
        <div className="cg-list-frame">
          {compared && (
            <label className="cg-toggle">
              <input
                type="checkbox"
                checked={showAll}
                onChange={(event) => setShowAll(event.target.checked)}
              />
              Show unchanged files
            </label>
          )}
          <ul className="cg-list">
            {listed.map((item) => {
              const state = stateOf(item, code, work.edits);
              return (
                <li key={item.path}>
                  <button
                    type="button"
                    className="cg-file"
                    aria-current={item.path === selected ? "true" : undefined}
                    onClick={() => setSelected(item.path)}
                  >
                    <span className="cg-path">{item.path}</span>
                    {state !== "unchanged" && <span className={`cg-mark ${state}`}>{state}</span>}
                  </button>
                </li>
              );
            })}
          </ul>
        </div>
        {file && (
          <div className="cg-view">
            <div className="cg-view-head">
              <span className="lp-mono cg-path">{file.path}</span>
              <span className="gt-faint">
                {file.content === null
                  ? "Removed in this version"
                  : editable
                    ? "Editable"
                    : "Read only"}
              </span>
              <CopyButton text={content} />
            </div>
            <Suspense fallback={<p className="ws-muted">Loading the editor...</p>}>
              <CodeDiff
                key={`${file.path}:${work.revision}`}
                path={file.path}
                previous={compared ? (file.previous ?? "") : null}
                content={content}
                editable={editable}
                onChange={(next) => work.change(file.path, next)}
              />
            </Suspense>
            {work.count > 0 && <EditBar work={work} />}
          </div>
        )}
      </div>
    </section>
  );
}
