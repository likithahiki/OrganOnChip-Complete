const COLORS: Record<string, string> = {
  connected: "green", fresh: "green", ok: "green", verified: "green", completed: "green", ready: "green",
  acknowledged: "blue", applied: "blue", approved: "blue", dispatched: "blue", running: "blue", sent: "blue",
  stale: "amber", warning: "amber", awaiting_approval: "amber", pending: "amber", suspect: "amber", queued: "amber",
  processing: "amber", open: "amber", blocked: "amber", expired: "grey", cancelled: "grey", rejected: "grey",
  disconnected: "red", fault: "red", critical: "red", invalid: "red", failed: "red", timeout: "red",
  verification_failed: "red", sensor_unavailable: "red", never_seen: "grey", no_data: "grey", disabled: "grey",
  resolved: "grey", info: "blue", simulated: "sim", replay: "sim", live: "green",
};

export function Badge({ value, label, color }: { value?: string | null; label?: string; color?: string }) {
  const v = (value ?? "").toLowerCase();
  const c = color ?? COLORS[v] ?? "grey";
  return <span className={`badge ${c}`}>{label ?? (value ? value.replace(/_/g, " ") : "—")}</span>;
}

export function SourceBadge({ source }: { source?: string | null }) {
  if (!source) return <Badge value="no_data" label="no data" />;
  const label = source === "simulated" ? "SIMULATED" : source === "replay" ? "REPLAY" : "LIVE";
  return <Badge value={source} label={label} />;
}

const STATE_LABEL: Record<string, [string, string]> = {
  SIMULATION: ["Simulated", "sim"],
  MONITORING: ["Monitoring only", "blue"],
  PROPOSAL_PENDING: ["Proposal pending", "amber"],
  AWAITING_APPROVAL: ["Awaiting approval", "amber"],
  ACTUATING: ["Actuating", "blue"],
  VERIFYING: ["Verifying response", "blue"],
  FAULT: ["Fault", "red"],
  EMERGENCY_STOP: ["Emergency stop", "red"],
  INITIALIZING: ["Initializing", "grey"],
};

export function StateBadge({ state }: { state?: string }) {
  const [label, color] = STATE_LABEL[state ?? ""] ?? [state ?? "—", "grey"];
  return <Badge color={color} label={label} />;
}

const MODE_LABEL: Record<string, [string, string]> = {
  simulation: ["Simulation mode", "sim"],
  monitoring: ["Monitoring only", "blue"],
  manual: ["Manual control", "amber"],
  supervised_auto: ["Supervised automatic control", "amber"],
};

export function ModeBadge({ mode }: { mode?: string | null }) {
  const [label, color] = MODE_LABEL[mode ?? ""] ?? [mode ?? "—", "grey"];
  return <Badge color={color} label={label} />;
}
