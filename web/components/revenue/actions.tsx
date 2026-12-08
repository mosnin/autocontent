"use client";

// The Revenue product's mutations. Each one is a single API call; the
// backend owns every rule (consent, kill switch, approval re-check), so a
// refusal arrives as the server's own reason.

import * as React from "react";
import { useRouter } from "next/navigation";
import { toast } from "sonner";

import { Button } from "@/components/ui/button";
import { Label } from "@/components/ui/label";
import { Input } from "@/components/ui/input";
import { Switch } from "@/components/ui/switch";
import { toastActionError } from "@/lib/errors";
import { revenueMutate, type RevenuePolicy, type RunSummary } from "@/lib/revenue-client";
import { chime } from "@/lib/sounds";
import { Checkmark } from "@/components/jiggicons";

export function RunAttributionButton({
  variant = "default",
  label = "Run attribution",
}: {
  variant?: "default" | "outline";
  label?: string;
}) {
  const router = useRouter();
  const [busy, setBusy] = React.useState(false);
  const run = async () => {
    setBusy(true);
    try {
      const r = await revenueMutate<RunSummary>("/runs", "POST", {});
      toast.success(`Run complete: ${r.totals.attributed ?? 0} of ${r.totals.won ?? 0} won deals attributed`);
      router.push(`/revenue/runs/${r.id}`);
      router.refresh();
    } catch (e) {
      toastActionError(e instanceof Error ? e.message : undefined, "Couldn't run attribution");
    } finally {
      setBusy(false);
    }
  };
  return (
    <Button disabled={busy} onClick={() => void run()} variant={variant}>
      {busy ? "Running…" : label}
    </Button>
  );
}

export function ApproveConversionButton({ id }: { id: string }) {
  const router = useRouter();
  const [busy, setBusy] = React.useState(false);
  const approve = async () => {
    setBusy(true);
    try {
      await revenueMutate(`/conversions/${id}/approve`, "POST");
      chime(Checkmark);
      toast.success("Approved");
    } catch (e) {
      toastActionError(e instanceof Error ? e.message : undefined, "Approval refused");
    } finally {
      setBusy(false);
      router.refresh();
    }
  };
  return (
    <Button disabled={busy} onClick={() => void approve()} size="sm" variant="outline">
      {busy ? "Approving..." : "Approve"}
    </Button>
  );
}

const TOGGLES: { key: "deliveries_enabled" | "require_approval" | "require_signed_source"; label: string; hint: string }[] = [
  {
    key: "deliveries_enabled",
    label: "Send conversions",
    hint: "Off blocks every conversion, whatever else is true.",
  },
  {
    key: "require_approval",
    label: "A person approves each conversion",
    hint: "Agents can ask; only you can approve.",
  },
  {
    key: "require_signed_source",
    label: "Only signed sources count as proof",
    hint: "Deals reported through the API are shown but never prove a campaign.",
  },
];

export function PolicyForm({ initial }: { initial: RevenuePolicy }) {
  const router = useRouter();
  const [policy, setPolicy] = React.useState(initial);
  const [busy, setBusy] = React.useState(false);

  const save = async (patch: Partial<RevenuePolicy>) => {
    setBusy(true);
    try {
      const next = await revenueMutate<RevenuePolicy>("/policy", "PATCH", patch);
      setPolicy(next);
      toast.success("Policy saved");
      router.refresh();
    } catch (e) {
      toastActionError(e instanceof Error ? e.message : undefined, "Couldn't save the policy");
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="divide-y rounded-lg border bg-card">
      {TOGGLES.map((t) => (
        <div key={t.key} className="flex items-center justify-between gap-6 p-4">
          <div className="min-w-0">
            <Label htmlFor={`rev-${t.key}`} className="text-sm font-medium">
              {t.label}
            </Label>
            <p className="mt-0.5 text-xs text-muted-foreground">{t.hint}</p>
          </div>
          <Switch
            id={`rev-${t.key}`}
            checked={policy[t.key]}
            disabled={busy}
            onCheckedChange={(v) => void save({ [t.key]: v })}
          />
        </div>
      ))}
      <div className="grid gap-4 p-4 sm:grid-cols-3">
        <div className="space-y-1.5">
          <Label htmlFor="rev-model">Credit</Label>
          <select
            id="rev-model"
            className="h-9 w-full rounded-md border border-input bg-background px-3 text-sm"
            disabled={busy}
            value={policy.attribution_model}
            onChange={(e) =>
              void save({ attribution_model: e.target.value as RevenuePolicy["attribution_model"] })
            }
          >
            <option value="last_eligible_touch">Last consented touch</option>
            <option value="first_eligible_touch">First consented touch</option>
          </select>
        </div>
        <NumberField
          id="rev-window"
          label="Window (days)"
          min={1}
          max={365}
          value={policy.window_days}
          disabled={busy}
          onCommit={(n) => void save({ window_days: n })}
        />
        <NumberField
          id="rev-min"
          label="Deals needed for proof"
          min={1}
          max={1000}
          value={policy.min_outcomes_for_proof}
          disabled={busy}
          onCommit={(n) => void save({ min_outcomes_for_proof: n })}
        />
      </div>
    </div>
  );
}

function NumberField({
  id,
  label,
  value,
  min,
  max,
  disabled,
  onCommit,
}: {
  id: string;
  label: string;
  value: number;
  min: number;
  max: number;
  disabled: boolean;
  onCommit: (n: number) => void;
}) {
  const [draft, setDraft] = React.useState(String(value));
  React.useEffect(() => setDraft(String(value)), [value]);
  const commit = () => {
    const n = Number(draft);
    if (!Number.isInteger(n) || n < min || n > max) {
      toast.error(`${label}: a whole number from ${min} to ${max}`);
      setDraft(String(value));
      return;
    }
    if (n !== value) onCommit(n);
  };
  return (
    <div className="space-y-1.5">
      <Label htmlFor={id}>{label}</Label>
      <Input
        id={id}
        type="number"
        inputMode="numeric"
        min={min}
        max={max}
        value={draft}
        disabled={disabled}
        onBlur={commit}
        onChange={(e) => setDraft(e.target.value)}
        onKeyDown={(e) => {
          if (e.key === "Enter") commit();
        }}
      />
    </div>
  );
}
