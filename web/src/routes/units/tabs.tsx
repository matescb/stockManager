/**
 * The unit detail page's tabs — ONE list, read by both the tab strip
 * (`UnitDetail.tsx`) and the router (`routes.tsx`).
 *
 * Adding a panel is one entry here: a path segment, a label, and a lazy
 * component. The Secrets and ABCL entries are placeholders that the
 * builders of those panels replace with their own component; nothing
 * else (App.tsx, the tab strip, the router) has to change.
 *
 * Components are `lazy()` so importing this file from App.tsx does not
 * pull the units area into the entry chunk.
 */
import { lazy, type ComponentType, type LazyExoticComponent } from "react";

export type UnitTab = {
  /** Path segment under `/units/:unitId/`. */
  path: string;
  label: string;
  Component: LazyExoticComponent<ComponentType>;
};

const UnitOverview = lazy(() => import("./UnitOverview"));
const UnitContents = lazy(() => import("./UnitContents"));
const UnitHistory = lazy(() => import("./UnitHistory"));
const UnitSecretsSlot = lazy(() =>
  import("./TabPlaceholder").then(m => ({ default: m.SecretsPlaceholder })),
);
const UnitAbclSlot = lazy(() =>
  import("./TabPlaceholder").then(m => ({ default: m.AbclPlaceholder })),
);

export const UNIT_TABS: readonly UnitTab[] = [
  { path: "overview", label: "Overview", Component: UnitOverview },
  { path: "contents", label: "Contents", Component: UnitContents },
  { path: "history", label: "History", Component: UnitHistory },
  // Slot: the secrets panel (unit_secrets, age ciphertext only) replaces this.
  { path: "secrets", label: "Secrets", Component: UnitSecretsSlot },
  // Slot: the as-built configuration list panel replaces this.
  { path: "abcl", label: "ABCL", Component: UnitAbclSlot },
];

export const DEFAULT_UNIT_TAB = "overview";
