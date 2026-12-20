import { expect, test, type CDPSession, type Page } from "@playwright/test";

/**
 * The scan hub against a real browser's keyboard events.
 *
 * The keys are sent through the DevTools protocol so that `code` (the
 * physical key a US-layout scanner presses) and `key` / the inserted text
 * (what a Czech QWERTZ host makes of it) can differ, exactly as they do on
 * the owner's machine. jsdom cannot show that a controlled React field
 * really ends up with the right text; this can.
 */

// What a Czech host types for the unshifted digit row.
const CZECH_DIGITS = "é+ěščřžýáí";

type Key = { code: string; key: string; shift?: boolean; ctrl?: boolean; vk: number };

function keyFor(ch: string): Key {
  if (/[0-9]/.test(ch)) return { code: `Digit${ch}`, key: CZECH_DIGITS[Number(ch)], vk: 48 + Number(ch) };
  if (/[A-Z]/.test(ch)) {
    // Y and Z are swapped on QWERTZ.
    const typed = ch === "Y" ? "Z" : ch === "Z" ? "Y" : ch;
    return { code: `Key${ch}`, key: typed, shift: true, vk: ch.charCodeAt(0) };
  }
  if (ch === " ") return { code: "Space", key: " ", vk: 32 };
  if (ch === "-") return { code: "Minus", key: "=", vk: 189 };
  throw new Error(`no key for ${JSON.stringify(ch)}`);
}

async function send(cdp: CDPSession, k: Key) {
  const modifiers = (k.shift ? 8 : 0) | (k.ctrl ? 2 : 0);
  const base = { key: k.key, code: k.code, windowsVirtualKeyCode: k.vk, modifiers };
  // Enter needs its character too, or the browser never submits the form.
  const text = k.key === "Enter" ? "\r" : k.key.length === 1 && !k.ctrl ? k.key : undefined;
  await cdp.send("Input.dispatchKeyEvent", { type: "keyDown", ...base, ...(text ? { text } : {}) });
  await cdp.send("Input.dispatchKeyEvent", { type: "keyUp", ...base });
}

/** Type `text` the way a US-layout scanner does on a Czech host, then Enter. */
async function scan(page: Page, text: string) {
  const cdp = await page.context().newCDPSession(page);
  for (const ch of text) await send(cdp, keyFor(ch));
  await send(cdp, { code: "Enter", key: "Enter", vk: 13 });
  await cdp.detach();
}

test.describe("scan hub in a real browser", () => {
  test.beforeEach(async ({ page }) => {
    // Keys sent through the DevTools protocol can be tens of milliseconds
    // apart on a busy machine; a real reader is not. The widest gap the app
    // allows keeps the timing out of what these tests are about.
    await page.addInitScript(() => localStorage.setItem("scanner:maxGapMs", "500"));
    await page.goto("/e2e/scanner-hub.html");
    await expect(page.getByTestId("blocked")).toHaveText("0");
  });

  test("reads a scan correctly through a Czech keyboard layout @core", async ({ page }) => {
    await page.locator("body").click({ position: { x: 5, y: 5 } });
    await scan(page, "2N7002-Y9Z");
    await expect(page.getByTestId("scans").locator("li")).toHaveText(["2N7002-Y9Z"]);
  });

  test("takes a scan out of a scan field and leaves what was there @core", async ({ page }) => {
    const field = page.getByLabel("Route field");
    await field.focus();
    await scan(page, "AB12CD34");
    await expect(page.getByTestId("scans").locator("li")).toHaveText(["AB12CD34"]);
    await expect(field).toHaveValue("kept");
    await expect(page.getByTestId("route-state")).toHaveText("kept");
    // The scan's Enter did not submit the form.
    await expect(page.getByTestId("submitted").locator("li")).toHaveCount(0);
  });

  test("keeps a scan in a text scan field, as the scanner sent it @core", async ({ page }) => {
    const field = page.getByLabel("Text field");
    await field.focus();
    await field.press("End");
    await scan(page, "2N7002");
    await expect(field).toHaveValue("MPN 2N7002");
    await expect(page.getByTestId("text-state")).toHaveText("MPN 2N7002");
    // Enter still submits, with the corrected text.
    await expect(page.getByTestId("submitted").locator("li")).toHaveText(["text:MPN 2N7002"]);
    await expect(page.getByTestId("scans").locator("li")).toHaveCount(0);
  });

  test("leaves a plain field to the keyboard layout @core", async ({ page }) => {
    const field = page.getByLabel("Plain field");
    await field.focus();
    await scan(page, "2N7002");
    await expect(field).toHaveValue("ěNýééě");
    await expect(page.getByTestId("scans").locator("li")).toHaveCount(0);
  });

  test("does not click a focused button or activate a focused row mid-scan @core", async ({ page }) => {
    await page.getByRole("button", { name: /Clicked/ }).focus();
    await scan(page, "AB 12 CD");
    await expect(page.getByTestId("scans").locator("li")).toHaveText(["AB 12 CD"]);
    await expect(page.getByRole("button", { name: "Clicked 0" })).toBeVisible();

    await page.getByTestId("row").focus();
    await scan(page, "EF 34 GH");
    await expect(page.getByTestId("scans").locator("li")).toHaveText(["AB 12 CD", "EF 34 GH"]);
    await expect(page.getByTestId("row")).toHaveText("Row activated 0");
  });

  test("keeps a scan away from the page behind an open dialog @core", async ({ page }) => {
    await page.getByRole("button", { name: "Open dialog" }).click();
    await expect(page.getByRole("button", { name: "Close dialog" })).toBeFocused();
    await scan(page, "AB12CD34");
    await expect(page.getByTestId("blocked")).toHaveText("1");
    await expect(page.getByTestId("scans").locator("li")).toHaveCount(0);
    // The dialog is still open: the scan's Enter did not press its button.
    await expect(page.getByRole("button", { name: "Close dialog" })).toBeVisible();
  });
});
