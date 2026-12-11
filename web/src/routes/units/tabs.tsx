/**
 * The unit detail page's tabs — ONE list, read by both the tab strip
 * (`UnitDetail.tsx`) and the router (`routes.tsx`).
 *
 * Adding a panel is one entry here: a path segment, a label, and a lazy
 * component; nothing else (App.tsx, the tab strip, the router) has to
 * change.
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
const UnitSecretsTab = lazy(() => import("./UnitSecretsTab"));
// The ABCL view reads `:unitId` from the route params, so it mounts as a tab
// unchanged.
const UnitAbclView = lazy(() => import("./abcl/UnitAbclView"));

export const UNIT_TABS: readonly UnitTab[] = [
  { path: "overview", label: "Overview", Component: UnitOverview },
  { path: "contents", label: "Contents", Component: UnitContents },
  { path: "history", label: "History", Component: UnitHistory },
  // Metadata of the unit's age-encrypted secrets; never the ciphertext.
  { path: "secrets", label: "Secrets", Component: UnitSecretsTab },
  // As-built configuration list: live tree, snapshots, diff, print, CSV.
  { path: "abcl", label: "ABCL", Component: UnitAbclView },
];

export const DEFAULT_UNIT_TAB = "overview";
