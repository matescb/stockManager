import { expect, test, type BrowserContext, type Page } from "@playwright/test";

/**
 * The serial scanner link across real browser tabs.
 *
 * Which tab holds the port is decided with the Web Locks API, and scans
 * travel between tabs on a BroadcastChannel. Unit tests can only imitate
 * both; this runs the real ones. The scanner itself is a stand-in injected
 * as `navigator.serial`: one device for the whole browser, which (like a
 * real port) can be open in one tab at a time.
 */

function fakeSerial() {
  type Win = Window & { __scannerSend?: (text: string) => boolean; __portOpen?: () => boolean };
  let controller: ReadableStreamDefaultController<Uint8Array> | null = null;
  let stream: ReadableStream<Uint8Array> | null = null;
  let isOpen = false;
  let release: (() => void) | null = null;

  const port = {
    get readable() {
      return stream;
    },
    connected: true,
    getInfo: () => ({ bluetoothServiceClassId: "00001101-0000-1000-8000-00805f9b34fb" }),
    async forget() {
      localStorage.removeItem("fake-serial-granted");
    },
    async open() {
      if (isOpen) throw new DOMException("The port is already open.", "InvalidStateError");
      const got = await new Promise<boolean>(resolve => {
        void navigator.locks.request("fake-serial-device", { ifAvailable: true }, lock => {
          resolve(lock !== null);
          if (lock === null) return undefined;
          return new Promise<void>(done => {
            release = done;
          });
        });
      });
      if (!got) throw new DOMException("Failed to open serial port.", "NetworkError");
      isOpen = true;
      stream = new ReadableStream<Uint8Array>({
        start(c) {
          controller = c;
        },
      });
    },
    async close() {
      if (!isOpen) throw new DOMException("The port is already closed.", "InvalidStateError");
      isOpen = false;
      stream = null;
      controller = null;
      release?.();
      release = null;
    },
  };

  const serial = Object.assign(new EventTarget(), {
    async requestPort() {
      localStorage.setItem("fake-serial-granted", "1");
      return port;
    },
    async getPorts() {
      return localStorage.getItem("fake-serial-granted") ? [port] : [];
    },
  });
  Object.defineProperty(navigator, "serial", { value: serial, configurable: true });
  (window as Win).__scannerSend = text => {
    if (!controller) return false;
    controller.enqueue(new TextEncoder().encode(text));
    return true;
  };
  (window as Win).__portOpen = () => isOpen;
}

async function openTab(context: BrowserContext): Promise<Page> {
  const page = await context.newPage();
  await page.addInitScript(fakeSerial);
  await page.goto("/e2e/serial-link.html");
  return page;
}

/** The scanner sends a scan: it reaches whichever tab has the port open. */
async function scannerSends(pages: Page[], code: string): Promise<void> {
  const taken = await Promise.all(
    pages.map(page =>
      page.evaluate(
        text => (window as Window & { __scannerSend?: (t: string) => boolean }).__scannerSend?.(text) ?? false,
        `${code}\r`,
      ),
    ),
  );
  expect(taken.filter(Boolean)).toHaveLength(1);
}

const portOpen = (page: Page) =>
  page.evaluate(() => (window as Window & { __portOpen?: () => boolean }).__portOpen?.() ?? false);

/** The user turns to this tab. */
const focus = (page: Page) => page.evaluate(() => window.dispatchEvent(new Event("focus")));

const status = (page: Page) => page.getByTestId("status");
const here = (page: Page) => page.getByTestId("here");
const scans = (page: Page) => page.getByTestId("scans").locator("li");

test.describe("serial scanner link in real tabs", () => {
  test("one tab holds the port, the tab used last gets the scan @core", async ({ context }) => {
    const first = await openTab(context);
    await expect(status(first)).toHaveText("off");
    await first.getByRole("button", { name: "Connect", exact: true }).click();
    await expect(status(first)).toHaveText("connected");
    await expect(here(first)).toHaveText("true");

    await scannerSends([first], "ONE");
    await expect(scans(first)).toHaveText(["ONE"]);

    // A second tab opens: it shows the link, does not open the port, and
    // being the tab in use it gets the next scan.
    const second = await openTab(context);
    await expect(status(second)).toHaveText("connected");
    await expect(here(second)).toHaveText("false");
    expect(await portOpen(second)).toBe(false);
    await focus(second);
    await scannerSends([first, second], "TWO");
    await expect(scans(second)).toHaveText(["TWO"]);
    await expect(scans(first)).toHaveText(["ONE"]);

    // Back to the first tab.
    await focus(first);
    await scannerSends([first, second], "THREE");
    await expect(scans(first)).toHaveText(["ONE", "THREE"]);
    await expect(scans(second)).toHaveText(["TWO"]);
  });

  test("when the holding tab closes, another tab takes the port over @core", async ({ context }) => {
    const first = await openTab(context);
    await first.getByRole("button", { name: "Connect", exact: true }).click();
    await expect(status(first)).toHaveText("connected");
    const second = await openTab(context);
    await expect(here(second)).toHaveText("false");

    await first.close();

    await expect(here(second)).toHaveText("true");
    await expect(status(second)).toHaveText("connected");
    await scannerSends([second], "AFTER-CLOSE");
    await expect(scans(second)).toHaveText(["AFTER-CLOSE"]);
  });

  test("Connect in another tab moves the port there @core", async ({ context }) => {
    const first = await openTab(context);
    await first.getByRole("button", { name: "Connect", exact: true }).click();
    await expect(status(first)).toHaveText("connected");
    const second = await openTab(context);
    await expect(status(second)).toHaveText("connected");

    // Only the tab where the user picks the scanner holds that port, so
    // it takes the port from the tab that had it.
    await second.getByRole("button", { name: "Connect", exact: true }).click();
    await expect(here(second)).toHaveText("true");
    await expect(status(second)).toHaveText("connected");
    await expect(here(first)).toHaveText("false");
    await expect(status(first)).toHaveText("connected");
    expect(await portOpen(first)).toBe(false);
    await focus(second);
    await scannerSends([first, second], "MOVED");
    await expect(scans(second)).toHaveText(["MOVED"]);
  });

  test("Connect with several tabs open: one tab opens the port, the others follow @core", async ({ context }) => {
    const first = await openTab(context);
    const second = await openTab(context);
    const third = await openTab(context);
    await expect(status(third)).toHaveText("off");

    await second.getByRole("button", { name: "Connect", exact: true }).click();

    await expect(here(second)).toHaveText("true");
    for (const page of [first, second, third]) await expect(status(page)).toHaveText("connected");
    await expect(here(first)).toHaveText("false");
    await expect(here(third)).toHaveText("false");
    expect(await portOpen(first)).toBe(false);
    expect(await portOpen(third)).toBe(false);

    // Each scan is handled exactly once, by the tab in use.
    await focus(third);
    await scannerSends([first, second, third], "A");
    await scannerSends([first, second, third], "B");
    await expect(scans(third)).toHaveText(["A", "B"]);
    await expect(scans(first)).toHaveCount(0);
    await expect(scans(second)).toHaveCount(0);
  });

  test("Disconnect in a tab that does not hold the port closes it everywhere @core", async ({ context }) => {
    const first = await openTab(context);
    await first.getByRole("button", { name: "Connect", exact: true }).click();
    await expect(status(first)).toHaveText("connected");
    const second = await openTab(context);
    await expect(status(second)).toHaveText("connected");

    await second.getByRole("button", { name: "Disconnect" }).click();

    await expect(status(first)).toHaveText("off");
    await expect(status(second)).toHaveText("off");
    expect(await portOpen(first)).toBe(false);
  });

  test("reconnects after a reload without asking again @core", async ({ context }) => {
    const page = await openTab(context);
    await page.getByRole("button", { name: "Connect", exact: true }).click();
    await expect(status(page)).toHaveText("connected");

    await page.reload();

    await expect(status(page)).toHaveText("connected");
    await expect(here(page)).toHaveText("true");
    await scannerSends([page], "AFTER-RELOAD");
    await expect(scans(page)).toHaveText(["AFTER-RELOAD"]);
  });
});
