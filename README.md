# Scan Station for Paperless-ngx

I bought a Canon DR-C125 to finally get through the pile of paper on my desk, then found out
Canon has no driver for Apple silicon Macs, and the scanning apps that do work wanted a
subscription. So I built my own.

Scan Station drives your scanner through [SANE](http://www.sane-project.org/) (the open-source
scanner drivers Linux uses, which also run on a Mac), lets you check and tidy up the pages, and
sends each document to [Paperless-ngx](https://docs.paperless-ngx.com/) as one PDF.

You can run it three ways:

- **In your Docker stack, next to Paperless.** You use it from the browser on any phone or
  computer, behind a password, and can install it like an app. The scanner plugs into the
  server, or for a single page, just take a photo of it with your phone.
- **As a Mac app.** The scanner plugs into the Mac.
- **On Linux.** It runs in your browser on that computer.

It's free and open source, and it isn't made by or affiliated with the Paperless-ngx project.

![Three bills scanned in one go, one per sheet, with the blank backs left out](docs/screenshots/main.png)

<p>
<img src="docs/screenshots/page.png" width="49%" alt="A page opened full size, with crop and rotate">
<img src="docs/screenshots/settings.png" width="49%" alt="Settings: Paperless address, token and scanner choice">
</p>

*The screenshots use made-up documents. `python tools/demo.py` runs the same demo.*

### A word on scanners

It should work with any scanner SANE supports, but **I've only tested it with my Canon
DR-C125**, using the Mac app. Any other scanner shows an "untested" notice in the app. Scan
Station asks each scanner what options it has and only uses those, so there's a fair chance
yours will just work, but it might not, or it might need a setting or two changed (see
[Other scanners](#other-scanners)).

The Linux version and the container get tested automatically on every change, but with a
pretend scanner, not a real one. If you try it, I'd love to hear how it went, good or bad.
[Open an issue](../../issues) and let me know.

## What it does

- Scans one or both sides from a document feeder, or a page at a time from a flatbed, in
  colour, grey or black and white, at 150 to 600 dpi (or whatever's closest that your scanner
  can do).
- No scanner handy? Take a photo of the page with your phone instead. Scan Station finds the
  edges of the paper, squares it up and whitens the background so it looks like a scan.
- Long documents can go through in a few loads, and a pile can be split into separate
  documents as it scans: one per sheet (or every 2, 3 or 4 sheets), or wherever you've put a
  blank sheet between them.
- Turns pages the right way up, straightens crooked ones, trims off the scanner background,
  and leaves out blank backs. They're kept, though, in case it gets one wrong.
- Paints out punched holes, so a blank back with two black holes in it still counts as blank.
- You can rotate, crop, reorder and leave out pages, and split or merge documents, before
  anything goes to Paperless.
- Set the title, correspondent, document type and tags for each document, or for a bunch at
  once, from your Paperless lists. Leave them blank and Paperless's own matching fills them in.
- Uploads through the Paperless API and keeps an eye on each upload until Paperless has filed
  it, with a link to the new document.
- Nothing is deleted until Paperless confirms it has the document, so a failed upload doesn't
  lose anything.

Paperless still does the text recognition (OCR). Scan Station just sends it the page images
in a PDF.

## Run it in Docker or Podman

This runs the browser version on your server, behind a password, so you can scan from any
device on your network. The scanner plugs into the server, or you can use a network scanner.
You don't need a scanner at all to use photos from your phone.

1. Add it to your Paperless stack. There's a fuller example in
   [`compose.example.yaml`](compose.example.yaml), but this is the gist:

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

2. Set `PAPERLESS_TOKEN` to a Paperless API token (in Paperless, click your name at the top
   right, then *My Profile*), and `SCANSTATION_PASSWORD` to a password of your choosing. Stack
   variables in Portainer or an `.env` file both work.
3. Open `http://your-server:8765`, log in, and check it says the scanner is ready.

These are the settings you can pass in:

| Variable | What it's for |
| --- | --- |
| `SCANSTATION_PASSWORD` | The login password. Required. Use `SCANSTATION_PASSWORD_FILE` instead to read it from a file, such as a Docker secret |
| `SCANSTATION_TOKEN` | Your Paperless API token. `SCANSTATION_TOKEN_FILE` reads it from a file |
| `SCANSTATION_PAPERLESS_URL` | Where the container can reach Paperless. When it's set here, nobody can change it from the Settings page, so someone who knows the login can't point your token at another server. If you leave it out, set the address in Settings instead |
| `SCANSTATION_HTTPS` | Set to `1` if you reach it over HTTPS, so the login cookie is only ever sent over HTTPS |
| `SCANSTATION_NO_LOGIN` | Set to `1` to turn the login off. Only do this if a reverse proxy in front of it already asks for a login |

### Keep it on your own network

Anyone who logs in can scan and upload to your Paperless using your token, so don't open the
port to the internet. If you want to use it away from home, go through a VPN like Tailscale or
WireGuard, or a reverse proxy with HTTPS. After ten wrong passwords in ten minutes, logins are
paused for ten minutes, for everyone.

### Installing it on your phone or computer

Open it in your browser and choose *Add to Home Screen* (Safari on iPhone) or *Install app*
(Chrome and Edge). Browsers only offer this over HTTPS, so you'll need a reverse proxy or
Tailscale's HTTPS rather than a plain `http://` address.

### Getting the scanner into the container

A USB scanner needs to be plugged into the server and passed through with `devices`, as in the
example. You can check the container sees it with:

```bash
docker exec scan-station scanimage -L
```

If the server lists the scanner but the container doesn't, it's usually permissions. The
container runs as user 1000, in the `scanner` and `lp` groups, and one of those needs to be
able to open the USB device. Adding `group_add: ["<the device's group id>"]` usually sorts it
out, or as a last resort, `user: "0:0"`.

Network scanners that speak eSCL or WSD (most recent network printers and scanners do) should
be found through `sane-airscan`, which is included. Like everything except the DR-C125, that's
untested.

### Data and updates

Documents waiting to upload, your settings and the login key all live in `/data`. If you bind a
folder there, user 1000 needs to be able to write to it, or set `user:` to match whoever owns
the folder.

To update, pull the new image (`docker compose pull`, or tick *Re-pull image* when you update
the stack in Portainer) and restart it. Anything waiting to upload is kept.

## Install on a Mac

1. Install SANE with [Homebrew](https://brew.sh):

   ```bash
   brew install sane-backends
   ```

   Plug in the scanner, switch it on, and check SANE can see it:

   ```bash
   scanimage -L
   ```

2. Download `Scan Station.app` from [Releases](../../releases), unzip it, and move it to your
   Applications folder. Apple hasn't notarised it yet, so the first time you open it, right-click
   it, choose **Open**, then **Open** again. On newer versions of macOS you might need to go to
   **System Settings > Privacy & Security** and click **Open Anyway** instead.

3. Open it and the Settings page comes up. Add your Paperless address (something like
   `https://paperless.example.com`) and an API token (in Paperless, click your name at the top
   right, then **My Profile**, then the copy button next to the token), and press **Test
   connection**. The token goes in your macOS Keychain, never in a file.

To update, quit the app and swap it for the new one from [Releases](../../releases). Your
settings, token and anything you haven't uploaded yet are kept.

## Install on Linux

1. Install SANE, Python and the keyring tool. On Debian or Ubuntu:

   ```bash
   sudo apt install sane-utils python3-venv libsecret-tools git
   ```

   On Fedora it's `sudo dnf install sane-backends python3 libsecret git`, and on Arch,
   `sudo pacman -S sane python libsecret git`.

2. Check SANE can see the scanner as your own user, without `sudo`:

   ```bash
   scanimage -L
   ```

   If it only turns up with `sudo`, add yourself to the `scanner` group (Debian and Ubuntu),
   then log out and back in:

   ```bash
   sudo usermod -aG scanner $USER
   ```

   Other distributions handle this with udev rules from their SANE package. The
   [SANE notes for Linux](http://www.sane-project.org/README.linux.html) have more.

3. Download Scan Station and start it:

   ```bash
   git clone https://github.com/BenBoffie/scan-station.git
   cd scan-station
   ./scan-station
   ```

   The first time, it sets up its own Python environment, then opens http://127.0.0.1:8765 in
   your browser. Only that computer can reach it. Leave the terminal open while you scan.

4. Settings comes up the first time, same as on the Mac. The token goes in your desktop's
   keyring (GNOME Keyring or KWallet), never in a file. If the computer has no keyring, pass
   the token in when you start it instead: `SCANSTATION_TOKEN=your-token ./scan-station`.

Your settings and documents are kept in `~/.local/share/scan-station/`. To update, run
`git pull` in the `scan-station` folder and start it again.

## Using it

1. Load the pages into the feeder the normal way and press **Scan as new document**. (The
   DR-C125 actually delivers pages upside down. Scan Station turns them back for you.)
2. If a document is too long for one load, put the next stack in and press **Scan more into
   document N**. A green edge marks where each load starts.
3. Have a look over the pages. Click one to see it bigger: the arrow keys move between pages,
   R rotates, X leaves the page out, C crops and Esc closes it. Drag a page to move it.
4. Add the details on the right if you want to. They save as you type.
5. Got a pile of separate documents? Pick an option under **New documents** before you scan:
   - **One per sheet** (or every 2, 3 or 4 sheets) when they're all the same length.
   - **Split at blank sheets** when they're not. Put a blank sheet of paper between each
     document. Any sheet that's blank on both sides starts a new document and gets thrown away.
   - If something still ends up joined that shouldn't be, **Split here** on a page fixes it.
6. Press **Upload all** or **Upload this document**. Or tick a few documents and use the
   panel that appears to set their details, upload them or discard them together.

### Photos instead of the scanner

For a single page, it's often quicker to take a photo. Press **Photo as new document** and
your phone offers to take a photo or pick one from your photo library (on a computer, you
pick a picture file). On a phone you can choose several at once from the library, and they
go into one document. **Add a photo to
document N** adds another page to the same document.

For the best result, lay the page flat on something darker than the paper, like a table or
benchtop, with the whole page in the shot. Scan Station finds the paper's edges, straightens
it out, evens out shadows and makes the paper white. If it can't find all four edges (the page
fills the photo, or runs off the side), it keeps the whole photo and tells you, and you can
crop it with **C** in the page view. The **Colour** setting applies to photos too.

The photo is shrunk to about 3000 pixels on your phone before it's sent, so it's quick even
away from home.

If you don't give a document a title, Paperless names it after the file, so Scan Station names
the file after the correspondent and document type (say, "Acme Invoice"), or just "Scan" if
neither is set.

## Settings

The **Settings** button (top right) covers the Paperless address and token, which scanner to
use, turning pages, straightening, double-feed detection, colour correction, colour strength,
brightness, how fussy it is about blank pages, and PDF quality. Changes apply from the next
scan.

They're saved in a `config.json` file in the data folder (see [Where files go](#where-files-go)),
which only holds the things you've changed from the built-in [`config.json`](config.json). You
can also edit that file by hand to change any of the settings below. Nested settings merge one
key at a time, so `{"colour": {"saturation": 0.9}}` changes just that one value.

| Setting | What it does |
|---|---|
| `paperless_url` | Your Paperless address |
| `scanner` | Which scanner to use, as `backend\|model` (Settings lists them). Left empty, it uses a tested scanner if one is plugged in, otherwise the first one SANE finds |
| `scanner_profiles` | Tuning for particular scanners, matched on SANE's device name and model. Each has `match` (a regular expression), `name`, `tested`, `full_length` (scan the scanner's full length and trim the background off afterwards) and `settings`, which sit underneath your own. Only the DR-C125 has one so far |
| `keychain_service`, `keychain_account` | Where the token is kept in the Keychain |
| `defaults` | The scan settings you start with. After that, it remembers your last choices |
| `rotate_degrees` | Turns every page as it comes in. 0 unless a scanner's profile says otherwise; the DR-C125's sets 180 because it delivers pages upside down |
| `trim_background` | The scanner background past the end of the paper, and the paper's shadow line, are cut off. At least 50 mm of page is always kept |
| `background` | The grey level of the scanner's background, and how far off it can be. Trimming and edge-based straightening only happen when the top of a scan matches it |
| `auto_crop` | The SANE driver's own crop (`--swcrop`). Off, because on the DR-C125 it cut into the page |
| `colour.correction`, `colour.gamma`, `colour.gain` | A curve for each of red, green and blue. They do nothing (all 1) unless a profile sets them. The DR-C125 reads green a bit low in the mid-tones, so greys come out magenta and yellows look orange, and its profile corrects that. Below 1 lifts a channel's mid-tones |
| `colour.saturation`, `colour.brightness` | 1 means as scanned |
| `deskew` | Straightens pages using the slope of the paper's top edge against the background, or the lines of text if it can't find an edge. The SANE driver's own deskew is always off, because on the DR-C125 it chopped about 12 mm off the bottom of every page |
| `double_feed_detection` | Stops if two sheets go through together |
| `blank_page` | A page counts as blank if less than `max_dark_percent` of it is dark (darker than `dark_threshold` out of 255), ignoring `ignore_margin_percent` around each edge |
| `punch_holes.remove` | Finds punched holes (round, 4 to 9 mm across, at least two in line 5 to 18 mm in from an edge) and paints them in the paper's colour. On by default; set it to `false` to keep them |
| `jpeg_quality` | How much colour and grey pages are compressed in the PDF. Black and white pages stay lossless |

## Other scanners

Scan Station uses whatever scanner SANE finds. If you've got more than one, pick it under
**Settings > Scanner**. It reads the scanner's own list of options (`scanimage -A`) and only
uses the ones it accepts, and it only offers the sides that scanner can actually do: both
sides or front only from a feeder, or one page at a time from a flatbed.

Anything other than the DR-C125 is untested, and the app tells you so. Things you might run
into:

- **Pages coming out upside down or sideways:** change **Turn pages on arrival** in Settings.
- **Colours look off:** colour strength and brightness are in Settings. The per-channel curves
  (`colour.gamma` and `colour.gain`) can be set by hand in the settings file.
- **A grey strip past the paper, or a long blank bit at the end:** background trimming only
  happens when your scanner's background matches `background.grey`, and only the DR-C125's
  profile scans past the end of the page. Measure your scanner's background and set
  `background.grey` to match.
- **The scanner refuses an option:** you'll see the error from `scanimage`. Please let me know.
- **It isn't found at all:** `scanimage -L` should list it. If it doesn't, check the
  [SANE supported devices list](http://www.sane-project.org/sane-supported-devices.html), and
  on Linux, the permissions step above.

If your scanner works, or needs particular settings to work, please [open an issue](../../issues)
with its `scanimage -L` line and what you changed. Then I can add a profile for it and mark it
as tested. For troubleshooting, `SCANSTATION_DEVICE` forces a particular device name.

## Where files go

- Mac: `~/Library/Application Support/scan-station/`
- Linux: `~/.local/share/scan-station/`
- Container: `/data`

Inside it:

- `config.json` has your settings.
- `draft/` holds the documents you're working on (as full-resolution PNGs) and the queue, in
  `state.json`. A document's pages are deleted once Paperless accepts it, or when you discard it.
- `outbox/` holds each PDF that's been sent, until Paperless says it's done. If a PDF is left in
  there, Paperless couldn't process it (a duplicate, for example), and the app tells you why.

## When something goes wrong

- **Scanner not found:** check it's switched on and plugged in, then try `scanimage -L`. The USB
  address changes every time you replug it, but Scan Station looks it up fresh for each scan.
- **A jam or double feed:** the pages scanned before it are kept. Clear the feeder, put the rest
  back in and press **Scan more**.
- **Could not load lists from Paperless:** try **Test connection** in Settings.
- **Can't log in to the container, or it says Forbidden:** log in at the same address you use
  for the app. With `SCANSTATION_HTTPS=1`, logging in only works over `https://`.
- **A photo comes out cut off or skewed:** the paper needs to stand out from what's under it.
  Try a darker surface, get the whole page in, and avoid strong glare. You can always crop or
  rotate it afterwards.
- **The container can't see the scanner:** see
  [Getting the scanner into the container](#getting-the-scanner-into-the-container).
- **Want more detail?** Run the browser version from a download of the code (see below) and
  errors show up in the terminal. For the container, it's `docker logs scan-station`.

## Building it yourself

It's tested with Python 3.12 and 3.14, and needs SANE (`brew install sane-backends` on a Mac).

```bash
git clone https://github.com/BenBoffie/scan-station.git
cd scan-station
./scan-station            # browser version at http://127.0.0.1:8765; creates .venv first
.venv/bin/pip install -r requirements.txt   # Mac only: adds pywebview and PyInstaller
packaging/build.sh        # Mac only: builds dist/Scan Station.app
```

The Mac app and the browser version share the same data folder, and only one can run at a
time.

### Working without a scanner

[`tools/fake_scanimage.py`](tools/fake_scanimage.py) pretends to be `scanimage` and makes test
pages, so you can work on Scan Station without a scanner. With the project's environment
active (`source .venv/bin/activate`):

```bash
SCANSTATION_SCANIMAGE=tools/fake_scanimage.py SCANSTATION_DATA=/tmp/scan-test SCANSTATION_PORT=8766 python app.py
```

`SCANSTATION_DATA` keeps test documents away from real ones, and `SCANSTATION_PORT` lets a test
copy run alongside the real one.

There are a few test scripts:

- [`tools/smoke_test.py`](tools/smoke_test.py) runs the whole app end to end, with the pretend
  scanner and a pretend Paperless.
- [`tools/server_test.py`](tools/server_test.py) checks the container's login.
- [`tools/review_test.py`](tools/review_test.py) makes sure bugs that have been fixed stay fixed.
- [`tools/fake_photo.py`](tools/fake_photo.py) makes a pretend phone photo of a page (tilted,
  shadowed, warm light) for testing photos.

GitHub runs all of them on Linux and macOS, and builds and tests the container, every time
something changes. [`tools/demo.py`](tools/demo.py) runs the app with made-up documents, and
[`tools/make_test_page.py`](tools/make_test_page.py) makes a printable A4 page with rulers on
it, for checking edges and margins on a real scanner.

## How it was made

I built Scan Station with a lot of help from Claude, Anthropic's AI, through Claude Code.
Claude wrote most of the code. I decided what it should do, tested it on my own scanner and
paperwork, and kept reporting what was wrong until it worked the way I wanted. All the code is
here, so you can see exactly what it does.

## Licence

Scan Station is under the [MIT licence](LICENSE).

It runs SANE's `scanimage` as a separate program. The Mac app and the Linux version don't
include SANE; you install that yourself, and it's GPL-licensed. The container image is built
on Debian and does include Debian's SANE packages (`sane-utils`, `libsane1` and
`sane-airscan`) and Python, each under its own licence (SANE's is the GPL). Their licence texts
are in the image under `/usr/share/doc`, and the source code is available from
[Debian](https://sources.debian.org/).

The Mac app bundles Python and the libraries it uses, which are all open source. Most are MIT,
BSD or Apache licensed; certifi and pikepdf are MPL-2.0, and img2pdf is LGPL-3.0. Their licence
texts are in `Scan Station.app/Contents/Resources/THIRD_PARTY_LICENSES.txt`, which
[`tools/third_party_licences.py`](tools/third_party_licences.py) generates when the app is
built.
