# Scan Station for Paperless-ngx

Free software for scanning paper into [Paperless-ngx](https://docs.paperless-ngx.com/). Load a
stack into a document scanner, check the pages, fix anything odd, and send each document to
Paperless as one PDF. No vendor scanning software: it drives the scanner through
[SANE](http://www.sane-project.org/), which supports many scanners that have no current Mac
driver.

Three ways to run it:

| | How you use it | The scanner plugs into |
| --- | --- | --- |
| [**In your Docker stack**](#run-it-in-docker-or-podman) | From any phone or computer's browser, behind a password; installs like an app | The server |
| [**Mac app**](#install-on-a-mac) | An app in its own window | The Mac |
| [**Linux**](#install-on-linux) | In your browser, on that computer only | The Linux computer |

Scan Station is an independent companion app. It is not made by or affiliated with the
Paperless-ngx project.

![Three bills scanned in one go, one per sheet, with the blank backs left out](docs/screenshots/main.png)

<p>
<img src="docs/screenshots/page.png" width="49%" alt="A page opened full size, with crop and rotate">
<img src="docs/screenshots/settings.png" width="49%" alt="Settings: Paperless address, token and scanner choice">
</p>

*Screenshots use made-up documents (`python tools/demo.py` runs the same demo).*

**Scanners:** any scanner SANE supports can be used, but **only the Canon DR-C125 has been
tested**, with the Mac app on Apple silicon. Every other scanner is marked *untested* in the
app: it should scan, but it might not work, or might need settings changed (see
[Other scanners](#other-scanners)). Linux and the container are tested automatically on every
change (with a stand-in scanner), but not yet with a real scanner. Reports of how your scanner
and setup go are very welcome, [as an issue](../../issues).

## What it does

- Scans one or both sides from a document feeder, or a page at a time from a flatbed, in
  colour, grey or black and white, at 150 to 600 dpi (or the nearest the scanner offers).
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
- Keeps everything on your computer (or server) until Paperless confirms it, so a failed
  upload loses nothing.

Paperless does the text recognition; Scan Station sends the page images in a PDF.

## Run it in Docker or Podman

The container runs the browser version on your server, behind a password, so you can use it
from any device on your network. The scanner plugs into the server (or is a network scanner).

1. Add the service to your Paperless stack. [`compose.example.yaml`](compose.example.yaml) is a
   starting point:

   ```yaml
   scan-station:
     image: ghcr.io/benboffie/scan-station:latest
     restart: unless-stopped
     ports:
       - "8765:8765"
     environment:
       SCANSTATION_PAPERLESS_URL: http://paperless:8000
       SCANSTATION_TOKEN: ${PAPERLESS_TOKEN}
       SCANSTATION_PASSWORD: ${SCANSTATION_PASSWORD}
     volumes:
       - ./scan-station:/data
     devices:
       - /dev/bus/usb:/dev/bus/usb
   ```

2. Set `PAPERLESS_TOKEN` (from Paperless: your name at the top right, then *My Profile*) and a
   `SCANSTATION_PASSWORD` of your choice, as stack variables or in an `.env` file.
3. Open `http://your-server:8765`, log in, and check the scanner shows as ready.

| Variable | What it does |
| --- | --- |
| `SCANSTATION_PASSWORD` | The login password. Required. `SCANSTATION_PASSWORD_FILE` reads it from a file (Docker secrets) |
| `SCANSTATION_TOKEN` | Your Paperless API token. `SCANSTATION_TOKEN_FILE` reads it from a file |
| `SCANSTATION_PAPERLESS_URL` | Paperless's address as the container reaches it. When set, it cannot be changed from Settings, so someone with the login cannot send your token elsewhere. Without it, set the address in Settings |
| `SCANSTATION_HTTPS` | `1` when you reach it over HTTPS, so the login cookie is only sent over HTTPS |
| `SCANSTATION_NO_LOGIN` | `1` turns the login off, only for a reverse proxy that already asks for one |

**Keep it on your own network.** Anyone who logs in can scan and upload to your Paperless with
your token. Reach it from outside through a VPN (Tailscale, WireGuard) or a reverse proxy with
HTTPS, never by opening the port to the internet. Ten wrong passwords in ten minutes pause
logins for everyone for ten minutes.

**Install it on your phone or computer:** open it in the browser and choose *Add to Home Screen*
(Safari on iPhone) or *Install app* (Chrome, Edge). Browsers only offer this over HTTPS, so it
needs a reverse proxy or Tailscale's HTTPS, not a plain `http://` address.

**The scanner:** a USB scanner must be plugged into the server and passed through with
`devices`. Check it is seen with `docker exec scan-station scanimage -L`. If it is listed on the
server but not in the container, it is usually permissions: the container runs as user 1000 in
the `scanner` and `lp` groups, and the USB device on the server must be readable by one of
those. Adding `group_add: ["<the device's group id>"]`, or as a last resort `user: "0:0"`, fixes
it. Network scanners that use eSCL or WSD (most recent network printers and scanners) are found
through `sane-airscan`, which is included. Like everything but the DR-C125, these are untested.

**Data:** documents waiting to upload, settings and the login key live in `/data`. If you bind a
folder there, it must be writable by user 1000 (or set `user:` to match the folder's owner).

**Updating:** pull the new image (`docker compose pull`, or *Re-pull image* when updating the
stack in Portainer) and restart. Documents waiting to upload are kept in `/data`.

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

To update, quit the app and replace it with the new one from [Releases](../../releases). Your
settings, token and any documents not yet uploaded are kept.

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

Settings and documents are kept in `~/.local/share/scan-station/` on Linux. To update, run
`git pull` in the `scan-station` folder and start it again.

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
| `scanner` | The scanner to use, as `backend\|model` (Settings lists them). Empty: a tested one if connected, else the first SANE finds |
| `scanner_profiles` | Tuning for particular scanners, matched on SANE's device name and model. Each has `match` (a regular expression), `name`, `tested`, `full_length` (scan the scanner's full length and trim the background after) and `settings`, applied under your own. Only the DR-C125 has one |
| `keychain_service`, `keychain_account` | Where the token is kept in the Keychain |
| `defaults` | Scan settings on first use; after that the app remembers your last choice |
| `rotate_degrees` | Turn every page as it arrives. 0 by default; the DR-C125's profile sets 180, as it delivers pages upside down |
| `trim_background` | Scans run the scanner's full length, then the flat background past the paper, and the paper's shadow line, are cut off. At least 50 mm of page is always kept |
| `background` | The scanner background's grey level and tolerance. Trimming and edge-based deskew only run when the top of a scan matches it |
| `auto_crop` | The SANE driver's own crop (`--swcrop`). Off: on the DR-C125 it cut into the page |
| `colour.correction`, `colour.gamma`, `colour.gain` | A curve for each of red, green and blue, off (all 1) by default. The DR-C125 reads green low in the mid-tones (greys come out magenta, yellows orange); its profile corrects that. Below 1 lifts a channel's mid-tones |
| `colour.saturation`, `colour.brightness` | 1 is as scanned |
| `deskew` | Straighten pages from the slope of the paper's top edge against the background, or from the text lines if no edge is found. The SANE driver's own deskew is always off: on the DR-C125 it cut about 12 mm off the bottom of every page |
| `double_feed_detection` | Stop if two sheets go through together |
| `blank_page` | A page with less than `max_dark_percent` dark pixels (darker than `dark_threshold` of 255, ignoring `ignore_margin_percent` at each edge) is marked blank |
| `jpeg_quality` | Compression of colour and grey pages in the PDF. Black and white stays lossless |

## Other scanners

Scan Station uses whichever scanner SANE lists (pick one under **Settings > Scanner** if you
have several). It reads the scanner's own options (`scanimage -A`) and only sends the ones it
accepts, and it offers only the sides that scanner can do: both sides or front only from a
feeder, or a page at a time from a flatbed.

Scanners other than the DR-C125 are **untested**, and the app says so. Things that might
need attention:

- **Pages upside down or sideways:** set **Turn pages on arrival** in Settings.
- **Colours off:** colour strength and brightness are in Settings; the per-channel curves
  (`colour.gamma`, `colour.gain`) can be set by hand in the settings file.
- **A grey strip past the paper, or a long blank tail:** background trimming only happens on
  scanners whose background matches `background.grey`, and only the DR-C125's profile scans
  past the end of the page. Measure your scanner's background and set `background.grey`.
- **An option the scanner refuses:** the error from `scanimage` is shown. Please report it.
- **Not found at all:** `scanimage -L` should list it; if not, check the
  [SANE supported devices list](http://www.sane-project.org/sane-supported-devices.html)
  and, on Linux, the scanner permissions above.

If your scanner works, or needs particular settings, please [open an issue](../../issues)
with its `scanimage -L` line and what you changed, so it can get a profile and be listed as
tested. `SCANSTATION_DEVICE` forces a particular device name, for troubleshooting.

## Where files go

`~/Library/Application Support/scan-station/` on a Mac, `~/.local/share/scan-station/` on Linux,
`/data` in the container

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
  In the container, `docker logs scan-station`.
- **Container login fails or says Forbidden:** log in over the same address you use for the
  app. With `SCANSTATION_HTTPS=1`, logging in only works over `https://`.
- **Scanner not found in the container:** see *The scanner* under
  [Run it in Docker or Podman](#run-it-in-docker-or-podman).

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
stand-in scanner and a stand-in Paperless, [`tools/server_test.py`](tools/server_test.py)
tests the container's login, and [`tools/review_test.py`](tools/review_test.py) keeps fixed
bugs fixed. GitHub runs them on Linux and macOS, and builds and tests the container, on every
push. [`tools/demo.py`](tools/demo.py) runs the app with made-up documents.

`SCANSTATION_DATA` keeps test documents apart from real ones, and `SCANSTATION_PORT` runs a
test copy beside the real one. [`tools/make_test_page.py`](tools/make_test_page.py) makes a
printable A4 page with rulers, for checking edges and margins on a real scanner.

## Licence

[MIT](LICENSE).

Scan Station runs SANE's `scanimage` as a separate program. The Mac app and the Linux version
do not include SANE, which you install yourself (SANE is GPL-licensed). The container image is
built on Debian and includes Debian's SANE packages (`sane-utils`, `libsane1`, `sane-airscan`)
and Python, each under its own licence (SANE's is the GPL); their licence texts are in the
image under `/usr/share/doc`, and their source is available from
[Debian](https://sources.debian.org/).

The Mac app bundles Python and the libraries it uses, all under open-source licences
(mostly MIT, BSD and Apache; certifi and pikepdf are MPL-2.0; img2pdf is LGPL-3.0). Their
licence texts are in `Scan Station.app/Contents/Resources/THIRD_PARTY_LICENSES.txt`,
generated at build time by [`tools/third_party_licences.py`](tools/third_party_licences.py).
