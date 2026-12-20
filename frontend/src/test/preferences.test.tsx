// Language preference sync after sign-in (Requirement 7.3) and CSRF recovery from /auth/me.
import { render, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, describe, expect, it, vi } from "vitest";
import App from "../App";
import { I18nProvider } from "../i18n";
import { getCsrfToken, setCsrfToken } from "../services/api";

const status = {
  system: "Organ-on-Chip", version: "0.1.0", config_name: "demo", config_version_id: 1, demo_only: true,
  simulation_disclaimer: "SIMULATED", data_sources: ["simulated"],
  database: { ok: true, backend: "sqlite", telemetry_rows: 0 }, auth_enabled: true,
  control: { mode: "simulation", state: "SIMULATION", estop: null, fault: null, require_operator_approval: true,
    automatic_control_enabled: false, allowed_modes: ["simulation"], live_control_blockers: [], active_proposal: null,
    active_command: null, verify: null, last_decisions: {}, actuators: [], history: [] },
  devices: {}, alerts: {}, analytics_generated_at: null, server_time: new Date().toISOString(),
};

const me = { user_id: "u1", username: "tester", email: "t@example.org", role: "admin", must_change_password: false,
  csrf_token: "csrf-from-me" };

function mockBackend(storedLanguage: string | null) {
  const puts: unknown[] = [];
  const fetchMock = vi.fn(async (url: string, init?: RequestInit) => {
    const path = String(url).split("?")[0];
    const method = init?.method ?? "GET";
    let body: unknown;
    if (path === "/api/v1/auth/me") body = me;
    else if (path === "/api/v1/auth/preferences" && method === "GET") body = { language: storedLanguage };
    else if (path === "/api/v1/auth/preferences" && method === "PUT") {
      puts.push({ body: JSON.parse(String(init?.body)), headers: init?.headers });
      body = JSON.parse(String(init?.body));
    } else if (path === "/api/v1/system/status") body = status;
    if (body === undefined) return new Response(JSON.stringify({ detail: "not mocked" }), { status: 404 });
    return new Response(JSON.stringify(body), { status: 200, headers: { "Content-Type": "application/json" } });
  });
  vi.stubGlobal("fetch", fetchMock);
  return puts;
}

function renderApp() {
  return render(<I18nProvider><MemoryRouter><App /></MemoryRouter></I18nProvider>);
}

describe("language preference after sign-in", () => {
  afterEach(() => {
    vi.unstubAllGlobals();
    window.localStorage.clear();
    setCsrfToken(null);
  });

  it("applies the stored language over the login-screen choice and keeps the CSRF token from /me", async () => {
    window.localStorage.setItem("ooc.language", "en");
    const puts = mockBackend("te");
    renderApp();
    await waitFor(() => expect(document.documentElement.lang).toBe("te"));
    expect(getCsrfToken()).toBe("csrf-from-me");
    expect(puts).toHaveLength(0);
  });

  it("saves the login-screen language when the user has no stored preference", async () => {
    window.localStorage.setItem("ooc.language", "hi");
    const puts = mockBackend(null);
    renderApp();
    await waitFor(() => expect(puts).toHaveLength(1));
    expect(puts[0]).toMatchObject({ body: { language: "hi" }, headers: { "X-CSRF-Token": "csrf-from-me" } });
    expect(document.documentElement.lang).toBe("hi");
  });
});
