/**
 * vi.mock factories. Each test file calls `vi.mock(...)` with these so the
 * hoisted mocks reach `@/lib/api`, `@/lib/auth` and `@/lib/queryKeys`.
 */
import { apiGet, apiPatch, apiPost } from "./fixtures";

export async function apiModule(importOriginal: () => Promise<typeof import("@/lib/api")>) {
  const actual = await importOriginal();
  return {
    ...actual,
    api: {
      ...actual.api,
      get: (...a: unknown[]) => apiGet(...a),
      post: (...a: unknown[]) => apiPost(...a),
      patch: (...a: unknown[]) => apiPatch(...a),
    },
  };
}

export const queryKeysModule = () => ({
  useWsKey: (...rest: unknown[]) => ["ws", "test-ws", ...rest],
  wsKeyOf: (_ws: unknown, ...rest: unknown[]) => ["ws", "test-ws", ...rest],
});

export const authModule = () => ({ useAuth: () => ({ workspaceId: "test-ws" }) });
