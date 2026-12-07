// The evidence for one deal in an attribution run: what it is, what it is
// worth, whether it was credited, and the chain of steps behind that, each
// as a plain sentence built from the run's structured fields. Records are
// named by title; ids and URNs stay on hover. Server-safe (no hooks).

import type { ReactNode } from "react";

import { RecordLink, ToneBadge, when } from "@/components/revenue/kit";
import {
  CHANNEL_LABEL,
  NOT_CREDITABLE_LABEL,
  SOURCE_NAME,
  formatMinor,
  reasonLabel,
  type EvidenceStep,
  type OutcomeEvidence,
  type RunDetail,
} from "@/lib/revenue-client";

/** The fields of a run the evidence needs. */
export type RunContext = Pick<RunDetail, "model" | "window_days" | "campaign_names" | "outcome_meta">;

const STEP_LABEL: Record<EvidenceStep["kind"], string> = {
  outcome: "Deal",
  identity: "Person",
  consent: "Consent",
  touch: "Touch",
  credit: "Credit",
};

const MODEL_SENTENCE: Record<string, string> = {
  last_eligible_touch: "Credited to the last eligible touch",
  first_eligible_touch: "Credited to the first eligible touch",
};

const STATE_WORD: Record<OutcomeEvidence["state"], string> = { won: "Won", lost: "Lost", open: "Open" };

export function creditRule(run: Pick<RunDetail, "model" | "window_days">): string {
  return `${MODEL_SENTENCE[run.model] ?? "Credited"} within ${run.window_days} days.`;
}

function Step({
  s,
  ev,
  run,
}: {
  s: EvidenceStep;
  ev: OutcomeEvidence;
  run: RunContext;
}) {
  const names = run.campaign_names;
  let body: ReactNode;
  if (s.kind === "outcome") {
    const where = SOURCE_NAME[ev.source ?? run.outcome_meta?.[ev.outcome_id]?.source ?? ""];
    body =
      ev.evidence_level === "signed_source"
        ? `${STATE_WORD[ev.state]} in ${where ?? "a signed source"}, signed by the source.`
        : `${STATE_WORD[ev.state]}, reported through ${where ?? "the API"}, not signed.`;
  } else if (s.kind === "identity") {
    body = (
      <>
        The deal and the touches name the same{" "}
        <RecordLink urn={s.ref} className="text-muted-foreground underline">person</RecordLink>.
      </>
    );
  } else if (s.kind === "consent") {
    const version = s.detail.split(" under ")[1]?.replace(/^policy /, "").replace(/\.$/, "");
    body = version ? `Agreed to attribution under policy ${version}.` : "Agreed to attribution.";
  } else if (s.kind === "touch") {
    const [channel, urn] = s.detail.split(" touch on ");
    body = (
      <>
        {CHANNEL_LABEL[channel] ?? "Campaign"} touch on{" "}
        {urn ? (
          <RecordLink urn={urn} className="text-muted-foreground underline">
            {names[urn] || "a campaign"}
          </RecordLink>
        ) : (
          "a campaign"
        )}
        .
      </>
    );
  } else {
    body = creditRule(run);
  }
  return (
    <li className="relative text-xs" title={s.kind === "outcome" || s.kind === "identity" ? undefined : s.ref}>
      <span aria-hidden className="absolute -left-[1.3rem] top-1 size-2 rounded-full border bg-background" />
      <div className="flex flex-wrap items-baseline justify-between gap-x-3">
        <span className="font-medium text-foreground">
          {STEP_LABEL[s.kind]}
        </span>
        {s.at ? <span className="tabular-nums text-muted-foreground">{when(s.at)}</span> : null}
      </div>
      <p className="text-pretty break-words text-muted-foreground">{body}</p>
    </li>
  );
}

export function DealCard({ o, run }: { o: OutcomeEvidence; run: RunContext }) {
  const names = run.campaign_names;
  const title = run.outcome_meta?.[o.outcome_id]?.title;
  const unpriced = o.reason === "not_creditable";
  return (
    <article className="min-w-0 rounded-lg border bg-card p-4">
      <div className="flex flex-wrap items-start justify-between gap-2">
        <div className="min-w-0">
          <RecordLink urn={o.source_ref} className="block break-words text-sm font-medium">
            {title || "Untitled deal"}
          </RecordLink>
          <div
            className={
              o.value_minor == null
                ? "mt-0.5 text-xs text-muted-foreground"
                : "mt-0.5 font-mono text-xs tabular-nums text-muted-foreground"
            }
          >
            {formatMinor(o.value_minor, o.currency)}
          </div>
        </div>
        <div className="flex flex-wrap gap-1.5">
          <ToneBadge tone={o.evidence_level === "signed_source" ? "good" : "quiet"}>
            {o.evidence_level === "signed_source" ? "Signed" : "Reported"}
          </ToneBadge>
          {o.attributed ? (
            <ToneBadge tone="good">Credited</ToneBadge>
          ) : (
            <ToneBadge tone="wait">{reasonLabel(o.reason)}</ToneBadge>
          )}
        </div>
      </div>
      {o.attributed && o.campaign_urn ? (
        <p className="mt-2 break-words text-xs text-muted-foreground">
          To{" "}
          <RecordLink urn={o.campaign_urn} className="text-foreground underline">
            {names[o.campaign_urn] || "a campaign"}
          </RecordLink>
        </p>
      ) : null}
      {unpriced ? (
        <p className="mt-2 text-xs text-muted-foreground">
          {NOT_CREDITABLE_LABEL[o.not_creditable ?? ""] ?? "Its amount cannot be counted"}, so it is
          kept on the ledger and never credited.
        </p>
      ) : null}
      <ol className="mt-3 space-y-2 border-l pl-4">
        {o.chain.map((s, i) => (
          <Step key={`${s.kind}-${i}`} s={s} ev={o} run={run} />
        ))}
      </ol>
    </article>
  );
}

