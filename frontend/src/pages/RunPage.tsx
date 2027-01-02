import "../upload.css";
import "../run.css";
import { useEffect, useState } from "react";
import { retryDashboard, retryPublish } from "../api/client";
import type { Run } from "../api/types";
import { BuildLog } from "../components/run/BuildLog";
import { ClarificationPanel } from "../components/run/ClarificationPanel";
import { Published, RetryButton } from "../components/run/Published";
import { WorkflowSteps } from "../components/run/WorkflowSteps";
import { LoadError } from "../components/workspace/LoadError";
import { useProject } from "../hooks/useProjects";
import { useRunBuilds } from "../hooks/useRunBuilds";
import { useRunPolling } from "../hooks/useRunPolling";
import { recordRunStatus } from "../progress";
import { navigate } from "../router";
import { CodeGatePage } from "./CodeGatePage";
import { DesignGatePage } from "./DesignGatePage";

const SHORT_ID_LENGTH = 8;

const WORKING: Record<string, { title: string; text: string }> = {
  profile: {
    title: "Data profiling",
    text: "Statistics are computed in DuckDB inside the sandbox. The Modeler receives these statistics and sampled values, not the full dataset.",
  },
  modeler: {
    title: "Drafting the data model",
    text: "The Modeler is reading the profile and your request. It proposes a design, or asks when the data cannot settle a question.",
  },
  clarify: {
    title: "Sending your answers",
    text: "Your answers are on their way back to the Modeler.",
  },
  design_gate: {
    title: "Recording your decision",
    text: "The decision is being bound to this exact design version.",
  },
  codegen: {
    title: "Writing the dbt models",
    text: "Codegen is writing the silver and mart models for the approved design. The guard checks every file before it reaches the sandbox.",
  },
  execute: {
    title: "Building in the sandbox",
    text: "dbt compiles, runs and tests this code version on DuckDB in the isolated worker. A failing build goes back to Codegen within the repair budget.",
  },
  optimize: {
    title: "Looking for faster queries",
    text: "The Optimizer proposes rewrites for the slowest models. It only proposes; measurements decide.",
  },
  benchmark: {
    title: "Measuring the rewrites",
    text: "Each rewrite runs several times in the sandbox and its rows are compared with the original. Only a proven rewrite is kept.",
  },
  code_gate: {
    title: "Recording the review",
    text: "The decision is being bound to the exact version that was tested.",
  },
  publish: {
    title: "Publishing to the warehouse",
    text: "The marts load into a staging schema, are reconciled with the build, then replace the previous version in one step.",
  },
  dashboard: {
    title: "Building the dashboard",
    text: "Metabase cards are created or updated and every card query is checked before the link appears.",
  },
};

const FALLBACK = {
  title: "Working",
  text: "The pipeline is running. This page refreshes on its own.",
};

function Working({ step }: { step: string | null }) {
  const copy = WORKING[step ?? ""] ?? FALLBACK;
  return (
    <section className="ws-page rn-page">
      <div>
        <h1 className="ws-h1">{copy.title}</h1>
        <p className="ws-lede">{copy.text}</p>
      </div>
      <div className="rn-working" role="status">
        <span className="rn-pulse" aria-hidden="true" />
        In progress &middot; this page updates automatically
      </div>
    </section>
  );
}

const RETRIES: Record<
  string,
  { lede: string; label: string; send: (projectId: string, runId: string) => Promise<Run> }
> = {
  publish: {
    lede: "Publishing failed. The dashboard still serves the previously published version, if there is one.",
    label: "Retry publishing",
    send: retryPublish,
  },
  dashboard: {
    lede: "The data was published, but the dashboard could not be finished. Retrying does not load the data again.",
    label: "Retry dashboard",
    send: retryDashboard,
  },
};

function Failed({
  projectId,
  run,
  canRetry,
  onRunChange,
}: {
  projectId: string;
  run: Run;
  canRetry: boolean;
  onRunChange: (run: Run) => void;
}) {
  const retry = RETRIES[run.current_step ?? ""];
  return (
    <section className="ws-page rn-page">
      <div>
        <h1 className="ws-h1">The run stopped</h1>
        <p className="ws-lede">
          {retry?.lede ?? "Nothing was published. The error below was recorded with the run."}
        </p>
      </div>
      <pre className="rn-error">{run.error ?? "No error message was recorded."}</pre>
      <div className="rn-actions">
        {retry && canRetry && (
          <RetryButton
            label={retry.label}
            retry={() => retry.send(projectId, run.id)}
            onRunChange={onRunChange}
          />
        )}
        <button
          type="button"
          className="lp-button small"
          onClick={() => navigate({ name: "upload", projectId })}
        >
          Start a new run
        </button>
      </div>
    </section>
  );
}

function RunBody({
  projectId,
  run,
  canDecide,
  canReview,
  onRunChange,
  onStale,
}: {
  projectId: string;
  run: Run;
  canDecide: boolean;
  canReview: boolean;
  onRunChange: (run: Run) => void;
  onStale: () => void;
}) {
  const pending = run.pending;
  if (run.status === "failed") {
    return (
      <Failed projectId={projectId} run={run} canRetry={canDecide} onRunChange={onRunChange} />
    );
  }
  if (
    run.status === "waiting_clarification" &&
    pending?.kind === "clarification" &&
    run.interrupt_id
  ) {
    return (
      <ClarificationPanel
        key={run.interrupt_id}
        projectId={projectId}
        runId={run.id}
        interruptId={run.interrupt_id}
        questions={pending.questions}
        canAnswer={canDecide}
        onAnswered={onRunChange}
        onStale={onStale}
      />
    );
  }
  if (
    run.status === "waiting_design_approval" &&
    pending?.kind === "design_gate" &&
    run.interrupt_id
  ) {
    return (
      <DesignGatePage
        key={run.interrupt_id}
        projectId={projectId}
        runId={run.id}
        interruptId={run.interrupt_id}
        pending={pending}
        canDecide={canDecide}
        onDecided={onRunChange}
        onStale={onStale}
      />
    );
  }
  if (run.status === "running" || run.status === "waiting_job") {
    return <Working step={run.current_step} />;
  }
  if (run.status === "waiting_code_approval") {
    return (
      <CodeGatePage
        key={run.interrupt_id}
        projectId={projectId}
        runId={run.id}
        canDecide={canReview}
        canEdit={canDecide}
        onDecided={onRunChange}
        onStale={onStale}
      />
    );
  }
  if (run.status === "published") {
    return (
      <Published
        projectId={projectId}
        runId={run.id}
        canRetry={canDecide}
        onRunChange={onRunChange}
      />
    );
  }
  return <Working step={null} />;
}

export function RunPage({ projectId, runId }: { projectId: string; runId: string }) {
  const { run, error, setRun, refresh } = useRunPolling(projectId, runId);
  const project = useProject(projectId);
  const canDecide = project?.roles.includes("engineer") ?? false;
  const canReview = project?.roles.includes("reviewer") ?? false;
  const [stale, setStale] = useState(false);
  const status = run?.status;
  const updatedAt = run?.updated_at;
  const builds = useRunBuilds(projectId, runId, updatedAt);

  useEffect(() => {
    if (status && updatedAt) {
      recordRunStatus(projectId, runId, status, updatedAt);
    }
  }, [projectId, runId, status, updatedAt]);

  const onStale = () => {
    setStale(true);
    refresh();
  };
  const onRunChange = (next: Run) => {
    setStale(false);
    setRun(next);
  };

  return (
    <div className="rn">
      <div className="ws-crumb rn-crumb">
        {project?.name ?? "Project"} / Run{" "}
        <span className="lp-mono">{runId.slice(0, SHORT_ID_LENGTH)}</span>
      </div>
      {error !== null && <LoadError error={error} onRetry={refresh} />}
      {stale && (
        <div role="alert" className="ws-banner notice">
          The run changed while you were working, so your decision was not recorded. Check the
          current version below and decide again.
        </div>
      )}
      {run && <WorkflowSteps run={run} />}
      {run ? (
        <RunBody
          projectId={projectId}
          run={run}
          canDecide={canDecide}
          canReview={canReview}
          onRunChange={onRunChange}
          onStale={onStale}
        />
      ) : (
        error === null && <p className="ws-muted">Loading the run...</p>
      )}
      {builds.error !== null && <LoadError error={builds.error} onRetry={builds.refresh} />}
      {builds.attempts.length > 0 && <BuildLog attempts={builds.attempts} />}
    </div>
  );
}
