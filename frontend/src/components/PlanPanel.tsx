import { useResource } from "../context";
import { ApiError } from "../lib/api";
import type { CreativePlan, Marketplace } from "../types";
import { Badge, ErrorNotice, Loading, Panel } from "./Common";

const PLANNERS: Record<string, string> = {
  gemini: "Planned by Gemini",
  chatgpt: "Planned by ChatGPT",
  local: "Planned by local rules",
};

/** Who planned this product's image set, the model it invented, and every panel prompt. */
export function PlanPanel({ asin, marketplace = "" }: { asin: string; marketplace?: Marketplace | "" }) {
  const plan = useResource<CreativePlan>(
    `/api/asins/${encodeURIComponent(asin)}/plan${marketplace ? `?marketplace=${marketplace}` : ""}`,
  );
  const missing = plan.error instanceof ApiError && plan.error.status === 404;
  return (
    <Panel title="Creative plan">
      {plan.isPending ? (
        <Loading label="Loading the plan" />
      ) : missing ? (
        <p className="muted">
          No prompts yet. They are prepared when you queue generation for this
          product.
        </p>
      ) : plan.error ? (
        <ErrorNotice error={plan.error} onRetry={() => void plan.refetch()} />
      ) : plan.data ? (
        <>
          <div className="row wrap plan-summary">
            <Badge
              status={
                plan.data.plannedBy === "local" ? "local rules" : "ai planned"
              }
            />
            <strong>
              {PLANNERS[plan.data.plannedBy] ||
                `Planned by ${plan.data.plannedBy}`}
            </strong>
            {plan.data.plannedBy === "local" && (
              <span className="small-text muted">
                The AI planner was off, unavailable, or returned an invalid
                plan, so prompts were built from the listing data.
              </span>
            )}
          </div>
          <dl className="plan-facts">
            <div>
              <dt>Model</dt>
              <dd>
                {plan.data.modelRequired
                  ? plan.data.modelCard || "Not recorded"
                  : "No model. This product is shown on its own."}
              </dd>
            </div>
            {plan.data.backgroundFamily && (
              <div>
                <dt>Setting</dt>
                <dd>{plan.data.backgroundFamily}</dd>
              </div>
            )}
          </dl>
          <div className="plan-panels">
            {plan.data.panels.map((panel) => (
              <details key={panel.id}>
                <summary>
                  <span className="slot-number">
                    {String(panel.order).padStart(2, "0")}
                  </span>
                  <span>{panel.title || panel.id.replaceAll("_", " ")}</span>
                </summary>
                {panel.unsupported && <p className="error-text" role="alert">{panel.unsupported}</p>}
                {panel.direction && <dl className="plan-facts">{Object.entries(panel.direction).map(([key, value]) => <div key={key}><dt>{key.replaceAll("_", " ")}</dt><dd>{value}</dd></div>)}</dl>}
                <pre className="plan-prompt">{panel.prompt}</pre>
              </details>
            ))}
          </div>
        </>
      ) : null}
    </Panel>
  );
}
