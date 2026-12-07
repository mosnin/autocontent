// Types and formatting for the Revenue product (/api/v1/revenue). Pure and
// client-safe: server pages fetch with `api()` from lib/api, client
// components mutate through the /api/proxy route.

export interface RevenuePolicy {
  deliveries_enabled: boolean;
  require_approval: boolean;
  require_signed_source: boolean;
  min_outcomes_for_proof: number;
  attribution_model: "last_eligible_touch" | "first_eligible_touch";
  window_days: number;
  updated_at: string | null;
}

export interface RevenueSource {
  name: string;
  label: string;
  configured: boolean;
  evidence_level: "signed_source" | "api_reported";
  event_types?: string[];
}

export type ProofStatus = "not_proven" | "insufficient_evidence" | "proven";

export type MoneyByCurrency = Record<string, { won_minor: number; attributed_minor: number }>;

export interface RevenueOverview {
  engine: string;
  policy: RevenuePolicy;
  sources: RevenueSource[];
  counts: { touches: number; deals: number; subjects: number; awaiting: number };
  latest_run: {
    id: string;
    as_of: string;
    model: string;
    window_days: number;
    totals: Record<string, number>;
    revenue: MoneyByCurrency;
    limitations: string[];
  } | null;
  campaigns: {
    campaign_urn: string;
    name: string;
    channel: string;
    currency: string;
    revenue_minor: number;
    won_outcomes: number;
    signed_outcomes: number;
    proof: ProofStatus;
  }[];
}

export interface RunSummary {
  id: string;
  version: string;
  model: string;
  window_days: number;
  as_of: string;
  input_sha256: string;
  totals: Record<string, number>;
  revenue: MoneyByCurrency;
  created_by: string;
  created_at: string;
}

export interface EvidenceStep {
  kind: "outcome" | "identity" | "consent" | "touch" | "credit";
  ref: string;
  detail: string;
  at: string | null;
}

export interface OutcomeEvidence {
  outcome_id: string;
  source_ref: string;
  state: "open" | "won" | "lost";
  value_minor: number;
  currency: string;
  attributed: boolean;
  campaign_urn: string | null;
  reason: string;
  evidence_level: "signed_source" | "api_reported";
  chain: EvidenceStep[];
}

export interface RunRowResult {
  campaign_urn: string;
  channel: string;
  currency: string;
  revenue_minor: number;
  won_outcomes: number;
  signed_outcomes: number;
  outcome_ids: string[];
  touch_ids: string[];
}

export interface RunDetail extends RunSummary {
  result: {
    rows: RunRowResult[];
    outcomes: OutcomeEvidence[];
    limitations: string[];
  };
  campaign_names: Record<string, string>;
  reconciliation: { ok: boolean; issues: { code: string; entity_id: string; message: string }[] };
}

export interface ConversionRow {
  id: string;
  outcome_id: string;
  run_id: string | null;
  destination: "google_ads" | "meta_ads";
  state: "blocked" | "preview" | "approved";
  blocked_reasons: string[];
  payload_preview: { value_minor?: number; currency?: string; outcome_ref?: string; occurred_at?: string };
  approved_by: string | null;
  approved_at: string | null;
  created_at: string;
  updated_at: string;
}

export interface AuditRow {
  id: number;
  actor: string;
  actor_email: string;
  action: string;
  target_type: string;
  target_id: string;
  detail: Record<string, unknown>;
  created_at: string;
}

/** Integer minor units to a display amount. Never sums across currencies. */
export function formatMinor(minor: number, currency = "USD"): string {
  return new Intl.NumberFormat("en-US", {
    style: "currency",
    currency,
    maximumFractionDigits: minor % 100 === 0 ? 0 : 2,
  }).format(minor / 100);
}

/** Every currency a run touched, formatted and joined; "$0" when none. */
export function formatByCurrency(
  revenue: MoneyByCurrency,
  key: "won_minor" | "attributed_minor",
): string {
  const parts = Object.entries(revenue)
    .filter(([, v]) => v[key] > 0)
    .map(([cur, v]) => formatMinor(v[key], cur));
  return parts.length ? parts.join(" + ") : formatMinor(0);
}

export const CHANNEL_LABEL: Record<string, string> = {
  ads: "Ads",
  press: "Press",
  studio: "Studio",
  campaigns: "Campaigns",
};

export const PROOF_LABEL: Record<ProofStatus, string> = {
  proven: "Proven",
  insufficient_evidence: "Too few deals",
  not_proven: "Not proven",
};

export const REASON_LABEL: Record<string, string> = {
  not_won: "Not won",
  no_identity: "Deal names no person",
  no_touch_for_subject: "No touch for this person",
  no_touch_in_window: "No touch in the window",
  consent_missing: "No consent at the time",
  consent_withdrawn: "Consent withdrawn",
  kill_switch_engaged: "Conversions are off",
  outcome_not_won: "Deal is not won",
  conversion_consent_missing: "No conversion consent",
  evidence_missing: "Not attributed in the latest run",
  source_not_signed: "Source is not signed",
};

export function reasonLabel(code: string): string {
  return REASON_LABEL[code] ?? code.replaceAll("_", " ");
}

/** The last path segment of a URN, short enough for a table cell. */
export function shortRef(ref: string): string {
  const parts = ref.split(":");
  return parts.length >= 5 ? `${parts[3]} ${parts.slice(4).join(":").slice(0, 12)}` : ref.slice(0, 18);
}

export const PROOF_TONE: Record<ProofStatus, string> = {
  proven:
    "bg-emerald-100 text-emerald-700 dark:bg-emerald-950 dark:text-emerald-400 border-emerald-200 dark:border-emerald-900",
  insufficient_evidence:
    "bg-amber-100 text-amber-700 dark:bg-amber-950 dark:text-amber-400 border-amber-200 dark:border-amber-900",
  not_proven: "border text-muted-foreground bg-transparent",
};

export async function revenueMutate<T>(path: string, method: string, body?: unknown): Promise<T> {
  const res = await fetch(`/api/proxy/api/v1/revenue${path}`, {
    method,
    headers: { "content-type": "application/json" },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  if (!res.ok) {
    let detail = `${res.status}`;
    try {
      const j = await res.json();
      detail = typeof j.detail === "string" ? j.detail : detail;
    } catch {
      /* keep the status */
    }
    throw new Error(detail);
  }
  return res.json() as Promise<T>;
}
