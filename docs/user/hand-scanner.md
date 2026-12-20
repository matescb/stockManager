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

The scanner button in the top bar lists the last ten scans and what each one opened. It also holds the sound switch and the link to the test page. With a scanner on the direct connection it shows a dot: green when connected, amber when the scanner is asleep.

## Two ways to connect

| | Direct connection | Keyboard mode |
|---|---|---|
| How it works | The scanner sends each scan to stockManager as text, over a Bluetooth serial link. | The scanner types the scan like a keyboard. |
| Speed | A whole label arrives at once. | The scan is typed key by key. Over Bluetooth a long bag label takes several seconds. |
| Keyboard layout | Plays no part. | Handled inside stockManager, wrong in other programs. |
| Browser | Chrome, Edge or another Chromium browser on a computer. | Any. |
| Other programs | The scanner types nothing into them. | The scanner types into whatever has the cursor. |

Use the direct connection when your browser supports it. Keyboard mode is the fallback, and the way to scan into other programs.

## Direct connection

Set it up once per computer, on **Settings → Workspace → Hand scanner**, in the **Direct connection** card.

1. **Put the scanner in Bluetooth serial mode.** For a Tera 8300 Pro, open **Set up a Tera 8300 Pro** in the card, click **Bluetooth serial** and scan the code on the screen. For another scanner, look in its manual for "SPP" or "serial port" mode.
2. **Pair it with the computer.** In the computer's Bluetooth settings, pair the device named **BT Scanner SPP_…**. It is a separate device from the keyboard one, so it needs its own pairing. If it does not show up, scan the **Pairing** code from the same card.
3. **Connect.** Click **Connect scanner** and pick the scanner in the browser's list.

The browser asks only this once. After that stockManager connects by itself whenever you open it, and a scan works on every page, as in the table above. Picking a scanner replaces the one picked before.

The scanner must end each scan with a carriage return, which is its default.

### When the scanner sleeps

The scanner turns itself off after a few minutes without a scan, and the connection drops. The dot on the scanner button turns amber.

1. Pull the trigger to wake the scanner.
2. Wait for the tone and the **Scanner connected** message. This takes a few seconds.
3. Scan again. The scan that woke the scanner may not arrive.

stockManager keeps trying to reach the scanner by itself. **Try now** in the scanner menu tries at once. To make the scanner sleep later, raise its power timeout (see [Tera 8300 Pro](#tera-8300-pro)).

Keep a stockManager tab visible while you scan. A browser slows down tabs it has hidden, and reconnecting can then take up to a minute.

### Several tabs

Only one tab can hold the connection, and stockManager arranges that by itself. A scan goes to the stockManager tab you used last. When you close the tab that holds the connection, another one takes it over.

### Back to keyboard mode

Click **Disconnect** in the card. To make the scanner type again, show **Bluetooth keyboard** or **USB receiver** in **Set up a Tera 8300 Pro** and scan it. The keyboard device is still paired from before.

## Keyboard mode

Three settings matter. They are made by scanning setup barcodes from the scanner's own manual.

1. **Keyboard mode.** The scanner must act as a keyboard (often called HID).
2. **US keyboard layout.** Leave the scanner on its US (United States) layout, whatever layout your computer uses. stockManager reads the scanner's keys directly, so the scan is correct on a Czech layout too.
3. **Enter after each scan.** The suffix must be Carriage Return (Enter). Tab also works.

Then open **Settings → Workspace → Hand scanner** and scan the test codes on the screen. See [Check that it works](#check-that-it-works).

### Tera 8300 Pro

The names below are the setup barcodes in the quick-start guide that comes with the scanner (version 01.1.01). If your guide differs, look for the equivalent. The settings other than **Connection** and **Keyboard layout** apply to the direct connection too.

- **Connection:** scan **Bluetooth HID Mode**, then **Pairing**, then pair the scanner from the computer's Bluetooth settings. The 2.4 GHz receiver and the USB cable work the same way for the app. Bluetooth keyboard mode is the slowest of the three (about 15 characters a second, against about 60 through the receiver); the [direct connection](#direct-connection) has no such limit.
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
- For a scan from the direct connection the page says **Received over the direct connection**. There is nothing else to check: speed and keyboard layout do not apply.
- **Your keyboard layout typed** appears when your layout would have changed it. That is expected on a Czech layout and needs no action.
- The list below says whether the scan ended with Enter, whether a bag label kept its field separators, and whether the keys arrived fast enough.

If the page says the scan was too slow, click the button that raises the limit. A scanner in Bluetooth keyboard mode usually needs it.

Scan the three **Test codes** from the screen. Each one answers **Read correctly** or names the characters that came out wrong.

**Copy raw scan** copies the last scan exactly, for a bug report.

## Scanning into a text box

On the direct connection, a scan goes where the cursor is, with the right characters whatever your keyboard layout:

- A stockManager sticker or a distributor bag label is always handled as a scan, never typed into a box.
- In boxes meant for scanning (the bag code box on Intake and Audit, the search palette), the scan is handled as a scan.
- In part number boxes on Intake and on the sticker page, the scan goes into the box and is looked up at once.
- In any other text box, the scan is put into the box at the cursor. Nothing is submitted.

In keyboard mode the scanner types into the box like a keyboard:

- In boxes meant for scanning (the bag code box on Intake and Audit, the search palette), the scan is taken out of the box and handled as a scan.
- In part number boxes on those pages, the scan stays in the box with the right characters.
- In any other box, the text is typed through your keyboard layout. On a Czech layout the digits come out as letters with accents. Click an empty part of the page and scan again.

## Other programs

On the direct connection the scanner types nothing into other programs. Switch it back to keyboard mode for that (see [Back to keyboard mode](#back-to-keyboard-mode)).

In keyboard mode the scanner is an ordinary keyboard outside stockManager, so a Czech layout changes what it types: digits become `+ěščřžýáíé` and Y and Z swap. To scan into a terminal or a spreadsheet, switch the computer to the US layout first.

## If something is wrong

| What you see | What to do |
|---|---|
| Nothing happens on a scan (direct connection) | Look at the dot on the scanner button. Amber: pull the trigger, wait for the tone, scan again. No dot: open the test page and click **Connect scanner**. |
| The scanner is not in the browser's list | Pair **BT Scanner SPP_…** in the computer's Bluetooth settings first. The browser lists only paired devices. |
| "Not available in this browser" in the Direct connection card | Use Chrome or Edge on a computer. Firefox, Safari and all iPhone and iPad browsers cannot connect to a scanner directly. |
| Nothing happens on a scan (keyboard mode) | Check the scanner is connected and in keyboard mode. Open the test page and scan: if no keys appear, the computer is not receiving the scanner. |
| "Not recognised as a scan" on the test page | The scanner sends no Enter, or is too slow. Follow the page's advice. |
| "Close the dialog first" | A dialog is open. Close it and scan again. |
| A bag opens as "nothing matches" | The part is not in the library yet. Click **Add part**. |
| Wrong characters on the test page | The scanner is not on the US layout. Set it to United States, or choose **As my keyboard layout types them** on the test page if the scanner is set to your computer's layout. |
