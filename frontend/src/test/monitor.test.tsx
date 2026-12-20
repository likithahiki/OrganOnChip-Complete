import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { ProfilePills } from "../App";
import { bucketSeries, chartRange, loopChip, minSpanFor, targetStep, vitalView } from "../monitor/status";
import { LoopToggle, TargetsCard, VitalCard } from "../pages/Monitor";
import type { AnalyticsSummary, ControlStatus, MeasurementSummary, SystemStatus } from "../types";

function measurement(over: Partial<MeasurementSummary> = {}): MeasurementSummary {
  return {
    measurement_key: "dissolved_oxygen", display_name: "Dissolved oxygen", unit: "%", precision: 1, stale_after_seconds: 10,
    freshness: "fresh",
    latest: { sensor_id: "s", display_name: "s", enabled: true, model: "SIM", configured_source: "simulated", status: "fresh",
      value: 58.24, quality: "ok", source: "simulated", ts: new Date().toISOString(), age_s: 1, detail: null },
    sources: ["simulated"],
    stats: { count: 10, mean: 58, minimum: 57, maximum: 59, std: 0.5, latest: 58.24, latest_age_s: 1, slope_per_min: -1,
      completeness: 1, missing_ratio: 0, trend: "falling", window_s: 300 },
    prediction: { model_id: "baseline", model_version: "1", value: 57, horizon_s: 60, quality: 0.5, explanation: "", trained: false, validated: false },
    conditions: [], sensors: [], limits: { basis: "DEMO" },
    target: { target: 60, tolerance: 4, basis: "DEMO PLACEHOLDER" },
    ...over,
  };
}

const control: ControlStatus = {
  mode: "simulation", state: "SIMULATION", estop: null, fault: null, require_operator_approval: true,
  automatic_control_enabled: false, allowed_modes: ["simulation", "monitoring", "manual", "supervised_auto"],
  live_control_blockers: [], active_proposal: null, active_command: null, verify: null, last_decisions: {},
  actuators: [{ actuator_id: "perfusion_pump", display_name: "Simulated perfusion pump", device_id: "d", type: "pump", model: "SIM",
    command_units: "uL/min", current_value: 20, simulated: true, enabled: true, hardware_verified: false, safe_state: 0,
    safe_state_verified: true, allowed_min: 0, allowed_max: 50, max_change_per_command: 5, timeout_s: 8, busy: false, limits_basis: "DEMO" }],
  history: [], cycle_count: 12, loop_interval_s: 2,
  rules: [{ rule_id: "r", measurement_key: "dissolved_oxygen", actuator_id: "perfusion_pump", enabled: true, use_prediction: false, basis: "DEMO" }],
};

const system = {
  control, devices: {}, data_sources: ["simulated"], demo_only: true,
  profile: { profile_id: "a", name: "Demo A (placeholder)", demo_only: true },
  profile_presets: [{ profile_id: "a", name: "Demo A (placeholder)", demo_only: true }, { profile_id: "b", name: "Demo B (placeholder)", demo_only: true }],
} as unknown as SystemStatus;

function okFetch() {
  return vi.fn(async () => new Response(JSON.stringify({ applied: true }), { status: 200, headers: { "Content-Type": "application/json" } }));
}

describe("status helpers", () => {
  it("reports below target from the measured value and target", () => {
    const v = vitalView(measurement(), true);
    expect(v.valueText).toBe("58.2 %");
    expect(v.status).toBe("Within target");
    expect(vitalView(measurement({ latest: { ...measurement().latest!, value: 55 } }), true).status).toBe("Below target");
  });
  it("never shows a value when there is no data", () => {
    const v = vitalView(measurement({ latest: null, freshness: "no_data" }), false);
    expect(v.valueText).toBe("—");
    expect(v.status).toBe("No data");
  });
  it("says when no target is configured instead of inventing one", () => {
    const v = vitalView(measurement({ target: null }), false);
    expect(v.targetText).toBe("No target set");
    expect(v.status).toBe("Falling");
  });
  it("uses configured warning limits when there is no target", () => {
    const m = measurement({ target: null, limits: { warning_low: 36, warning_high: 38, basis: "DEMO" },
      latest: { ...measurement().latest!, value: 37 } });
    expect(vitalView(m, false).targetText).toBe("Limits 36.0–38.0 %");
    expect(vitalView(m, false).status).toBe("Within limits");
  });
  it("does not magnify sensor noise in the trend chart", () => {
    const r = chartRange([20.0, 20.05, 19.95], [], minSpanFor({ precision: 2, target: null, stats: { mean: 20 } }));
    expect(r![1] - r![0]).toBeGreaterThan(1);
  });
  it("buckets readings and leaves gaps empty", () => {
    const t0 = 1_700_000_000_000;
    const r = (s: number, value: number | null, valid = true) => ({ ts: new Date(t0 + s * 1000).toISOString(), value, valid });
    const out = bucketSeries([r(1, 1), r(2, 3), r(50, 9), r(55, 100, false)], t0, t0 + 60_000, 6);
    expect(out[0]).toBe(2);
    expect(out[1]).toBeNull();
    expect(out[5]).toBe(9);
  });
  it("chooses sensible stepper steps", () => {
    expect(targetStep(4, 1)).toBe(1);
    expect(targetStep(0.5, 2)).toBe(0.2);
  });
  it("labels the loop honestly", () => {
    expect(loopChip(control).text).toBe("Closed loop active (simulated)");
    expect(loopChip({ ...control, state: "AWAITING_APPROVAL" }).text).toBe("Awaiting approval");
    expect(loopChip({ ...control, mode: "manual" }).text).toBe("Manual control");
  });
});

describe("monitor components", () => {
  let fetchMock: ReturnType<typeof okFetch>;
  beforeEach(() => {
    fetchMock = okFetch();
    vi.stubGlobal("fetch", fetchMock);
    vi.spyOn(window, "confirm").mockReturnValue(true);
  });
  afterEach(() => vi.unstubAllGlobals());

  it("vital card shows value, target band and SIMULATED source", () => {
    render(<VitalCard m={measurement()} regulated />);
    expect(screen.getByLabelText("58.2 %")).toHaveTextContent("58.2 %");
    expect(screen.getByText("Target 56.0–64.0 %")).toBeInTheDocument();
    expect(screen.getByText(/SIMULATED/)).toBeInTheDocument();
    expect(screen.getByText("Rule-regulated")).toBeInTheDocument();
  });

  it("loop toggle switches to manual mode via the API", async () => {
    const done = vi.fn();
    render(<LoopToggle c={control} onDone={done} />);
    const sw = screen.getByRole("switch", { name: "Closed-loop regulation" });
    expect(sw).toHaveAttribute("aria-checked", "true");
    expect(screen.getByText(/needs operator approval/)).toBeInTheDocument();
    await userEvent.click(sw);
    await waitFor(() => expect(done).toHaveBeenCalled());
    const [url, init] = fetchMock.mock.calls[0] as unknown as [string, RequestInit];
    expect(url).toBe("/api/v1/control/mode");
    expect(JSON.parse(init.body as string)).toEqual({ mode: "manual" });
  });

  it("loop toggle is locked during an emergency stop", () => {
    render(<LoopToggle c={{ ...control, estop: { reason: "x", by: "y", at: "z" } }} onDone={() => {}} />);
    expect(screen.getByRole("switch")).toBeDisabled();
  });

  it("targets card sends target and setpoint changes through the backend", async () => {
    const a = { measurements: { dissolved_oxygen: measurement() } } as unknown as AnalyticsSummary;
    render(<TargetsCard s={system} a={a} onDone={() => {}} />);
    const apply = screen.getByRole("button", { name: "Apply changes" });
    expect(apply).toBeDisabled();
    await userEvent.click(screen.getByTestId("target-dissolved_oxygen-inc"));
    expect(screen.getByTestId("target-dissolved_oxygen-val")).toHaveTextContent("61.0 %");
    await userEvent.click(screen.getByTestId("setpoint-perfusion_pump-inc"));
    await userEvent.click(apply);
    await waitFor(() => expect(fetchMock).toHaveBeenCalledTimes(2));
    const calls = fetchMock.mock.calls as unknown as [string, RequestInit][];
    expect(calls[0][0]).toBe("/api/v1/config/targets");
    expect(JSON.parse(calls[0][1].body as string).targets).toEqual({ dissolved_oxygen: { target: 61 } });
    expect(calls[1][0]).toBe("/api/v1/control/proposals");
    expect(JSON.parse(calls[1][1].body as string)).toMatchObject({ actuator_id: "perfusion_pump", value: 21 });
  });

  it("setpoint stepper cannot leave the configured range", async () => {
    const s = { ...system, control: { ...control, actuators: [{ ...control.actuators[0], current_value: 50 }] } } as SystemStatus;
    render(<TargetsCard s={s} a={{ measurements: {} } as unknown as AnalyticsSummary} onDone={() => {}} />);
    await userEvent.click(screen.getByTestId("setpoint-perfusion_pump-inc"));
    expect(screen.getByTestId("setpoint-perfusion_pump-val")).toHaveTextContent("50.00");
  });

  it("profile pills switch the active profile", async () => {
    const done = vi.fn();
    render(<ProfilePills s={system} onDone={done} />);
    expect(screen.getByRole("button", { name: "Demo A (placeholder)" })).toHaveAttribute("aria-pressed", "true");
    await userEvent.click(screen.getByRole("button", { name: "Demo B (placeholder)" }));
    await waitFor(() => expect(done).toHaveBeenCalled());
    const [url, init] = fetchMock.mock.calls[0] as unknown as [string, RequestInit];
    expect(url).toBe("/api/v1/config/profile");
    expect(JSON.parse(init.body as string)).toEqual({ profile_id: "b" });
  });
});
