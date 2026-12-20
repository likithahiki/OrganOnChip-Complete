import { useEffect, useMemo, useRef } from "react";
import type { ControlStatus, MeasurementSummary, TraceEntry } from "../types";
import {
  FORWARD_PATH, LOOP, channelFor, channelPoint, decisionText, engineStatus, forwardMode, forwardPoint, num,
  pumpSpeed, returnPoint, signed, simColor, type ChannelKind, type ForwardMode,
} from "./model";
import { cancelRaf, raf } from "./raf";

const TONE: Record<string, string> = { success: LOOP.command, warning: LOOP.warning, error: LOOP.error, neutral: "#64748B" };

const FORWARD_LABEL: Record<ForwardMode, string> = {
  idle: "Closed loop: feedback evaluated, no pump change needed",
  waiting: "Closed loop: change proposed, waiting for operator approval",
  command: "Closed loop: command travelling to the pump",
  verifying: "Closed loop: pump changed, verifying with the next readings",
  open: "Open loop: rules paused (monitoring / manual mode)",
  fault: "Loop stopped: FAULT / emergency stop",
};

interface Particle { kind: ChannelKind; color: string; r: number; t: number }

export function ChipStage({ measurements, control, feedback, lastCommand, running }: {
  measurements: MeasurementSummary[]; control: ControlStatus; feedback?: TraceEntry; lastCommand?: TraceEntry; running: boolean;
}) {
  const pump = control.actuators[0];
  const mode = forwardMode(control);
  const engine = engineStatus(control, feedback);
  const speed = pumpSpeed(pump?.current_value, pump?.allowed_min ?? null, pump?.allowed_max ?? null);
  const fresh = measurements.some((m) => m.freshness === "fresh");
  const colors = measurements.map((m, i) => simColor(m.measurement_key, m.display_name, i));
  const keySig = measurements.map((m) => m.measurement_key).join("|");

  const particles = useMemo<Particle[]>(() => {
    const out: Particle[] = [];
    measurements.slice(0, 6).forEach((m, i) => {
      const kind = channelFor(m.measurement_key, i);
      const n = kind === "main" ? 6 : 5;
      for (let k = 0; k < n; k++) out.push({ kind, color: colors[i].main, r: kind === "main" ? 5 : 4, t: k / n + i * 0.07 });
    });
    return out;
  }, [keySig]); // eslint-disable-line react-hooks/exhaustive-deps
  const returnPackets = useMemo(() => Array.from({ length: 6 }, (_, k) => ({
    color: colors.length ? colors[k % colors.length].main : LOOP.engine, t: k / 6 })), [keySig]); // eslint-disable-line
  const forwardPackets = useMemo(() => Array.from({ length: 5 }, (_, k) => ({ t: k / 5 })), []);

  const partRefs = useRef<(SVGCircleElement | null)[]>([]);
  const retRefs = useRef<(SVGCircleElement | null)[]>([]);
  const fwdRefs = useRef<(SVGCircleElement | null)[]>([]);
  const burstRef = useRef<SVGGElement | null>(null);
  const burstText = useRef<SVGTextElement | null>(null);
  const live = useRef({ running, speed, mode, fresh, burstStart: 0, burstLabel: "" });
  live.current.running = running;
  live.current.speed = speed;
  live.current.mode = mode;
  live.current.fresh = fresh;

  // A new command in the trace starts a "change" packet travelling from the decision engine to the pump.
  const seenCommand = useRef<number | null>(null);
  useEffect(() => {
    if (!lastCommand || lastCommand.id === seenCommand.current) return;
    const first = seenCommand.current === null;
    seenCommand.current = lastCommand.id;
    const age = Date.now() - new Date(lastCommand.at).getTime();
    if (first && age > 10_000) return;
    const delta = (lastCommand.value ?? 0) - (lastCommand.previous_value ?? 0);
    live.current.burstStart = performance.now();
    live.current.burstLabel = lastCommand.command_type === "safe_state" ? "SAFE STATE"
      : `${signed(delta, 2)} ${lastCommand.units ?? ""}`;
  }, [lastCommand]);

  useEffect(() => {
    let id = 0;
    let last = performance.now();
    const frame = (now: number) => {
      const dt = Math.min(0.1, Math.max(0, (now - last) / 1000));
      last = now;
      const L = live.current;
      if (L.running) {
        particles.forEach((p, i) => {
          p.t = (p.t + dt * 0.12 * L.speed) % 1;
          const el = partRefs.current[i];
          if (el) {
            const pt = channelPoint(p.kind, p.t);
            el.setAttribute("cx", pt.x.toFixed(1));
            el.setAttribute("cy", pt.y.toFixed(1));
          }
        });
        returnPackets.forEach((p, i) => {
          p.t = (p.t + dt * 0.45) % 1;
          const el = retRefs.current[i];
          if (el) {
            const pt = returnPoint(p.t);
            el.setAttribute("cy", pt.y.toFixed(1));
            el.setAttribute("opacity", L.fresh ? (L.mode === "open" || L.mode === "fault" ? "0.35" : "1") : "0");
          }
        });
        forwardPackets.forEach((p, i) => {
          p.t = (p.t + dt * 0.35) % 1;
          const el = fwdRefs.current[i];
          if (el) {
            const pt = forwardPoint(p.t);
            el.setAttribute("cx", pt.x.toFixed(1));
            el.setAttribute("cy", pt.y.toFixed(1));
            el.setAttribute("opacity", L.mode === "command" ? "1" : "0");
          }
        });
        const g = burstRef.current;
        if (g) {
          const k = L.burstStart ? (now - L.burstStart) / 2600 : 2;
          if (k >= 0 && k < 1) {
            const pt = forwardPoint(k);
            g.setAttribute("transform", `translate(${pt.x.toFixed(1)} ${pt.y.toFixed(1)})`);
            g.setAttribute("opacity", "1");
            if (burstText.current && burstText.current.textContent !== L.burstLabel) burstText.current.textContent = L.burstLabel;
          } else {
            g.setAttribute("opacity", "0");
          }
        }
      }
      id = raf(frame);
    };
    id = raf(frame);
    return () => cancelRaf(id);
  }, [particles, returnPackets, forwardPackets]);

  const tempM = measurements.find((m) => /temp/i.test(m.measurement_key));
  const flowM = measurements.find((m) => /flow/i.test(m.measurement_key));
  const fbIn = feedback?.inputs;
  const [decision] = decisionText(feedback?.output?.code);
  const forwardColor = mode === "fault" ? LOOP.error : mode === "waiting" ? LOOP.warning : mode === "open" ? LOOP.idle
    : mode === "command" || mode === "verifying" ? LOOP.command : LOOP.engine;
  const led = mode === "fault" ? LOOP.error : speed === 0 ? LOOP.idle : mode === "waiting" ? LOOP.warning : "#10B981";
  const latestVal = (m?: MeasurementSummary) => (m?.latest && m.freshness !== "no_data" ? num(m.latest.value, m.precision) : "—");

  return (
    <svg viewBox="0 0 920 340" className="sim-svg" role="img" data-testid="chip-stage"
      aria-label={`Animated organ-on-chip: pump at ${num(pump?.current_value, 2)} ${pump?.command_units ?? ""}, decision engine status ${engine.text}`}>
      <defs>
        <linearGradient id="sMetal" x1="0%" y1="0%" x2="100%" y2="0%">
          <stop offset="0%" stopColor="#94A3B8" /><stop offset="35%" stopColor="#F1F5F9" /><stop offset="70%" stopColor="#CBD5E1" /><stop offset="100%" stopColor="#64748B" />
        </linearGradient>
        <linearGradient id="sTower" x1="0%" y1="0%" x2="100%" y2="0%">
          <stop offset="0%" stopColor="#BAE6FD" stopOpacity="0.55" /><stop offset="40%" stopColor="#FFFFFF" stopOpacity="0.75" /><stop offset="100%" stopColor="#7DD3FC" stopOpacity="0.6" />
        </linearGradient>
        <linearGradient id="sHeatTop" x1="0%" y1="0%" x2="100%" y2="0%">
          <stop offset="0%" stopColor="#CBD5E1" /><stop offset="50%" stopColor="#E2E8F0" /><stop offset="100%" stopColor="#94A3B8" />
        </linearGradient>
        <linearGradient id="sHeatFront" x1="0%" y1="0%" x2="0%" y2="100%"><stop offset="0%" stopColor="#64748B" /><stop offset="100%" stopColor="#475569" /></linearGradient>
        <linearGradient id="sPumpTop" x1="0%" y1="0%" x2="100%" y2="100%"><stop offset="0%" stopColor="#94A3B8" /><stop offset="100%" stopColor="#64748B" /></linearGradient>
        <linearGradient id="sPumpFront" x1="0%" y1="0%" x2="0%" y2="100%"><stop offset="0%" stopColor="#64748B" /><stop offset="100%" stopColor="#475569" /></linearGradient>
        <linearGradient id="sPumpSide" x1="0%" y1="0%" x2="0%" y2="100%"><stop offset="0%" stopColor="#475569" /><stop offset="100%" stopColor="#334155" /></linearGradient>
        <linearGradient id="sGlass" x1="0%" y1="0%" x2="100%" y2="100%">
          <stop offset="0%" stopColor="#FFFFFF" stopOpacity="0.72" /><stop offset="50%" stopColor="#E0F2FE" stopOpacity="0.38" /><stop offset="100%" stopColor="#BAE6FD" stopOpacity="0.48" />
        </linearGradient>
        <radialGradient id="sCell" cx="35%" cy="30%" r="65%"><stop offset="0%" stopColor="#FFFFFF" /><stop offset="45%" stopColor="#FCA5A5" /><stop offset="100%" stopColor="#DC2626" /></radialGradient>
        <linearGradient id="sAiTop" x1="0%" y1="0%" x2="100%" y2="100%"><stop offset="0%" stopColor="#2D6A4F" /><stop offset="100%" stopColor="#0F5238" /></linearGradient>
        <linearGradient id="sAiFront" x1="0%" y1="0%" x2="0%" y2="100%"><stop offset="0%" stopColor="#0E5138" /><stop offset="100%" stopColor="#003824" /></linearGradient>
      </defs>

      {/* floor shadows */}
      <ellipse cx="115" cy="240" rx="68" ry="16" fill="#1B1C1A" opacity="0.10" />
      <ellipse cx="475" cy="245" rx="210" ry="24" fill="#1B1C1A" opacity="0.10" />
      <ellipse cx="785" cy="200" rx="48" ry="12" fill="#1B1C1A" opacity="0.08" />

      {/* feedback conduit: outlet sensors -> decision engine (return) and engine -> pump (forward) */}
      <path d="M 625 182 L 625 262" fill="none" stroke="#BFC9C1" strokeWidth="6" strokeLinecap="round" />
      <path d="M 625 182 L 625 262" fill="none" stroke={LOOP.engine} strokeWidth="2" strokeDasharray="5 5" strokeLinecap="round" opacity="0.7" />
      <path d={FORWARD_PATH} fill="none" stroke="#BFC9C1" strokeWidth="6" strokeLinecap="round" strokeLinejoin="round" />
      <path d={FORWARD_PATH} fill="none" stroke={forwardColor} strokeWidth={mode === "command" ? 3.5 : 2.5}
        strokeDasharray={mode === "open" ? "2 7" : "7 5"} strokeLinecap="round" strokeLinejoin="round"
        className={mode === "command" || mode === "waiting" ? "sim-dash-flow" : undefined} data-testid="forward-conduit" data-mode={mode} />
      <text x="634" y="238" fill={LOOP.engine} fontSize="10" fontWeight="600" fontFamily="Public Sans, sans-serif">feedback ↓</text>

      {/* pump */}
      <rect x="26" y="182" width="38" height="8" rx="2" fill="#64748B" />
      <polygon points="56,162 114,142 162,154 104,174" fill="url(#sPumpTop)" stroke="#334155" />
      <polygon points="56,162 104,174 104,228 56,216" fill="url(#sPumpFront)" stroke="#334155" />
      <polygon points="104,174 162,154 162,208 104,228" fill="url(#sPumpSide)" stroke="#334155" />
      <circle cx="80" cy="192" r="5" fill={led} className={mode === "command" ? "sim-blink" : undefined} />
      <rect x="40" y="112" width="140" height="24" rx="6" fill="#1E293B" />
      <text x="110" y="128" textAnchor="middle" fill="#FFFFFF" fontSize="11" fontWeight="600" fontFamily="Public Sans, sans-serif" data-testid="pump-label">
        {pump ? `Pump · ${num(pump.current_value, 2)} ${pump.command_units}` : "Pump · not configured"}
      </text>
      {pump?.simulated && <text x="110" y="250" textAnchor="middle" fill="#4F4596" fontSize="9" fontWeight="700" fontFamily="Public Sans, sans-serif">SIMULATED PUMP</text>}

      {/* inlet tubes */}
      {["M 156 168 C 215 168, 245 128, 304 126", "M 156 202 C 215 205, 250 175, 326 154"].map((d) => (
        <g key={d}>
          <path d={d} fill="none" stroke="#7DD3FC" strokeWidth="18" strokeLinecap="round" opacity="0.32" />
          <path d={d} fill="none" stroke="#E0F2FE" strokeWidth="12" strokeLinecap="round" opacity="0.85" />
        </g>
      ))}

      {/* heater plate */}
      <polygon points="282,216 618,176 660,192 324,234" fill="url(#sHeatTop)" stroke="#64748B" />
      <polygon points="282,216 324,234 324,244 282,226" fill="#475569" />
      <polygon points="324,234 660,192 660,202 324,244" fill="url(#sHeatFront)" />
      <ellipse cx="328" cy="222" rx="34" ry="12" fill="#CBD5E1" stroke="#64748B" />
      <ellipse cx="626" cy="186" rx="32" ry="11" fill="#CBD5E1" stroke="#64748B" />
      <rect x="404" y="232" width="152" height="22" rx="6" fill="#1E293B" />
      <text x="480" y="247" textAnchor="middle" fill="#FFFFFF" fontSize="11" fontWeight="600" fontFamily="Public Sans, sans-serif">
        {tempM ? `Chamber · ${latestVal(tempM)} ${tempM.unit}` : "Heater plate"}
      </text>

      {/* back towers */}
      <rect x="292" y="102" width="24" height="104" rx="4" fill="url(#sTower)" stroke="#94A3B8" />
      <ellipse cx="304" cy="102" rx="14" ry="6" fill="url(#sMetal)" stroke="#475569" />
      <rect x="588" y="80" width="22" height="96" rx="4" fill="url(#sTower)" stroke="#94A3B8" />
      <ellipse cx="599" cy="80" rx="13" ry="5.5" fill="url(#sMetal)" stroke="#475569" />

      {/* glass chip with tissue channel */}
      <polygon points="314,132 598,100 598,162 314,196" fill="url(#sGlass)" stroke="#94A3B8" />
      <polygon points="338,176 588,146 604,154 354,184" fill="#FCA5A5" fillOpacity="0.72" stroke="#EF4444" />
      <polygon points="338,165 588,135 604,143 354,173" fill="#FFFFFF" fillOpacity="0.65" stroke="#CBD5E1" />
      {[[385, 176], [425, 171], [470, 166], [515, 161], [555, 156]].map(([cx, cy], i) => (
        <circle key={i} cx={cx} cy={cy} r={5} fill="url(#sCell)" className="sim-cell" style={{ animationDelay: `${i * 0.4}s` }} />
      ))}

      {/* fluid particles (speed follows the pump setting) */}
      <g>{particles.map((p, i) => <circle key={i} ref={(el) => { partRefs.current[i] = el; }} r={p.r} fill={p.color} opacity="0.9" />)}</g>

      <polygon points="314,132 344,144 628,112 598,100" fill="#FFFFFF" fillOpacity="0.45" stroke="#64748B" strokeWidth="1.2" />
      <polygon points="344,144 628,112 628,174 344,208" fill="url(#sGlass)" stroke="#64748B" strokeWidth="1.2" />

      {/* front towers + labels */}
      <rect x="312" y="114" width="28" height="106" rx="4" fill="url(#sTower)" stroke="#64748B" />
      <ellipse cx="326" cy="114" rx="16" ry="7" fill="url(#sMetal)" stroke="#475569" />
      <rect x="300" y="82" width="52" height="20" rx="5" fill="#0F172A" />
      <text x="326" y="96" textAnchor="middle" fill="#5EEAD4" fontSize="10" fontWeight="700" fontFamily="Public Sans, sans-serif">INLET</text>
      <rect x="612" y="90" width="28" height="96" rx="4" fill="url(#sTower)" stroke="#64748B" />
      <ellipse cx="626" cy="90" rx="16" ry="7" fill="url(#sMetal)" stroke="#475569" />
      <rect x="597" y="58" width="58" height="20" rx="5" fill="#0F172A" />
      <text x="626" y="72" textAnchor="middle" fill="#5EEAD4" fontSize="10" fontWeight="700" fontFamily="Public Sans, sans-serif">OUTLET</text>

      {/* outlet tubes + collector */}
      {["M 638 118 C 682 118, 705 112, 748 118", "M 638 154 C 688 162, 718 168, 766 154"].map((d) => (
        <g key={d}>
          <path d={d} fill="none" stroke="#7DD3FC" strokeWidth="16" strokeLinecap="round" opacity="0.32" />
          <path d={d} fill="none" stroke="#E0F2FE" strokeWidth="10" strokeLinecap="round" opacity="0.85" />
        </g>
      ))}
      <polygon points="750,116 792,102 826,112 784,126" fill="#FFFFFF" fillOpacity="0.45" stroke="#64748B" strokeWidth="1.2" />
      <polygon points="750,116 784,126 784,166 750,156" fill="#E0F2FE" fillOpacity="0.35" stroke="#64748B" strokeWidth="1.2" />
      <polygon points="784,126 826,112 826,152 784,166" fill="#BAE6FD" fillOpacity="0.28" stroke="#64748B" strokeWidth="1.2" />
      <rect x="742" y="74" width="92" height="22" rx="6" fill="#1E293B" />
      <text x="788" y="89" textAnchor="middle" fill="#FFFFFF" fontSize="11" fontWeight="600" fontFamily="Public Sans, sans-serif">Outlet collector</text>
      {flowM && <text x="788" y="186" textAnchor="middle" fill="#404943" fontSize="10.5" fontFamily="Space Mono, monospace">
        flow {latestVal(flowM)} {flowM.unit}</text>}

      {/* feedback packets */}
      <g>{returnPackets.map((p, i) => <circle key={i} ref={(el) => { retRefs.current[i] = el; }} cx="625" cy="182" r="4.5" fill={p.color} stroke="#FFFFFF" strokeWidth="1" opacity="0" />)}</g>
      <g>{forwardPackets.map((_, i) => <circle key={i} ref={(el) => { fwdRefs.current[i] = el; }} cx="600" cy="288" r="5" fill={LOOP.command} stroke="#FFFFFF" strokeWidth="1.2" opacity="0" />)}</g>

      {/* decision engine */}
      <ellipse cx="625" cy="292" rx="78" ry="26" fill={TONE[engine.tone]} opacity="0.18"
        className={engine.tone === "warning" || engine.tone === "error" || mode === "command" ? "sim-glow" : undefined} />
      <polygon points="562,276 625,254 688,276 625,298" fill="url(#sAiTop)" stroke="#003824" />
      <polygon points="562,276 625,298 625,322 562,300" fill="url(#sAiFront)" stroke="#003824" />
      <polygon points="625,298 688,276 688,300 625,322" fill="#081C15" stroke="#003824" />
      <text x="625" y="276" textAnchor="middle" fill="#FFFFFF" fontSize="10.5" fontWeight="600" fontFamily="Sora, sans-serif">Decision engine</text>
      <text x="625" y="289" textAnchor="middle" fill={engine.tone === "success" ? "#A8E7C5" : engine.tone === "warning" ? "#FCD34D" : engine.tone === "error" ? "#FCA5A5" : "#CBD5E1"}
        fontSize="8" fontFamily="Space Mono, monospace" data-testid="engine-status">{engine.text}</text>
      <text x="625" y="335" textAnchor="middle" fill="#404943" fontSize="9" fontFamily="Public Sans, sans-serif">rules + baseline forecast (not a trained model)</text>

      {/* what the feedback carried in, and what came out */}
      <g transform="translate(710 214)">
        <rect width="204" height="78" rx="8" fill="#FFFFFF" stroke="#BFC9C1" />
        <text x="10" y="16" fill={LOOP.engine} fontSize="9" fontWeight="700" fontFamily="Public Sans, sans-serif">FEEDBACK → DECISION ENGINE</text>
        {fbIn ? (<>
          <text x="10" y="32" fill="#1B1C1A" fontSize="10" fontFamily="Public Sans, sans-serif">
            {fbIn.display_name} {num(fbIn.mean, fbIn.precision)} {fbIn.unit}
            {fbIn.target !== null ? ` · target ${num(fbIn.target, fbIn.precision)} ± ${fbIn.tolerance}` : ""}</text>
          <text x="10" y="46" fill="#404943" fontSize="10" fontFamily="Public Sans, sans-serif">
            error {signed(fbIn.error, fbIn.precision)} {fbIn.unit} · {fbIn.points ?? 0} readings</text>
          <text x="10" y="64" fill={TONE[engine.tone]} fontSize="10" fontWeight="700" fontFamily="Public Sans, sans-serif" data-testid="callout-decision">
            {feedback?.output?.code === "PROPOSE"
              ? `→ pump ${num(fbIn.actuator_value, 2)} → ${num(feedback.output.proposed_value, 2)} ${fbIn.actuator_units}`
              : `→ ${decision}`}</text>
        </>) : <text x="10" y="40" fill="#707973" fontSize="10" fontFamily="Public Sans, sans-serif">Waiting for the first loop cycle…</text>}
      </g>

      <text x="360" y="306" textAnchor="middle" fill={forwardColor} fontSize="11" fontWeight="600" fontFamily="Public Sans, sans-serif"
        data-testid="forward-label">{FORWARD_LABEL[mode]}</text>

      {/* change packet (new command) */}
      <g ref={burstRef} opacity="0">
        <circle r="9" fill={LOOP.command} stroke="#FFFFFF" strokeWidth="2" className="sim-glow" />
        <rect x="-38" y="-30" width="76" height="17" rx="5" fill="#14532D" />
        <text ref={burstText} y="-18" textAnchor="middle" fill="#FFFFFF" fontSize="10" fontWeight="700" fontFamily="Space Mono, monospace" />
      </g>
    </svg>
  );
}
