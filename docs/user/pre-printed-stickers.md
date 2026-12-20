# Pre-printed stickers

Audience: end user

How to print blank stickers ahead of time, stick them on bags, and scan them to say what is inside.

Some bags have no distributor label: a bag you filled yourself, parts from a market, leftovers. Give such a bag a **blank sticker**. Each sticker carries its own short code and nothing else. The first time you scan it, you tell the app what is in the bag. After that, scanning the sticker finds that bag.

There are two kinds:

- **Bag stickers**, 25 x 25 mm. A QR code plus the code in text. The phone camera opens it; so does a USB barcode reader.
- **Board labels**, 10 x 5 mm, six across on the roll. A small DataMatrix plus the code in text, for a USB 2D hand scanner. Board labels can be printed now, but boards cannot be recorded yet. That arrives with the units feature.

## Print a batch

Printing needs the admin or owner role.

1. Go to **Settings → Workspace** and click **Print blank stickers** (or open **Label templates** and click **Blank stickers**).
2. Under **Print a new batch**, pick **Bag sticker** or **Board label**.
3. Enter **How many**, from 1 to 600. The page shows how many printer rows that is. Board labels print six to a row, so a multiple of six wastes no labels.
4. Click **Print batch**.

The stickers go to the print queue. A message says how many rows were queued.

### The roll in the printer

The printer holds one roll at a time. Under **Roll in the printer**, pick the roll that is loaded now: **Bag stickers 25 x 25 mm** or **Board labels 10 x 5 mm, 6 across**.

If you print stickers for the other roll, they wait. The queue shows them as **waiting for media 10x5x6** (or `25x25x1`). Change the roll, then pick it under **Roll in the printer**. The waiting rows print within a minute or two.

**Not set (print everything)** sends every job, whatever roll is loaded.

### Test the scanner on board labels

Click **Print DataMatrix sample row** with the board roll loaded. It prints one row of six board labels with the same code in different DataMatrix sizes, each named under it. Scan each one with the hand scanner and keep the size that reads reliably. Tell your admin which one; they can set it in the label template.

### Batches

**Batches** lists every batch: when it was printed, the kind, how many stickers it has, how many have been printed, and how many are **assigned** (already stuck on a bag and scanned).

A sticker counts as **printed** only once the printer has actually printed it. If the printer could not be reached, **Printed** stays at 0: check the printer and use **Re-print**.

- **Re-print** prints the whole batch again, for example after a paper jam.
- **Re-print N unused** prints only the stickers that are not assigned yet.

A re-printed sticker has the same code as the first copy. Use only one of them.

## Stick and scan

Stick a bag sticker on a bag. Then tell the app what is in it, in one of two ways.

### With the phone: open the sticker

1. Scan the sticker's QR code with the phone camera. It opens **Assign this sticker**.
2. **Part**: type the MPN or the part name and pick the part from the list. Or click **Scan part** and point the camera at the part's barcode. A USB reader can scan straight into the box. If the MPN is not in your library, the app looks it up with your parts provider and adds it when you save.
3. **Quantity in the bag**: how many parts are in it.
4. **Box**: the storage location the bag goes in. The app remembers the last one you used.
5. Click **Assign sticker to this bag**.

The app opens the new bag (lot). Scanning the sticker again opens the same bag.

Scanning a board label this way shows "Board tracking arrives with the units feature". Nothing needs doing; the label stays blank until then.

### At the box: Intake

Filling a box with several bags? Open the box and click **Scan into here**, as described in [Fill a box by scanning (Intake)](storage.md#fill-a-box-by-scanning-intake).

1. Scan the bag's sticker, with the camera or a USB reader. You can also type the code (for example `AB3Q-7K2M`) in the code box and click **Scan**.
2. You hear two rising tones. The yellow box asks: **Scan or type the part number of what is in this bag**. Scan the part's barcode, or type the MPN and click **Use**.
3. The yellow box then asks for the quantity. Scan or type it.
4. The bag is saved into this box as its own lot, named **Bag** plus the sticker code. The row shows **sticker** and the code.

Scanning a sticker that is already on a bag works like re-scanning a distributor label. If the bag is in this box, the row says **Already in this box**. If it is recorded in another box, the row says **Recorded in another box**; click **Move here**. A sticker is one bag, so there is no **Add as new bag** for it.

### Put a sticker on a bag that has a distributor label

You can give a labelled bag one of your stickers too, so every bag in the box is found by the same kind of code.

1. In Intake, scan the bag's distributor label. The row says **Added**.
2. Scan a blank sticker straight after it. Its row offers **Put this sticker on the last bag**, with that bag's part, lot and quantity so you can check it is the one in your hand.
3. Click it. The sticker row disappears and the bag's row shows **sticker** and the code.

The offer is only for the bag scanned just before the sticker, and it goes away if you remove that bag from the list. A bag that already has a sticker is refused, and the message names the sticker it has.

## Rules

- **One sticker, one bag, for good.** A sticker cannot be moved to another bag. If a bag is used up and refilled, scan its sticker in Intake and enter the new count; it stays the same bag.
- A sticker from another workspace reads as unknown.
- Scanning a box's printed label in Intake still switches to that box. A sticker that belongs to something else, such as an order, is refused: "Sticker … is not a bag's".
