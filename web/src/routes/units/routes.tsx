/**
 * Route table for the units area (`/units`, `/places`). App.tsx mounts it
 * with a single `{unitRoutes()}` inside its authed layout route, so other
 * work on App.tsx does not collide with this area's routes.
 *
 * Every page is lazy — the area is its own chunk — and each element
 * carries its own Suspense boundary so the app shell stays mounted while
 * the chunk loads.
 */
import { lazy, Suspense, type ReactNode } from "react";
import { Navigate, Route } from "react-router-dom";
import { RouteSkeleton } from "@/components/RouteSkeleton";
import { DEFAULT_UNIT_TAB, UNIT_TABS } from "./tabs";

const UnitsList = lazy(() => import("./UnitsList"));
const UnitDetail = lazy(() => import("./UnitDetail"));
const PlacesList = lazy(() => import("./PlacesList"));
const PlaceDetail = lazy(() => import("./PlaceDetail"));

function Lazy({ children, variant = "table" }: { children: ReactNode; variant?: "table" | "form" }) {
  return <Suspense fallback={<RouteSkeleton variant={variant} />}>{children}</Suspense>;
}

export function unitRoutes() {
  return (
    <>
      <Route path="/units" element={<Lazy><UnitsList /></Lazy>} />
      <Route path="/units/:unitId" element={<Lazy variant="form"><UnitDetail /></Lazy>}>
        <Route index element={<Navigate to={DEFAULT_UNIT_TAB} replace />} />
        {UNIT_TABS.map(({ path, Component }) => (
          <Route key={path} path={path} element={<Lazy variant="form"><Component /></Lazy>} />
        ))}
      </Route>
      <Route path="/places" element={<Lazy><PlacesList /></Lazy>} />
      <Route path="/places/:placeId" element={<Lazy variant="form"><PlaceDetail /></Lazy>} />
    </>
  );
}
