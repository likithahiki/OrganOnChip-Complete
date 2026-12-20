import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { afterEach, describe, expect, it, vi } from "vitest";
import App from "../App";
import { LoopHistory } from "../pages/Simulator";
import { ChipStage } from "../sim/ChipStage";
import {
  channelPoint, engineStatus, episodeSummary, forwardMode, forwardPoint, groupEpisodes, inputParts, pumpSpeed,
  setpointSeries, simColor,
} from "../sim/model";
import type { Command, ControlStatus, MeasurementSummary, TraceEntry } from "../types";

const T = (s: number) => new Date(Date.UTC(2026, 11, 18, 22, 0, s)).toISOString();

const inputs = {
  measurement_key: "dissolved_oxygen", display_name: "Dissolved oxygen", unit: "%", precision: 1, mean: 55.7, latest: 55.2,
  points: 15, window_s: 15, completeness: 1, latest_age_s: 1, slope_per_min: -2.4, target: 60, tolerance: 4, error: -4.3,
  forecast: 53.3, forecast_horizon_s: 60, forecast_model: "baseline-linear-trend", forecast_quality: 0.6, forecast_used: false,
  actuator_id: "perfusion_pump", actuator_name: "Simulated perfusion pump", actuator_value: 20, actuator_units: "uL/min",
  seconds_since_last_action: null,
};

// newest first, like the API
const trace: TraceEntry[] = [
  { id: 7, kind: "verification", at: T(40), last_at: T(40), count: 1, text: "Feedback after 10 s: error −4.30 → +0.10 %: response verified",
    proposal_id: "p1", passed: true, error_before: -4.3, error_after: 0.1 },
  { id: 6, kind: "ack", at: T(13), last_at: T(13), count: 1, text: "esp32-sim-01 applied perfusion_pump = 24.3 uL/min", proposal_id: "p1", status: "applied" },
  { id: 5, kind: "command", at: T(12), last_at: T(12), count: 1, text: "Command sent", proposal_id: "p1", previous_value: 20, value: 24.3, units: "uL/min" },
  { id: 4, kind: "approval", at: T(12), last_at: T(12), count: 1, text: "Approved by local-dev", proposal_id: "p1", actor: "local-dev" },
  { id: 3, kind: "awaiting_approval", at: T(10), last_at: T(10), count: 1, text: "Proposal waiting for operator approval", proposal_id: "p1" },
  { id: 2, kind: "feedback", at: T(10), last_at: T(10), count: 1, text: "DO below target", proposal_id: "p1", inputs,
    output: { action: "propose", code: "PROPOSE", reason: "Dissolved oxygen mean over 15s is 55.7 %, 4.3 % below target", proposed_value: 24.3, step: 4.3 } },
  { id: 1, kind: "feedback", at: T(0), last_at: T(8), count: 5, text: "within tolerance", inputs: { ...inputs, mean: 58.5, error: -1.5 },
    output: { action: "none", code: "WITHIN_TOLERANCE", reason: "Dissolved oxygen within tolerance (-1.5 %)", proposed_value: null, step: null } },
];

const control: ControlStatus = {
  mode: "simulation", state: "SIMULATION", estop: null, fault: null, require_operator_approval: true, automatic_control_enabled: false,
  allowed_modes: ["simulation", "monitoring", "manual", "supervised_auto"], live_control_blockers: [], active_proposal: null,
  active_command: null, verify: null, last_decisions: {}, history: [], cycle_count: 42, loop_interval_s: 2,
  rules: [{ rule_id: "r", measurement_key: "dissolved_oxygen", actuator_id: "perfusion_pump", enabled: true, use_prediction: false, basis: "DEMO" }],
  actuators: [{ actuator_id: "perfusion_pump", display_name: "Simulated perfusion pump", device_id: "d", type: "pump", model: "SIM",
    command_units: "uL/min", current_value: 20, simulated: true, enabled: true, hardware_verified: false, safe_state: 0,
    safe_state_verified: true, allowed_min: 0, allowed_max: 50, max_change_per_command: 5, timeout_s: 8, busy: false, limits_basis: "DEMO" }],
};

function measurement(key: string, name: string, value: number, unit: string): MeasurementSummary {
  return {
    measurement_key: key, display_name: name, unit, precision: 1, stale_after_seconds: 10, freshness: "fresh",
    latest: { sensor_id: "s", display_name: "s", enabled: true, model: "SIM", configured_source: "simulated", status: "fresh", value,
      quality: "ok", source: "simulated", ts: new Date().toISOString(), age_s: 1, detail: null },
    sources: ["simulated"],
    stats: { count: 10, mean: value, minimum: value - 1, maximum: value + 1, std: 0.4, latest: value, latest_age_s: 1, slope_per_min: 0,
      completeness: 1, missing_ratio: 0, trend: "stable", window_s: 300 },
    prediction: { model_id: "baseline", model_version: "1", value, horizon_s: 60, quality: 0.5, explanation: "", trained: false, validated: false },
    conditions: [], sensors: [], limits: { basis: "DEMO" },
    target: key === "dissolved_oxygen" ? { target: 60, tolerance: 4, basis: "DEMO" } : null,
  };
}

describe("simulator model", () => {
  it("colours measurements by kind", () => {
    expect(simColor("dissolved_oxygen").main).toBe("#0284C7");
    expect(simColor("flow_rate").main).toBe("#D97706");
    expect(simColor("ph").main).toBe("#7C3AED");
    expect(simColor("temperature").main).toBe("#E11D48");
    expect(simColor("unknown_thing", "", 1).main).toBe("#4F46E5");
  });
  it("groups the trace into an episode per proposal, chronological inside", () => {
    const eps = groupEpisodes(trace);
    expect(eps).toHaveLength(2);
    expect(eps[0].entries.map((e) => e.kind)).toEqual(["feedback", "awaiting_approval", "approval", "command", "ack", "verification"]);
    expect(episodeSummary(eps[0])).toEqual({ change: "Simulated perfusion pump 20.00 → 24.30 uL/min", status: "Response verified", tone: "success" });
    expect(eps[1].proposalId).toBeNull();
  });
  it("lists what the feedback sent", () => {
    const parts = inputParts(trace[5]);
    expect(parts[0]).toBe("Dissolved oxygen mean 55.7 % over 15s (15 readings)");
    expect(parts).toContain("target 60.0 ± 4 %");
    expect(parts).toContain("error −4.3 %");
    expect(parts.at(-1)).toBe("Simulated perfusion pump at 20.00 uL/min");
  });
  it("reports engine and conduit state from the control state", () => {
    expect(engineStatus(control, trace[6]).text).toBe("WITHIN TOLERANCE");
    expect(engineStatus({ ...control, state: "AWAITING_APPROVAL" }).text).toBe("AWAITING APPROVAL");
    expect(engineStatus({ ...control, state: "FAULT" }).tone).toBe("error");
    expect(forwardMode({ ...control, state: "ACTUATING" })).toBe("command");
    expect(forwardMode({ ...control, mode: "monitoring" })).toBe("open");
  });
  it("moves particles with the pump setting and stops them at zero", () => {
    expect(pumpSpeed(0, 0, 50)).toBe(0);
    expect(pumpSpeed(20, 0, 50)).toBeCloseTo(1);
    expect(pumpSpeed(50, 0, 50)).toBeCloseTo(2.5);
    expect(pumpSpeed(null, 0, 50)).toBe(0);
  });
  it("keeps particles on the drawn channels", () => {
    expect(channelPoint("upper", 0)).toEqual({ x: 156, y: 168 });
    expect(channelPoint("lower", 0.5).x).toBeGreaterThan(348);
    expect(forwardPoint(1)).toEqual({ x: 115, y: 232 });
  });
  it("builds the pump setpoint steps from acknowledged commands", () => {
    const start = Date.UTC(2026, 11, 18, 22, 0, 0), end = start + 600_000;
    const cmd = { acknowledged_at: new Date(start + 60_000).toISOString(), ack_status: "applied", applied_value: 24.3, value: 24.3,
      previous_value: 20, actuator_id: "perfusion_pump" } as Command;
    const s = setpointSeries([cmd], 24.3, start, end);
    expect(s.points.map((p) => p.v)).toEqual([20, 24.3, 24.3]);
    expect(s.changes).toHaveLength(1);
  });
});

describe("simulator components", () => {
  afterEach(() => vi.unstubAllGlobals());

  it("loop history shows the feedback, decision and every change step", () => {
    render(<LoopHistory entries={trace} />);
    expect(screen.getByText("Simulated perfusion pump 20.00 → 24.30 uL/min")).toBeInTheDocument();
    expect(screen.getByText("Response verified")).toBeInTheDocument();
    expect(screen.getAllByText(/Feedback sent:/)).toHaveLength(1);
    expect(screen.getByText(/Approved by local-dev/)).toBeInTheDocument();
    expect(screen.getByText("×5 cycles")).toBeInTheDocument();
    expect(screen.getByText("No change needed: within tolerance")).toBeInTheDocument();
  });

  it("chip stage shows pump value, engine status and the waiting loop", () => {
    const ms = [measurement("flow_rate", "Channel flow rate", 20, "uL/min"), measurement("dissolved_oxygen", "Dissolved oxygen", 55.7, "%")];
    render(<ChipStage measurements={ms} control={{ ...control, state: "AWAITING_APPROVAL" }} feedback={trace[5]} running />);
    expect(screen.getByTestId("pump-label")).toHaveTextContent("Pump · 20.00 uL/min");
    expect(screen.getByTestId("engine-status")).toHaveTextContent("AWAITING APPROVAL");
    expect(screen.getByTestId("forward-conduit")).toHaveAttribute("data-mode", "waiting");
    expect(screen.getByTestId("callout-decision")).toHaveTextContent("→ pump 20.00 → 24.30 uL/min");
  });

  it("simulator page renders from the API and sends scenarios to the regulated measurement", async () => {
    const ms = { dissolved_oxygen: measurement("dissolved_oxygen", "Dissolved oxygen", 55.7, "%"), ph: measurement("ph", "pH", 7.4, "pH") };
    const posted: [string, unknown][] = [];
    vi.stubGlobal("fetch", vi.fn(async (url: string, init?: RequestInit) => {
      const path = String(url).split("?")[0];
      if (init?.method === "POST") { posted.push([path, JSON.parse(String(init.body))]); return new Response("{}", { status: 200 }); }
      const routes: Record<string, unknown> = {
        "/api/v1/system/status": { control, devices: {}, data_sources: ["simulated"], demo_only: true, auth_enabled: false,
          server_time: new Date().toISOString(), profile_presets: [], simulation_disclaimer: "SIMULATED DATA" },
        "/api/v1/analytics/summary": { generated_at: null, measurements: ms, devices: {}, model_status: {} },
        "/api/v1/control/trace": { entries: trace, server_time: new Date().toISOString() },
        "/api/v1/telemetry/history": { readings: [] },
        "/api/v1/simulation/scenario": { scenario: "normal" },
        "/api/v1/control/commands": [],
        "/api/v1/alerts": [],
        "/api/v1/auth/me": { user_id: "u1", username: "tester", email: "t@example.org", role: "admin", must_change_password: false },
      };
      const body = routes[path];
      return new Response(JSON.stringify(body ?? { detail: "not mocked" }), { status: body === undefined ? 404 : 200 });
    }));
    render(<MemoryRouter initialEntries={["/simulator"]}><App /></MemoryRouter>);
    expect(await screen.findByText("Closed-loop simulator")).toBeInTheDocument();
    expect(await screen.findByTestId("simvar-dissolved_oxygen")).toHaveTextContent("In the closed loop");
    expect(await screen.findByTestId("chip-stage")).toBeInTheDocument();
    expect(screen.getByTestId("cycle-card")).toHaveTextContent("Feedback sent to the decision engine");
    await userEvent.click(screen.getByRole("button", { name: "Sudden spike" }));
    await waitFor(() => expect(posted).toContainEqual(["/api/v1/simulation/scenario",
      { scenario: "sudden_spike", target_measurement: "dissolved_oxygen" }]));
    await userEvent.click(screen.getByRole("switch", { name: "Operator approval" }));
    await waitFor(() => expect(posted).toContainEqual(["/api/v1/control/approval-mode", { require_operator_approval: false }]));
  });
});
