# Scan Station

Free software for scanning paper into [Paperless-ngx](https://docs.paperless-ngx.com/), on
macOS and Linux. Load a stack into a document scanner, check the pages, fix anything odd, and
send each document to Paperless as one PDF. No vendor scanning software: it drives the
scanner through [SANE](http://www.sane-project.org/), which supports many scanners that have
no current Mac driver.

On a Mac it is an app in its own window. On Linux it runs in your browser.

**Supported scanner:** so far only the Canon DR-C125, tested on an Apple silicon Mac. Scan
Station looks for scanners that use SANE's `canon_dr` driver, so other Canon DR models that
driver supports may also work, untested. Other scanners are not picked up yet (see
[Other scanners](#other-scanners)). On Linux the app is tested automatically (Ubuntu, with a
stand-in scanner) but not yet with a real scanner. Reports are very welcome.

## What it does

- Scans one or both sides, in colour, grey or black and white, at 150 to 600 dpi.
- A long document can go through in several loads, and a pile can be split into documents:
  one per sheet (or per 2, 3 or 4 sheets), or at blank separator sheets.
- Turns pages the right way up, straightens crooked pages, trims the scanner background and
  leaves out blank backs (kept, so you can put one back).
- Lets you rotate, crop, reorder and leave out pages, and split or merge documents before
  anything is sent.
- Sets the title, correspondent, document type and tags per document, or for many at once,
  from your Paperless lists. Left blank, Paperless's own matching fills them in.
- Uploads through the Paperless API and follows each upload until Paperless has filed it,
  with a link to the new document.
- Keeps everything on your computer until Paperless confirms it, so a failed upload loses
  nothing.

Paperless does the text recognition; Scan Station sends the page images in a PDF.

## Install on a Mac

1. Install SANE with [Homebrew](https://brew.sh):

   ```bash
   brew install sane-backends
   ```

   Then plug in and switch on the scanner, and check SANE can see it:

   ```bash
   scanimage -L
   ```

2. Download `Scan Station.app` from [Releases](../../releases), unzip it and move it to
   Applications. The app is not yet notarised by Apple, so the first time, right-click it,
   choose **Open**, then **Open** again. (On recent macOS you may instead need **System
   Settings > Privacy & Security > Open Anyway**.)

3. Open it. **Settings** opens on first run: add your Paperless address (for example
   `https://paperless.example.com`) and an API token (in Paperless: your name at the top
   right, **My Profile**, then the token's copy button), and press **Test connection**.
   The token is kept in the macOS Keychain, never in a file.

## Install on Linux

1. Install SANE, Python and the keyring tool. On Debian or Ubuntu:

   ```bash
   sudo apt install sane-utils python3-venv libsecret-tools git
   ```

   (Fedora: `sudo dnf install sane-backends python3 libsecret git`. Arch:
   `sudo pacman -S sane python libsecret git`.)

2. Check SANE can see the scanner as your own user, not with `sudo`:

   ```bash
   scanimage -L
   ```

   If it only shows up with `sudo`, add yourself to the `scanner` group (Debian, Ubuntu)
   and log out and in again: `sudo usermod -aG scanner $USER`. Other distributions use udev
   rules from their SANE package; see the
   [SANE troubleshooting notes](http://www.sane-project.org/README.linux.html).

3. Get Scan Station and start it:

   ```bash
   git clone https://github.com/BenBoffie/scan-station.git
   cd scan-station
   ./scan-station
   ```

   The first start sets up its Python environment, then opens http://127.0.0.1:8765 in your
   browser. Only this computer can reach it. Leave the terminal open while you scan.

4. **Settings** opens on first run, as on the Mac. The token is kept in your desktop's
   keyring (GNOME Keyring or KWallet, through `secret-tool`), never in a file. On a machine
   with no keyring, set the token in the environment instead:
   `SCANSTATION_TOKEN=your-token ./scan-station`.

Settings and documents are kept in `~/.local/share/scan-station/` on Linux.

## Using it

1. Load the pages into the feeder as normal and press **Scan as new document**. The
   DR-C125 delivers pages upside down; Scan Station turns them the right way up for you.
2. For a long document, load the next stack and press **Scan more into document N**. A
   green edge marks where each load starts.
3. Check the pages. Click one to see it large: arrow keys move, R rotates, X leaves it out,
   C crops, Esc closes. Drag a page to move it.
4. Add details on the right if you want them. They save as you type.
5. For a pile of documents, set **New documents** before scanning:
   - **One per sheet** (or per 2, 3 or 4) when they are all the same length.
   - **Split at blank sheets** for mixed lengths: put a blank sheet of paper between
     documents. A sheet blank on both sides starts a new document and is thrown away.
   - **Split here** on a page fixes anything joined wrongly.
6. **Upload all**, **Upload this document**, or tick several and use the bulk panel to set
   details, upload or discard them together.

**Titles:** with no title, Paperless names a document from its file name, so Scan Station
names the file after the correspondent and document type (for example "Acme Invoice"), or
"Scan" if neither is set.

## Settings

**Settings** (top right) covers the Paperless address and token, page turning, deskew,
double-feed detection, colour correction, colour strength, brightness, the blank-page
threshold and PDF quality. Changes apply to the next scan.

They are saved in `config.json` in the data folder (see [Where files go](#where-files-go)), as only the
values that differ from the built-in [`config.json`](config.json). Any key below can also be
set there by hand; nested settings merge key by key, so `{"colour": {"saturation": 0.9}}`
changes just that one.

| Key | Meaning |
|---|---|
| `paperless_url` | Your Paperless address |
| `keychain_service`, `keychain_account` | Where the token is kept in the Keychain |
| `defaults` | Scan settings on first use; after that the app remembers your last choice |
| `rotate_degrees` | Turn every page as it arrives. 180 for the DR-C125, which delivers pages upside down |
| `trim_background` | Scans run the scanner's full length, then the flat background past the paper, and the paper's shadow line, are cut off. At least 50 mm of page is always kept |
| `background` | The scanner background's grey level and tolerance. Trimming and edge-based deskew only run when the top of a scan matches it |
| `auto_crop` | The SANE driver's own crop (`--swcrop`). Off: on the DR-C125 it cut into the page |
| `colour.correction`, `colour.gamma`, `colour.gain` | A curve for each of red, green and blue. The DR-C125 reads green low in the mid-tones (greys come out magenta, yellows orange); these values correct that. Below 1 lifts a channel's mid-tones |
| `colour.saturation`, `colour.brightness` | 1 is as scanned |
| `deskew` | Straighten pages from the slope of the paper's top edge against the background, or from the text lines if no edge is found. The SANE driver's own deskew is always off: on the DR-C125 it cut about 12 mm off the bottom of every page |
| `double_feed_detection` | Stop if two sheets go through together |
| `blank_page` | A page with less than `max_dark_percent` dark pixels (darker than `dark_threshold` of 255, ignoring `ignore_margin_percent` at each edge) is marked blank |
| `jpeg_quality` | Compression of colour and grey pages in the PDF. Black and white stays lossless |

## Other scanners

Scan Station only looks for scanners on SANE's `canon_dr` driver, and calls `scanimage` with
that driver's options, so another scanner is not found even if `scanimage -L` lists it.
To try one from a checkout:

1. `scanimage -L` should list it. If not, check the
   [SANE supported devices list](http://www.sane-project.org/sane-supported-devices.html).
2. Start the app with `SCANSTATION_DEVICE` set to the device name that `scanimage -L` shows,
   for example `SCANSTATION_DEVICE='fujitsu:fi-6130dj:12345' ./scan-station`.
3. `scanimage -d <device> -A` lists the options your scanner accepts. Compare them with
   `scan_args()` in [`app.py`](app.py): options it lacks (such as `--df-thickness`,
   `--swdeskew`, `--swcrop`) need removing, and its source names (for duplex) may differ.
4. Scan a page and adjust `rotate_degrees`, `background.grey` (scan with nothing past the
   paper and measure the background) and `colour.correction` (turn it off first: the curves
   are fitted to the DR-C125).

If you get a scanner working, please open an issue or pull request with what you changed.

## Where files go

`~/Library/Application Support/scan-station/` on a Mac, `~/.local/share/scan-station/` on Linux

- `config.json`: your settings.
- `draft/`: documents being worked on (full-resolution PNGs) and the queue in `state.json`.
  A document's pages are deleted once Paperless accepts its upload, or when it is discarded.
- `outbox/`: each PDF sent, deleted once Paperless reports success. A PDF left here means
  Paperless could not process it (for example a duplicate); the app says why.

## When something goes wrong

- **Scanner not found:** check it is on and plugged in, then `scanimage -L`. The USB address
  changes when it is replugged; the app looks it up for each scan.
- **Jam or double feed:** pages scanned before it are kept. Clear the feeder, put the rest
  back and press **Scan more**.
- **Could not load lists from Paperless:** use **Test connection** in Settings.
- **More detail:** run the browser version from a checkout (below); errors show in Terminal.

## Building from source

Tested with Python 3.12 and 3.14. Needs SANE (`brew install sane-backends` on a Mac).

```bash
git clone https://github.com/BenBoffie/scan-station.git
cd scan-station
./scan-station            # browser version at http://127.0.0.1:8765; creates .venv first
.venv/bin/pip install -r requirements.txt   # Mac only: adds pywebview and PyInstaller
packaging/build.sh        # Mac only: builds dist/Scan Station.app
```

The app and the browser version share the data folder, and only one runs at a time.

### Working without a scanner

[`tools/fake_scanimage.py`](tools/fake_scanimage.py) stands in for `scanimage` and makes
test pages. With the project's environment active (`source .venv/bin/activate`):

```bash
SCANSTATION_SCANIMAGE=tools/fake_scanimage.py SCANSTATION_DATA=/tmp/scan-test SCANSTATION_PORT=8766 python app.py
```

[`tools/smoke_test.py`](tools/smoke_test.py) runs the whole app end to end against the
stand-in scanner and a stand-in Paperless; GitHub runs it on Linux and macOS for every push.

`SCANSTATION_DATA` keeps test documents apart from real ones, and `SCANSTATION_PORT` runs a
test copy beside the real one. [`tools/make_test_page.py`](tools/make_test_page.py) makes a
printable A4 page with rulers, for checking edges and margins on a real scanner.

## Licence

[MIT](LICENSE).

Scan Station runs SANE's `scanimage` as a separate program and does not include SANE, which
you install yourself (SANE is GPL-licensed).

The Mac app bundles Python and the libraries it uses, all under open-source licences
(mostly MIT, BSD and Apache; certifi and pikepdf are MPL-2.0; img2pdf is LGPL-3.0). Their
licence texts are in `Scan Station.app/Contents/Resources/THIRD_PARTY_LICENSES.txt`,
generated at build time by [`tools/third_party_licences.py`](tools/third_party_licences.py).
