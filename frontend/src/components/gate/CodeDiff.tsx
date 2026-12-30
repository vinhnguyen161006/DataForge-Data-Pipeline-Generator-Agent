import "monaco-editor/features/register.all.js";
import "monaco-editor/languages/definitions/python/register.js";
import "monaco-editor/languages/definitions/sql/register.js";
import "monaco-editor/languages/definitions/yaml/register.js";
import * as monaco from "monaco-editor/editor/editor.api.js";
import EditorWorker from "monaco-editor/editor/editor.worker.js?worker";
import { useEffect, useEffectEvent, useRef } from "react";

const THEME = "dataforge";
const LINE_HEIGHT = 19;
const MIN_HEIGHT = 160;
const MAX_HEIGHT = 560;
const LANGUAGES: Record<string, string> = { sql: "sql", yml: "yaml", yaml: "yaml", py: "python" };

self.MonacoEnvironment = { getWorker: () => new EditorWorker() };

monaco.editor.defineTheme(THEME, {
  base: "vs",
  inherit: true,
  rules: [],
  colors: {
    "editor.background": "#ffffff",
    "editor.foreground": "#111111",
    "editorLineNumber.foreground": "#77716b",
    "editor.selectionBackground": "#fcebd8",
    "diffEditor.insertedTextBackground": "#3f7a5033",
    "diffEditor.insertedLineBackground": "#3f7a5014",
    "diffEditor.removedTextBackground": "#9b4c4033",
    "diffEditor.removedLineBackground": "#9b4c4014",
  },
});

function languageOf(path: string): string {
  return LANGUAGES[path.split(".").pop() ?? ""] ?? "plaintext";
}

function heightFor(...texts: string[]): number {
  const lines = Math.max(...texts.map((text) => text.split("\n").length));
  return Math.min(MAX_HEIGHT, Math.max(MIN_HEIGHT, (lines + 2) * LINE_HEIGHT));
}

export default function CodeDiff({
  path,
  previous,
  content,
  editable,
  onChange,
}: {
  path: string;
  previous: string | null;
  content: string;
  editable: boolean;
  onChange: (content: string) => void;
}) {
  const host = useRef<HTMLDivElement>(null);
  const readContent = useEffectEvent(() => content);
  const report = useEffectEvent(onChange);

  useEffect(() => {
    if (host.current === null) {
      return;
    }
    const options = {
      theme: THEME,
      readOnly: !editable,
      tabFocusMode: !editable,
      automaticLayout: true,
      fontFamily: '"JetBrains Mono", monospace',
      fontSize: 12.5,
      lineHeight: LINE_HEIGHT,
      minimap: { enabled: false },
      scrollBeyondLastLine: false,
      ariaLabel: path,
    };
    const language = languageOf(path);
    const model = monaco.editor.createModel(readContent(), language);
    const change = model.onDidChangeContent(() => report(model.getValue()));
    if (previous === null) {
      const editor = monaco.editor.create(host.current, { ...options, model });
      return () => {
        change.dispose();
        editor.dispose();
        model.dispose();
      };
    }
    const original = monaco.editor.createModel(previous, language);
    const editor = monaco.editor.createDiffEditor(host.current, {
      ...options,
      renderOverviewRuler: false,
      originalAriaLabel: `${path}, previous version`,
      modifiedAriaLabel: `${path}, this version`,
    });
    editor.setModel({ original, modified: model });
    return () => {
      change.dispose();
      editor.setModel(null);
      editor.dispose();
      original.dispose();
      model.dispose();
    };
  }, [path, previous, editable]);

  return (
    <div ref={host} className="cg-editor" style={{ height: heightFor(content, previous ?? "") }} />
  );
}
