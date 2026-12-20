import { createContext, useContext } from "react";
import type { PollState } from "../services/usePoll";
import type { SystemStatus } from "../types";

export const SystemContext = createContext<PollState<SystemStatus> | null>(null);

export function useSystem(): PollState<SystemStatus> {
  const ctx = useContext(SystemContext);
  if (!ctx) throw new Error("useSystem outside SystemContext");
  return ctx;
}
