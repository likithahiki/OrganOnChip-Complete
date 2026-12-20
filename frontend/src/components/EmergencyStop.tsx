import { useState } from "react";
import { post } from "../services/api";
import { Icon } from "./Icon";

export function EmergencyStopButton({ active, onDone, compact = false }: { active: boolean; onDone: () => void; compact?: boolean }) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string>();
  const stop = async () => {
    if (!window.confirm("Trigger EMERGENCY STOP? Pending actions will be cancelled and actuators sent to their safe state.")) return;
    setBusy(true);
    setError(undefined);
    try {
      await post("/api/v1/control/emergency-stop", { reason: "operator pressed dashboard E-STOP" });
      onDone();
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  };
  return (
    <span className="row">
      {error && <span className="error small">{error}</span>}
      <button className="estop" onClick={stop} disabled={busy} aria-label="Emergency stop" title="Emergency stop">
        <Icon name="emergency_home" />{active ? (compact ? "E-STOP ON" : "E-STOP ACTIVE") : compact ? "E-STOP" : "EMERGENCY STOP"}
      </button>
    </span>
  );
}
