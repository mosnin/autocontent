// Orbit sends an opaque decision UUID on the final line. This is a text
// reference for a reviewer, never a grant, authentication or verified origin.
const decisionSuffix = /\r?\n\r?\nOrbit decision ([0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12})$/i;

export function splitDecision(value: string | null | undefined) {
  const objective = value ?? "";
  const match = decisionSuffix.exec(objective);
  return match
    ? { objective: objective.slice(0, match.index), decision: match[1] }
    : { objective, decision: null };
}

export function matchesCampaign(name: string, objective: string | null | undefined, text: string) {
  const query = text.trim().toLocaleLowerCase();
  return !query || [name, objective ?? ""].some((field) => field.toLocaleLowerCase().includes(query));
}
