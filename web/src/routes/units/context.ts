import { useOutletContext } from "react-router-dom";
import type { UnitDetail } from "./types";

export type UnitOutletContext = { unit: UnitDetail };

/** The unit a tab is rendered for. Only valid under `/units/:unitId/*`. */
export function useUnitContext(): UnitOutletContext {
  return useOutletContext<UnitOutletContext>();
}
