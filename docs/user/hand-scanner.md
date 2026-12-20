# Hand scanner

Audience: end user

How to use a USB or Bluetooth barcode scanner with stockManager, how to set it up, and how to check that it works. Camera scanning is covered in [Scan bag codes](scan-import.md).

## What a scan does

A hand scanner works on every page. You do not need to click into a box first.

| You scan | The app |
|---|---|
| A stockManager sticker (box, bag, part, order, build) | Opens that object. |
| A blank pre-printed sticker | Opens the page where you assign it. |
| A distributor bag label the app has seen before | Opens that bag's lot. |
| A bag label or a part number that matches a part | Opens the part. |
| Anything else | Says so, and offers **Search** and **Add part**. |

Some pages use scans for their own job and keep them: box [Intake and Audit](storage.md#fill-a-box-by-scanning-intake) and [Scan to import](scan-import.md). On those pages a scan is added to the list instead of opening something.

To put a delivery away, start on the [Receive page](storage.md#start-from-the-receive-page): scan a box, then its bags, then the next box.

While a dialog is open (a confirmation, for example), a scan does nothing and the app tells you to close the dialog first.

The scanner button in the top bar lists the last ten scans and what each one opened. It also holds the sound switch and the link to the test page.

## Set up the scanner

Three settings matter. They are made by scanning setup barcodes from the scanner's own manual.

1. **Keyboard mode.** The scanner must act as a keyboard (often called HID). Serial modes do not work.
2. **US keyboard layout.** Leave the scanner on its US (United States) layout, whatever layout your computer uses. stockManager reads the scanner's keys directly, so the scan is correct on a Czech layout too.
3. **Enter after each scan.** The suffix must be Carriage Return (Enter). Tab also works.

Then open **Settings → Workspace → Hand scanner** and scan the test codes on the screen. See [Check that it works](#check-that-it-works).

### Tera 8300 Pro

The names below are the setup barcodes in the quick-start guide that comes with the scanner (version 01.1.01). If your guide differs, look for the equivalent.

- **Connection:** scan **Bluetooth HID Mode**, then **Pairing**, then pair the scanner from the computer's Bluetooth settings. The 2.4 GHz receiver and the USB cable work the same way for the app.
- **Keyboard layout:** **United States**. This is the default. The guide has no Czech layout, and none is needed.
- **Suffix:** **Carriage Return**. This is the default.
- **Mode:** **Real Time Mode**. In **Storage Mode** the scanner keeps the scans to itself until you upload them.
- **Timestamp:** leave the time and date prefix and suffix off. They would become part of every scan.
- **Sleep:** the power timeout can be set to 1800 s if the scanner turns off too soon at the bench.
- **On a stand:** scan **Enter Programming Mode**, **Sensor-activated Mode**, **Exit Programming Mode**. The scanner then reads whatever you hold under it. Pulling the trigger switches back to manual for a while.

The NFC cards store scanner settings, up to ten sets. They do not read NFC tags. A useful pair:

| Card | Settings to scan before saving |
|---|---|
| 1, stockManager | Bluetooth HID Mode, United States, Carriage Return, vibration on, beeper low |
| 2, spreadsheet | The same, with the **Horizontal Tab** suffix, so each scan moves to the next cell |

To save a card: scan the settings, scan a number from the **NFC Program Chart**, then tap the card under the scanner head. Scan mode (trigger, continuous, stand) cannot be saved on a card.

## Check that it works

**Settings → Workspace → Hand scanner** shows what the last scan looked like:

- **The scanner sent** is the scan as the app reads it.
- **Your keyboard layout typed** appears when your layout would have changed it. That is expected on a Czech layout and needs no action.
- The list below says whether the scan ended with Enter, whether a bag label kept its field separators, and whether the keys arrived fast enough.

If the page says the scan was too slow, click the button that raises the limit. Bluetooth scanners sometimes need it.

Scan the three **Test codes** from the screen. Each one answers **Read correctly** or names the characters that came out wrong.

**Copy raw scan** copies the last scan exactly, for a bug report.

## Scanning into a text box

When the cursor is in a text box, the scanner types into it like a keyboard:

- In boxes meant for scanning (the bag code box on Intake and Audit, the search palette), the scan is taken out of the box and handled as a scan.
- In part number boxes on those pages, the scan stays in the box with the right characters.
- In any other box, the text is typed through your keyboard layout. On a Czech layout the digits come out as letters with accents. Click an empty part of the page and scan again.

## Other programs

Outside stockManager the scanner is an ordinary keyboard, so a Czech layout changes what it types: digits become `+ěščřžýáíé` and Y and Z swap. To scan into a terminal or a spreadsheet, switch the computer to the US layout first.

## If something is wrong

| What you see | What to do |
|---|---|
| Nothing happens on a scan | Check the scanner is connected and in keyboard mode. Open the test page and scan: if no keys appear, the computer is not receiving the scanner. |
| "Not recognised as a scan" on the test page | The scanner sends no Enter, or is too slow. Follow the page's advice. |
| "Close the dialog first" | A dialog is open. Close it and scan again. |
| A bag opens as "nothing matches" | The part is not in the library yet. Click **Add part**. |
| Wrong characters on the test page | The scanner is not on the US layout. Set it to United States, or choose **As my keyboard layout types them** on the test page if the scanner is set to your computer's layout. |
