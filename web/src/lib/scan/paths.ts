/** Detail route for each codeable entity type. One map for the `/c/:code`
 *  landing page and for scans resolved in place by the scan hub. */
export const DETAIL_PATH: Record<string, (id: string) => string> = {
  part: id => `/parts/${id}/info`,
  lot: id => `/lots/${id}/info`,
  storage_location: id => `/storage/${id}/info`,
  order: id => `/orders/${id}`,
  build: id => `/builds/${id}`,
};

/** Where an object lives in the app, or null for a type this build does
 *  not know (a frontend older than the backend). */
export function objectPath(entityType: string | null | undefined, id: string | null | undefined): string | null {
  if (!entityType || !id || !Object.hasOwn(DETAIL_PATH, entityType)) return null;
  return DETAIL_PATH[entityType](id);
}
