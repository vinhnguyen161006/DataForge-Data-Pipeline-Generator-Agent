import type {
  DashboardCard,
  Evidence,
  ExecutionReport,
  Rewrite,
  RewriteDecision,
} from "../../api/types";
import { formatCount, formatPercent, formatSeconds } from "../../format";
import { failedTests, Measured } from "../run/BuildLog";

const DECISION: Record<RewriteDecision, { label: string; tone: string }> = {
  kept: { label: "Kept", tone: "ok" },
  wrong_result: { label: "Rejected: wrong data", tone: "bad" },
  run_error: { label: "Rejected: run error", tone: "bad" },
  not_faster: { label: "Rejected: not faster", tone: "muted" },
  timeout: { label: "Rejected: timed out", tone: "warn" },
};

const CARD_TYPE: Record<string, string> = {
  kpi: "KPI",
  line: "Line",
  bar: "Bar",
  combo: "Combo",
  heatmap: "Heatmap",
  table: "Table",
  scatter: "Scatter",
};

function named(...names: (string | null)[]): string {
  return names.filter(Boolean).join(", ");
}

function reasonOf(rewrite: Rewrite): string {
  const { equivalence, run_error, speed } = rewrite.evidence;
  switch (rewrite.decision) {
    case "run_error":
      return run_error ?? "The rewrite did not run.";
    case "timeout":
      return "The rewrite passed the time limit.";
    case "wrong_result":
      if (equivalence?.schema_diff.length) {
        return `Output columns differ: ${equivalence.schema_diff.join(", ")}`;
      }
      return `${formatCount(equivalence?.only_in_left ?? 0)} original rows are missing and ${formatCount(equivalence?.only_in_right ?? 0)} rows are new.`;
    default:
      return speed
        ? `${formatPercent(Math.abs(speed.relative_improvement))} ${speed.relative_improvement < 0 ? "slower" : "faster"}; at least ${formatPercent(speed.required_improvement)} faster is needed to rule out noise.`
        : "No timing was recorded.";
  }
}

function RewriteTable({ rewrites }: { rewrites: Rewrite[] }) {
  return (
    <div className="rn-table-wrap">
      <table className="rn-table cg-wrap">
        <caption className="rn-caption">Rewrite log</caption>
        <thead>
          <tr>
            <th scope="col">Model</th>
            <th scope="col">Rewrite</th>
            <th scope="col">Decision</th>
            <th scope="col" className="num">
              Median before
            </th>
            <th scope="col" className="num">
              Median after
            </th>
          </tr>
        </thead>
        <tbody>
          {rewrites.map((rewrite) => (
            <tr key={`${rewrite.model_name}-${rewrite.candidate_sql}`}>
              <td>{rewrite.model_name}</td>
              <td className="cg-prose">
                {rewrite.evidence.idea}
                <details>
                  <summary>Show SQL</summary>
                  <pre>{rewrite.candidate_sql}</pre>
                </details>
              </td>
              <td className="cg-prose">
                <span className={`rn-status ${DECISION[rewrite.decision].tone}`}>
                  {DECISION[rewrite.decision].label}
                </span>
                <div className="ws-sub">{reasonOf(rewrite)}</div>
              </td>
              <td className="num">
                <Measured
                  value={rewrite.evidence.speed?.baseline_median ?? null}
                  format={formatSeconds}
                />
              </td>
              <td className="num">
                <Measured
                  value={rewrite.evidence.speed?.candidate_median ?? null}
                  format={formatSeconds}
                />
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

function BuildComparison({ before, after }: { before: ExecutionReport; after: ExecutionReport }) {
  const baseline = new Map(before.models.map((model) => [model.model_name, model]));
  return (
    <div className="rn-table-wrap">
      <table className="rn-table">
        <caption className="rn-caption">Sandbox build before and after optimization</caption>
        <thead>
          <tr>
            <th scope="col">Model</th>
            <th scope="col" className="num">
              Time before
            </th>
            <th scope="col" className="num">
              Time after
            </th>
            <th scope="col" className="num">
              Rows scanned before
            </th>
            <th scope="col" className="num">
              Rows scanned after
            </th>
          </tr>
        </thead>
        <tbody>
          {after.models.map((model) => {
            const old = baseline.get(model.model_name);
            return (
              <tr key={model.model_name}>
                <td>{model.model_name}</td>
                <td className="num">
                  <Measured value={old?.seconds ?? null} format={formatSeconds} />
                </td>
                <td className="num">{formatSeconds(model.seconds)}</td>
                <td className="num">
                  <Measured value={old?.rows_scanned ?? null} format={formatCount} />
                </td>
                <td className="num">
                  <Measured value={model.rows_scanned} format={formatCount} />
                </td>
              </tr>
            );
          })}
        </tbody>
        <tfoot>
          <tr>
            <th scope="row">Whole pipeline</th>
            <td className="num">{formatSeconds(before.total_seconds)}</td>
            <td className="num">{formatSeconds(after.total_seconds)}</td>
            <td />
            <td />
          </tr>
        </tfoot>
      </table>
    </div>
  );
}

function DashboardTable({ cards }: { cards: DashboardCard[] }) {
  return (
    <div className="rn-table-wrap">
      <table className="rn-table cg-wrap">
        <thead>
          <tr>
            <th scope="col">Page</th>
            <th scope="col">Card</th>
            <th scope="col">Type</th>
            <th scope="col">Metric</th>
            <th scope="col">Dimension</th>
            <th scope="col">Filters</th>
          </tr>
        </thead>
        <tbody>
          {cards.map((card) => (
            <tr key={card.key}>
              <td className="cg-prose">{card.page ?? <span className="rn-faint">none</span>}</td>
              <td className="cg-prose">
                {card.title}
                <details>
                  <summary>Show query</summary>
                  <pre>{card.sql}</pre>
                </details>
              </td>
              <td className="cg-prose">{CARD_TYPE[card.kind] ?? card.kind}</td>
              <td>{named(card.metric, card.second_metric)}</td>
              <td>
                {named(card.dimension, card.second_dimension) || (
                  <span className="rn-faint">none</span>
                )}
              </td>
              <td>{card.filters.join(", ") || <span className="rn-faint">none</span>}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

function Checks({ evidence }: { evidence: Evidence }) {
  const { report } = evidence;
  const failed = failedTests(report);
  const warned = report.tests.filter((test) => test.status === "warn").length;
  const quarantined = Object.values(report.quarantine_counts).reduce((sum, n) => sum + n, 0);
  return (
    <dl className="ws-summary">
      <div>
        <dt>Tests passed</dt>
        <dd>
          {report.tests.length - failed} of {report.tests.length}
        </dd>
      </div>
      <div>
        <dt>Test warnings</dt>
        <dd>{warned}</dd>
      </div>
      <div>
        <dt>Rows quarantined</dt>
        <dd>{formatCount(quarantined)}</dd>
      </div>
      <div>
        <dt>Build time</dt>
        <dd>{formatSeconds(report.total_seconds)}</dd>
      </div>
    </dl>
  );
}

export function EvidencePanel({ evidence }: { evidence: Evidence }) {
  return (
    <>
      <section aria-labelledby="cg-checks-title">
        <h2 id="cg-checks-title" className="ws-h2">
          Checks on v{evidence.version}
        </h2>
        <Checks evidence={evidence} />
        <p className="cg-note">Every model and test is listed under Sandbox builds below.</p>
      </section>

      <section aria-labelledby="cg-speed-title" className="cg-stack">
        <div>
          <h2 id="cg-speed-title" className="ws-h2">
            Optimization
          </h2>
          <p className="gt-hint cg-measure">
            These numbers are the time to build the data on DuckDB. They say nothing about how fast
            the dashboard on Postgres answers. A rewrite is kept only when it returns the same rows
            and its median time beats the measuring noise.
          </p>
        </div>
        {evidence.baseline && (
          <BuildComparison before={evidence.baseline} after={evidence.report} />
        )}
        {evidence.rewrites.length > 0 ? (
          <RewriteTable rewrites={evidence.rewrites} />
        ) : (
          <p className="ws-muted">No rewrite was tried in this run. The original queries stand.</p>
        )}
      </section>

      <section aria-labelledby="cg-dashboard-title">
        <h2 id="cg-dashboard-title" className="ws-h2">
          Dashboard to be created
        </h2>
        {evidence.dashboard.length > 0 ? (
          <DashboardTable cards={evidence.dashboard} />
        ) : (
          <p className="ws-muted">This version cannot answer any dashboard card.</p>
        )}
      </section>
    </>
  );
}
