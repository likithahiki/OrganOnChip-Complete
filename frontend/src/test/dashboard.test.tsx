import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import App from "../App";
import { Badge, SourceBadge, StateBadge } from "../components/Badges";
import { EmergencyStopButton } from "../components/EmergencyStop";
import { ProposalCard } from "../pages/Control";
import { withGaps } from "../pages/Trends";
import type { Proposal, Reading } from "../types";

const status = {
  system: "Organ-on-Chip", version: "0.1.0", config_name: "demo", config_version_id: 1, demo_only: true,
  simulation_disclaimer: "SIMULATED DATA - NOT A BIOLOGICAL MEASUREMENT", data_sources: ["simulated"],
  database: { ok: true, backend: "sqlite", telemetry_rows: 10 }, auth_enabled: false,
  control: { mode: "simulation", state: "SIMULATION", estop: null, fault: null, require_operator_approval: true,
    automatic_control_enabled: false, allowed_modes: ["simulation"], live_control_blockers: [], active_proposal: null,
    active_command: null, verify: null, last_decisions: {}, actuators: [], history: [] },
  devices: { d: { device_id: "d", display_name: "Virtual ESP32", simulated: true, board: "SIM", connection_type: "simulated",
    status: "disconnected", last_seen_at: null, firmware_version: "x", clock_synced: true, reported_mode: null } },
  alerts: { warning: 2 }, analytics_generated_at: null, server_time: new Date().toISOString(),
};

function mockFetch(routes: Record<string, unknown>) {
  return vi.fn(async (url: string, init?: RequestInit) => {
    const path = String(url).split("?")[0];
    const body = routes[`${init?.method ?? "GET"} ${path}`] ?? routes[path];
    if (body === undefined) return new Response(JSON.stringify({ detail: "not mocked" }), { status: 404 });
    return new Response(JSON.stringify(body), { status: 200, headers: { "Content-Type": "application/json" } });
  });
}

describe("badges", () => {
  it("labels simulated data explicitly", () => {
    render(<SourceBadge source="simulated" />);
    expect(screen.getByText("SIMULATED")).toBeInTheDocument();
  });
  it("shows no data rather than a fake value", () => {
    render(<SourceBadge source={null} />);
    expect(screen.getByText("no data")).toBeInTheDocument();
  });
  it("uses red for disconnected and fault", () => {
    render(<><Badge value="disconnected" /><StateBadge state="FAULT" /></>);
    expect(screen.getByText("disconnected")).toHaveClass("red");
    expect(screen.getByText("Fault")).toHaveClass("red");
  });
});

describe("trend gaps", () => {
  it("breaks the line on gaps and invalid readings", () => {
    const r = (s: number, valid = true): Reading => ({ id: s, sensor_id: "a", measurement_key: "m", value: 1, unit: "u",
      ts: new Date(1_700_000_000_000 + s * 1000).toISOString(), quality: valid ? "ok" : "invalid", valid, source: "simulated",
      timestamp_status: "synced" });
    const pts = withGaps([r(0), r(1), r(100), r(101, false)], 10);
    expect(pts).toHaveLength(5);
    expect(pts[2].value).toBeNull();
    expect(pts[4].value).toBeNull();
  });
});

describe("control", () => {
  it("proposal card shows reason and approve/reject", async () => {
    const onApprove = vi.fn();
    const p: Proposal = { id: "p1", rule_id: "r", measurement_key: "do", actuator_id: "pump", current_value: 20, proposed_value: 25,
      reason: "DO is below target", expected_effect: "DO rises", uncertainty: "demo", evidence: {}, rule_or_model_version: "rule:r",
      mode: "simulation", status: "awaiting_approval", created_at: new Date().toISOString(), expires_at: null, decided_by: null,
      decided_at: null, decision_note: null };
    render(<ProposalCard p={p} onApprove={onApprove} onReject={() => {}} />);
    expect(screen.getByText("DO is below target")).toBeInTheDocument();
    await userEvent.click(screen.getByText("Approve and send"));
    expect(onApprove).toHaveBeenCalled();
  });

  describe("emergency stop", () => {
    let fetchMock: ReturnType<typeof mockFetch>;
    beforeEach(() => {
      fetchMock = mockFetch({ "POST /api/v1/control/emergency-stop": { safe_state_commands: [] } });
      vi.stubGlobal("fetch", fetchMock);
      vi.spyOn(window, "confirm").mockReturnValue(true);
    });
    afterEach(() => vi.unstubAllGlobals());
    it("posts to the emergency-stop endpoint after confirmation", async () => {
      const done = vi.fn();
      render(<EmergencyStopButton active={false} onDone={done} />);
      await userEvent.click(screen.getByLabelText("Emergency stop"));
      await waitFor(() => expect(done).toHaveBeenCalled());
      expect(fetchMock.mock.calls[0][0]).toBe("/api/v1/control/emergency-stop");
    });
  });
});

describe("app shell", () => {
  afterEach(() => vi.unstubAllGlobals());
  it("shows the simulation banner and disconnected device from API data", async () => {
    vi.stubGlobal("fetch", mockFetch({
      "/api/v1/auth/me": { user_id: "u1", username: "tester", email: "t@example.org", role: "admin", must_change_password: false },
      "/api/v1/system/status": status,
      "/api/v1/alerts": [],
      "/api/v1/analytics/summary": { generated_at: null, measurements: {}, devices: {}, model_status: {} },
    }));
    render(<MemoryRouter><App /></MemoryRouter>);
    expect(await screen.findByTestId("sim-banner")).toHaveTextContent("SIMULATED");
    expect(await screen.findByText(/Virtual ESP32 · disconnected/)).toBeInTheDocument();
    expect(screen.getByRole("status", { name: /Virtual ESP32 disconnected/ }).querySelector(".dot")).toHaveClass("error");
  });
  it("shows an error state when the backend is down", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => { throw new Error("connection refused"); }));
    render(<MemoryRouter><App /></MemoryRouter>);
    expect(await screen.findAllByRole("alert")).not.toHaveLength(0);
  });
});
