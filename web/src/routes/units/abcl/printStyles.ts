/**
 * The ABCL sheet's print stylesheet, injected as a `<style>` element by
 * `AbclSheet` — the same approach as the build pick list
 * (`routes/builds/picklist/printStyles.ts`): the rules exist only while
 * the sheet is mounted, and the app shell is hidden with the
 * `visibility` trick so this file never has to name it.
 */

/** Data attribute marking the printable region. */
export const ABCL_ROOT_ATTR = "data-abcl-root";

/** Class for on-screen controls that must not reach the paper. */
export const ABCL_NO_PRINT_CLASS = "abcl-noprint";

export const ABCL_PRINT_CSS = `
@page {
  size: A4 landscape;
  margin: 12mm;
}

@media print {
  body * { visibility: hidden; }
  [${ABCL_ROOT_ATTR}], [${ABCL_ROOT_ATTR}] * { visibility: visible; }
  [${ABCL_ROOT_ATTR}] {
    position: absolute;
    left: 0;
    top: 0;
    width: 100%;
    margin: 0;
    padding: 0;
  }

  .${ABCL_NO_PRINT_CLASS} { display: none !important; }

  /* Ink on paper whatever the on-screen theme. */
  [${ABCL_ROOT_ATTR}], [${ABCL_ROOT_ATTR}] * {
    background: transparent !important;
    color: #000 !important;
    box-shadow: none !important;
  }

  /* One unit per row; never split a row, repeat the header per page. */
  [${ABCL_ROOT_ATTR}] tr { break-inside: avoid; page-break-inside: avoid; }
  [${ABCL_ROOT_ATTR}] thead { display: table-header-group; }
  [${ABCL_ROOT_ATTR}] table {
    width: 100%;
    border-collapse: collapse;
    font-size: 9pt;
  }
  [${ABCL_ROOT_ATTR}] th,
  [${ABCL_ROOT_ATTR}] td {
    border-bottom: 1px solid #999 !important;
    padding: 3px 5px;
    text-align: left;
    vertical-align: top;
  }
  [${ABCL_ROOT_ATTR}] .abcl-mono { font-family: monospace; }
}
`;
