/**
 * A scan that did not arrive as key presses (the serial link).
 *
 * In keyboard mode the scanner types where the cursor is, and people rely
 * on that: scan a reel's part number into the part number box. A scan
 * from the serial link has no cursor of its own, so this gives it the
 * same manners:
 *   - no text field focused, or one that hands scans on
 *     (`data-scan-field`): the scan goes to the scan handlers;
 *   - a stockManager label or a distributor bag label: to the scan
 *     handlers too, whatever is focused. Nobody means those as text;
 *   - a field that keeps scans as text (`data-scan-field="text"`): the
 *     scan goes into the field and its form is submitted, as the Enter a
 *     scanner types after the code would;
 *   - any other text field: the scan goes into the field, without Enter.
 */
import { dispatchScan, focusedField, typeIntoField, type ScanSource } from "./hub";
import { codeFromLabelUrl, isBagLabel } from "./resolve";

export function deliverUntypedScan(code: string, source: ScanSource): void {
  const field = focusedField();
  if (!field || field.mode === "route" || isBagLabel(code) || codeFromLabelUrl(code) !== null) {
    dispatchScan(code, source);
    return;
  }
  typeIntoField(field.el, code);
  if (field.mode !== "text") return;
  const form = field.el.form;
  // After React has taken the new value in: the submit handler reads state.
  if (form) setTimeout(() => form.isConnected && form.requestSubmit(), 0);
}
