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
  needs_refresh?: boolean;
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
  /** Null when the source gave no amount; see not_creditable. */
  value_minor: number | null;
  currency: string | null;
  attributed: boolean;
  campaign_urn: string | null;
  reason: string;
  evidence_level: "signed_source" | "api_reported";
  source?: string;
  /** Why a deal on the ledger can never be credited (no amount, a currency not counted). */
  not_creditable?: string | null;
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
  /** Title and source of each deal, by outcome id. Titles come from the source's card. */
  outcome_meta?: Record<string, { source: string; title: string | null }>;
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
  outcome_title?: string | null;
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

/** Minor-unit exponents that are not 2 (mirrors contracts.CURRENCY_EXPONENTS). */
const CURRENCY_EXPONENT: Record<string, number> = {
  JPY: 0, KRW: 0, BHD: 3, KWD: 3, OMR: 3, JOD: 3, TND: 3,
};

/** Integer minor units to a display amount. Never sums across currencies. */
export function formatMinor(minor: number | null, currency: string | null = "USD"): string {
  if (minor == null || !currency) return "No amount";
  const exp = CURRENCY_EXPONENT[currency] ?? 2;
  const unit = 10 ** exp;
  return new Intl.NumberFormat("en-US", {
    style: "currency",
    currency,
    minimumFractionDigits: minor % unit === 0 ? 0 : exp,
    maximumFractionDigits: minor % unit === 0 ? 0 : exp,
  }).format(minor / unit);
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
  conflicting_revision: "Conflicting deal reports require review",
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
  not_creditable: "Not creditable",
};

/** Why a deal is on the ledger but never credited. */
export const NOT_CREDITABLE_LABEL: Record<string, string> = {
  no_amount: "The deal has no amount",
  missing_close_time: "The original close date is missing",
  conflicting_revision: "Conflicting deal reports require review",
  currency_unsupported: "Its currency is not counted",
  amount_not_exact: "Its amount is not exact",
};

export const SOURCE_NAME: Record<string, string> = { scalar: "Scalar", api: "the API" };

/** Where a record lives. Marketer's own campaigns open here; records in
 * other Admetos apps open through the platform resolver. */
export function recordHref(urn: string): string | null {
  const p = urn.split(":");
  if (p.length < 5 || p[0] !== "urn" || p[1] !== "admetos") return null;
  const id = p.slice(4).join(":");
  if (p[2] === "marketer") {
    if (p[3] === "ad_campaign") return `/ads/campaigns/${id}`;
    if (p[3] === "article") return `/articles/${id}`;
    if (p[3] === "campaign") return `/campaigns/${id}`;
    if (p[3] === "video") return `/queue/${id}`;
  }
  return `https://accounts.admetos.org/l/${urn}`;
}

/** The kind of record a URN names, in words ("deal", "contact"). */
export function recordKind(urn: string): string {
  const kind = urn.split(":")[3] ?? "";
  return kind.replaceAll("_", " ");
}

export function reasonLabel(code: string): string {
  const known = REASON_LABEL[code];
  if (known) return known;
  const words = code.replaceAll("_", " ").trim();
  return words ? words[0].toUpperCase() + words.slice(1) : "Not credited";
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

export interface BudgetEvidence {
  campaign_urn: string;
  status: ProofStatus;
  currency: string | null;
  proven_revenue_minor: number;
  counted_outcomes: number;
  spend_minor: number | null;
  spend_currency: string;
  return_on_spend: string | null;
  run_as_of: string | null;
  run_id: string | null;
  period_start: string;
  period_end_exclusive: string;
  touch_window_days: number;
  needs_refresh: boolean;
  reasons: string[];
}

/** Never use an old approval snapshot when a fresh read is missing. */
export function budgetSummary(proof: BudgetEvidence, campaign: string) {
  if (proof.campaign_urn !== campaign || !proof.period_start || !proof.period_end_exclusive ||
      typeof proof.needs_refresh !== "boolean") return "Reporting period unavailable";
  if (proof.needs_refresh) return "Refresh attribution before using these figures";
  if (!proof.run_id || !proof.run_as_of) return "No attribution run yet";
  if (proof.counted_outcomes === 0 || !proof.currency) return "No credited deals in this period";
  const booked = formatMinor(proof.proven_revenue_minor, proof.currency);
  const deals = proof.counted_outcomes === 1 ? "1 deal" : proof.counted_outcomes + " deals";
  const ratio = proof.status === "proven" && proof.currency === proof.spend_currency &&
    proof.spend_minor != null && proof.spend_minor > 0 && proof.return_on_spend != null
    ? " · " + proof.return_on_spend + "× spend" : "";
  return PROOF_LABEL[proof.status] + " · " + deals + " · " + booked + " booked" + ratio;
}
