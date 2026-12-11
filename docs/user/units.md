# Label boards — track boards one by one

Audience: end user

How to turn a batch of boards (from a JLCPCB order or your own build) into individually tracked units with a pre-printed label each.

Stock counts boards as a batch (a **lot**). When you want to follow each board — its state, firmware, where it went, what device it sits in — you **label** it: stick a pre-printed code on the board and scan it. Each scan makes one **unit** whose serial is that code.

Labelling does not change your stock. The boards stay in the lot's count until one of them leaves your storage (installed into a device, sent to a customer, or scrapped); then the lot goes down by exactly one.

## Label boards

You can start from three places:

- **After receiving an order**: the order page shows **Label boards** for each lot it just created.
- **On a completed build** that produced boards: **Label boards** in the build's header.
- **On any lot**: open the lot, choose the **Units** tab, click **Label boards**.

In the dialog:

1. Pick the **Kind** (usually *board*), the **State** (*received* for boards straight from the supplier, *assembled* for boards you finished) and, if you like, the **HW revision**.
2. Scan the stickers one after another with the USB / Bluetooth reader, or turn the **Camera** on, or type a code and click **Add**. The counter shows how many you have scanned out of how many pieces of the lot are still unlabelled.
3. A low buzz means the scan was not added: a code you already scanned, a code already used on this lot, something that is not a unit label, or the lot is fully labelled. The message under the counter says which.
4. Click **Finish**. The units are created all at once.

If **Finish** reports that some codes are already used elsewhere, those codes turn red. Remove them (the small **x**), stick fresh labels on those boards, scan them, and finish again.

If the connection drops while finishing, just finish again with the same codes: codes already labelled on this lot are skipped, not doubled.

## You cannot label more than you have

A lot of 10 boards gives at most 10 units. Boards that already left your storage as units are not counted twice. If the counter says nothing is left to label, check the lot's count first (lot → **Adjust**).

## Setting up JLCPCB boards

- Make one part per board revision and assembly level, for example *CTRL r2 bare*, *CTRL r2 JLC-assembled*, *CTRL r2 finished*.
- Order from JLCPCB with an ordinary purchase order whose line is that board part. Receive it, then label the boards.
- Boards you finish by hand: make a project whose BOM uses the JLC-assembled board and whose output part is the finished board, then run a build. Label the boards from the build's output lot, with state *assembled*.

## Serialized parts

If your workspace tracks serial numbers and the part is serialized, each received piece is its own lot with the supplier's serial. Labelling it gives one unit, and the supplier's serial is stored on the unit as its *vendor serial*.

## What to do if it doesn't work

- **"more units than the lot holds"**: the lot has fewer unlabelled pieces than you scanned. Remove the extra scans.
- **The reader types into a text box instead**: click on an empty part of the dialog, then scan again.
- **The camera shows nothing**: allow camera access for this site in your browser.
