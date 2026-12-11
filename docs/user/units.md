# Track boards and devices one by one

Audience: end user

A **unit** is one physical item you want to follow through its life: a bare or assembled board, a finished device, a modem, a SIM card. Parts and stock count how many of a thing you have; a unit is *this* board, with its own serial, state, firmware, history and whereabouts.

Each unit has:

- a **serial** — the code on its small pre-printed label (or one Stock Manager made up);
- a **state** — received, assembled, flashed, tested, installed, deployed, returned, repair or scrapped;
- **firmware** — the version last flashed;
- **identifiers** — MCU unique id, IMEI, ICCID, MAC and similar;
- **whereabouts** — one of your storage locations, a **place** (a customer, a site, a repair shop), or inside another unit;
- **contents** — the units installed in it (a modem and a SIM inside a device).

Flashing and test stations usually create units and record firmware and test results automatically. Everything they record can also be done by hand on the unit's page.

## Find a unit

> _Screenshot: the Units list with the filter bar._

1. Click **Units** in the sidebar.
2. Narrow the list with **State**, **Kind**, **Part** or **Place**.
3. Type an IMEI, an MCU id or a serial in **Code or identifier** and press Enter.
4. Click a row to open the unit.

To jump straight to a unit, type or scan its serial into **Scan or type code** at the top right and click **Open**. Scanning a unit label with your phone camera opens the unit page too.

## See where a unit is

> _Screenshot: the Overview tab of a unit inside a device._

1. Open the unit.
2. Read **Whereabouts** on the **Overview** tab.

A unit inside a device is wherever the device is. The whereabouts line names that place and links the device it goes through; **Inside** names the device itself.

## Move a unit, or change its state

1. Open the unit.
2. Click **Move** (or **Change state**).
3. Pick the destination — a storage location or a place — (or the new state).
4. Add a comment if it helps, e.g. the shipment or RMA number.
5. Click **Move** (or **Change state**).

Moving a board that came from a lot out to a customer takes one piece out of that lot's stock; bringing it back to a storage location puts it back. You don't need to adjust the stock yourself.

## Put a module into a device

> _Screenshot: the Contents tab of a device with a modem and a SIM installed._

1. Open the device.
2. Click the **Contents** tab.
3. Type or scan the module's serial into **Install by code**.
4. Click **Install**.

To take it out again, click **Remove** next to it, choose where it goes (back to stock, a storage location, or a place) and click **Remove**.

## Add an identifier

1. Open the unit's **Overview** tab.
2. Under **Identifiers**, pick the **Kind** (IMEI, ICCID, MCU unique id, …).
3. Type the **Value**.
4. Click **Add**.

## Record a modification or a note

1. Open the unit's **History** tab.
2. Click **Record modification** (a rework, a bodge wire, a changed resistor) or **Add note**.
3. Describe it.
4. Click the button at the bottom of the dialog.

The History tab lists everything that happened to the unit, newest first. Entries can't be edited or deleted; if something was recorded wrongly, add a note saying so.

## Manage customers and sites

> _Screenshot: the Places tree with a customer and two sites._

1. Click **Units** in the sidebar, then **Places**.
2. Click **+ Place**.
3. Enter the **Name**, pick the **Kind** (customer, site, repair, other), and for a site pick the customer it is **Inside**.
4. Click **Create**.

Open a place to edit or archive it, add a sub-place, and see the units that are there now.

## What to do if it doesn't work

- **"No unit is labelled …"** — the code isn't a unit in this workspace. Check the workspace in the user menu, or that the label was ever assigned to a unit.
- **Move says the unit is installed in a parent** — remove it from the device first (the device's **Contents** tab), then move it.
- **Install says it would create a cycle** — you are installing a device into something that is already inside it. Check which unit is the outer one.
- **Install or move says the lot has no stock left** — the lot the board came from shows zero on hand. Correct the lot's count first (**Adjust** on the lot), then try again.
