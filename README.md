# Scan Station for Paperless-ngx

Scan Station runs your scanner through [SANE](http://www.sane-project.org/), lets you check and
tidy the pages, and uploads each document to [Paperless-ngx](https://docs.paperless-ngx.com/) as
one PDF. It also turns a phone photo of a page into a clean scan.

Run it one of three ways:

- **In a container next to Paperless.** Use it from a browser on any device on your network,
  behind a password. The scanner plugs into the server.
- **As a Mac app** (Apple silicon). The scanner plugs into the Mac.
- **On Linux**, in the browser on that computer.

Free and open source. Not made by or affiliated with the Paperless-ngx project.

![Three bills scanned in one go, one per sheet, with the blank backs left out](docs/screenshots/main.png)

**Tested scanners:** only the Canon DR-C125, in the Mac app and in the container on a Synology
NAS. Any SANE scanner should work, since Scan Station only uses the options a scanner reports,
but others are untested and the app says so. See [Other scanners](#other-scanners).

## What it does

- Scans from a feeder (one or both sides) or a flatbed, in colour, grey or black and white, at
  150 to 600 dpi.
- Takes a phone photo instead: finds the paper's edges, squares it up and whitens the background.
- Scans long documents in several loads, and splits a pile into documents: every 1 to 4 sheets,
  at blank separator sheets, or at `PATCHT` barcode sheets.
- Cuts several receipts on the flatbed into a document each.
- Turns, straightens and trims pages, leaves out blank backs (kept, in case it's wrong), paints
  out punched holes, saves colourless colour scans as greyscale, and can fade show-through.
- Lets you rotate, crop, reorder, rescan, leave out, split and merge pages before uploading.
- Sets title, date, correspondent, document type and tags from your Paperless lists, per
  document or for several at once. Blank fields are left for Paperless to work out.
- Saves presets for scans you do often, and can start a scan from the scanner's own button.
- Warns before uploading what looks like a rescan of something already uploaded.
- Deletes nothing until Paperless confirms it has the document.

Paperless does the text recognition (OCR). Scan Station sends it the page images in a PDF.

## Run it in a container

1. Add it to your Paperless stack. [`compose.example.yaml`](compose.example.yaml) has comments;
   this is the gist:

   ```yaml
   scan-station:
     image: ghcr.io/benboffie/scan-station:latest
     container_name: scan-station
     restart: unless-stopped
     # user: "0:0"   # needed on Synology, where only root can open USB devices
     ports:
       - "8765:8765"
     environment:
       SCANSTATION_PAPERLESS_URL: http://paperless:8000
       SCANSTATION_TOKEN: your-paperless-api-token   # Paperless: your name, top right, My Profile
       SCANSTATION_PASSWORD: choose-a-password        # for logging in to Scan Station
     volumes:
       - ./scan-station:/data
       - /dev/bus/usb:/dev/bus/usb
     device_cgroup_rules:
       - "c 189:* rmw"
   ```

2. Replace the token and password placeholders. (To keep them out of the compose file, use
   `${VARIABLES}` with Portainer stack variables or an `.env` file.)
3. If Paperless has `PAPERLESS_URL` set, it refuses `http://paperless:8000` with
   "400 Bad Request". Add `PAPERLESS_ALLOWED_HOSTS: paperless` to Paperless's own settings.
4. Open `http://your-server:8765`, log in, and check the scanner shows as ready:

   ```bash
   docker exec scan-station scanimage -L
   ```

5. If you open Paperless at a different address (say `https://paperless.example.com`), set it
   in Settings under **Address you open Paperless at**, or with
   `SCANSTATION_PAPERLESS_LINK_URL`, so **Open in Paperless** links work.

| Variable | Purpose |
| --- | --- |
| `SCANSTATION_PASSWORD` | Login password. Required. `SCANSTATION_PASSWORD_FILE` reads it from a file (a Docker secret) |
| `SCANSTATION_TOKEN` | Paperless API token. `SCANSTATION_TOKEN_FILE` reads it from a file |
| `SCANSTATION_PAPERLESS_URL` | Where the container reaches Paperless. Set here, it's locked in Settings so nobody with the login can send your token elsewhere |
| `SCANSTATION_PAPERLESS_LINK_URL` | The address your browser opens Paperless at, for **Open in Paperless** |
| `SCANSTATION_HTTPS` | `1` if you reach it over HTTPS, so the login cookie is HTTPS only |
| `SCANSTATION_NO_LOGIN` | `1` turns the login off. Only behind a reverse proxy that asks for one |
| `SCANSTATION_UPLOAD_ONLY` | `true` or `false` sets [Upload only](#upload-only) and locks it in Settings |
| `SCANSTATION_COPY_DIR` | A mounted folder to keep a copy of every uploaded PDF |

You can leave the URL and token out and enter them in Settings instead. The token is then kept
in the data folder and forgotten if the address changes. If you set the token in compose, set
the URL there too.

**Keep it on your own network.** Anyone who logs in can upload to Paperless with your token.
For access away from home, use a VPN (Tailscale, WireGuard) or a reverse proxy with HTTPS. Ten
wrong passwords in ten minutes pauses all logins for ten minutes.

**Install as an app:** *Add to Home Screen* (Safari) or *Install app* (Chrome, Edge). Browsers
only offer this over HTTPS.

### USB scanners

`/dev/bus/usb` is mounted as a folder with the `device_cgroup_rules` line (189 is Linux's USB
device number) rather than `devices:`, so a scanner that's replugged or switched off and on is
still seen.

If the server sees the scanner but the container doesn't, it's permissions. The container runs
as user 1000 in the `scanner` and `lp` groups. If `docker exec -u 0 scan-station scanimage -L`
finds it but the same command without `-u 0` doesn't, add `group_add: ["<device group id>"]` or
run as `user: "0:0"`. **On Synology, use `user: "0:0"`**: its USB devices belong to root only.

The image sets `SANE_USB_WORKAROUND=1`. Without it, on Synology, the scanner answered the first
search after power-on, then "Pipe error" until it was power-cycled.

Network scanners using eSCL or WSD should work through the included `sane-airscan` (untested).

### Data and updates

Settings, the login key and documents waiting to upload live in `/data`. A bound folder must be
writable by user 1000, or by whatever `user:` you set.

To update, pull the new image (`docker compose pull`, or *Re-pull image* in Portainer) and
restart. Anything waiting to upload is kept.

## Install on a Mac

Apple silicon only.

1. Install SANE with [Homebrew](https://brew.sh), plug in and switch on the scanner, and check
   SANE sees it:

   ```bash
   brew install sane-backends
   scanimage -L
   ```

   For barcode splitting, also `brew install zbar`.

2. Download the zip from [Releases](../../releases), unzip it, and move `Scan Station.app` to
   Applications. It isn't notarised, so the first time, right-click it and choose **Open**, or
   go to **System Settings > Privacy & Security** and click **Open Anyway**.
3. Settings opens. Enter your Paperless address and API token and press **Test connection**.
   The token is stored in your Keychain.

To update, quit and replace the app with the new one. Settings and unsent documents are kept.

## Install on Linux

1. Install SANE, Python and the keyring tool (Debian or Ubuntu shown; on Fedora,
   `sane-backends python3 libsecret git`; on Arch, `sane python libsecret git`):

   ```bash
   sudo apt install sane-utils python3-venv libsecret-tools git
   ```

2. Check `scanimage -L` finds the scanner without `sudo`. If not, on Debian or Ubuntu run
   `sudo usermod -aG scanner $USER` and log back in. Other distributions use udev rules (see
   the [SANE Linux notes](http://www.sane-project.org/README.linux.html)).
3. Download and start it:

   ```bash
   git clone https://github.com/BenBoffie/scan-station.git
   cd scan-station
   ./scan-station
   ```

   The first run sets up a Python environment and opens http://127.0.0.1:8765, reachable from
   that computer only. Keep the terminal open.
4. Enter your Paperless address and token in Settings. The token goes in your desktop keyring.
   Without a keyring, start it with `SCANSTATION_TOKEN=your-token ./scan-station`.

To update, `git pull` and start it again. For barcode splitting, `sudo apt install zbar-tools`.

## Using it

1. Load the feeder and press **Scan new document**. For a long document, load the next stack
   and choose **Scan more into document N** from the arrow beside the Scan button.
2. Check the pages. Hover over a page (or look at its corner on a phone) to rotate it, leave it
   out or split there. Click it for a larger view with crop and rescan. Keys: arrows move, R
   rotates, X leaves out, C crops, Esc closes. Drag to reorder.
3. Add details on the right if you like. They save as you type.
4. For a pile of separate documents, press **Change** under the Scan button and pick a
   **New documents** option before scanning: one per 1 to 4 sheets, split at blank sheets, or
   split at barcode sheets. The ✂ button on a page splits anything that ended up joined.
5. Press **Upload all** or **Upload this document**, or tick several documents to edit,
   upload or discard them together.

**Presets.** Set the options and details, then **+ Save as preset**. Choosing a preset sets the
scan options and puts its details on each new document. Change an option and it's marked
**(edited)**: **Update** saves it, **Undo changes** reverts. **Default** can't be deleted, but
saving a preset named Default replaces it. Presets are shared between devices.

**Scanner button.** Turn it on in Settings and pick which preset it uses. It's off by default
because Scan Station has to keep polling the scanner while it's on.

**Photos.** Choose **Photo as a new document** from the arrow beside the Scan button (with no
scanner connected, the Scan button does this). Lay the page on a darker surface with the whole
page in shot. Photos are shrunk to about 3000 pixels before sending. If the edges can't be
found, the whole photo is kept and you can crop it with **C**.

**Fixing a page.** Open it and press **Rescan**, or **More > Replace with a photo**.

**Several receipts.** Lay them on the flatbed with gaps, scan with the lid open (or a dark sheet
over them), open the page and choose **More > Separate items**. Doesn't work on photos yet.

**Duplicate warning.** Before uploading, the first page is compared with the first pages of
your last 500 uploads. A letter where only a date changed can set it off, so it only asks.

**Copies.** **Download PDF** is in a document's ⋯ menu. To keep a copy of every upload, set a
folder in Settings (or `SCANSTATION_COPY_DIR` in the container).

## Settings

Settings has four sections: Paperless, Scanner, Clean-up and Uploading. Changes apply from the
next scan. Your changes are saved in `config.json` in the [data folder](#where-files-go), on top
of the built-in [`config.json`](config.json). You can edit it by hand; nested settings merge key
by key, so `{"colour": {"saturation": 0.9}}` changes just that value.

| Setting | What it does |
|---|---|
| `paperless_url`, `paperless_link_url` | Paperless's address, and the one your browser uses if different |
| `scanner` | Which scanner, as `backend\|model`. Empty: a tested scanner if plugged in, else the first found |
| `scanner_profiles` | Per-model tuning (`match`, `name`, `tested`, `full_length`, `settings`). Only the DR-C125 has one |
| `defaults` | Starting scan options. After that it remembers your last choices |
| `rotate_degrees` | Turns every page. The DR-C125 profile sets 180, as it delivers pages upside down |
| `background` | The scanner background's grey level and tolerance, used for trimming and straightening |
| `auto_crop` | The driver's own crop. Off: on the DR-C125 it cut into the page |
| `colour` | Per-channel `gamma` and `gain`, plus `saturation` and `brightness`. 1 is as scanned |
| `deskew` | Straightens pages from the paper's top edge, or the text lines |
| `double_feed_detection` | Stops if two sheets feed together |
| `blank_page` | What counts as blank, and `leave_out` to leave blank pages out of the upload |
| `punch_holes.remove` | Paints out punched holes. On |
| `show_through` | `remove` fades print showing through thin paper (`strength` 30). Off, as it also fades faint print |
| `grey_when_colourless` | Saves colour scans with no real colour as greyscale |
| `barcode_split.string` | Separator barcode text. `PATCHT`, as in Paperless |
| `scanner_button` | `enabled`, and the `preset` it uses |
| `duplicate_warning` | Asks before uploading a likely duplicate. On |
| `upload_only` | Hides correspondent, document type and tags. Off. See [Upload only](#upload-only) |
| `copy_folder` | Folder for copies of uploads (Mac and Linux; the container uses `SCANSTATION_COPY_DIR`) |
| `jpeg_quality` | Compression for colour and grey pages. Black and white is lossless |

## Paperless permissions

The token can belong to a Paperless user with limited permissions. Set them in Paperless under
Users & Groups.

| Permission | What Scan Station uses it for | Without it |
|---|---|---|
| Document: Add | Uploading | Nothing uploads |
| PaperlessTask: View | Confirming Paperless has the document before deleting the local PDF | Uploads work, but each PDF stays in the outbox and the document stays at "can't confirm" |
| UISettings: View | Test connection names the user and checks the two permissions above | Test connection can't check them; upload a test page instead |
| Tag, Correspondent, DocumentType: View | The pick lists | That field is hidden; set it in Paperless later |

### Upload only

If you sort documents in Paperless, turn on **Upload only** in Settings, Paperless. Scan Station
then hides correspondent, document type and tags, never asks Paperless for them, and doesn't send
any that a preset or an earlier draft has saved. Title and date stay. The token's user needs only
Document: Add and PaperlessTask: View. The local PDF is still kept until Paperless confirms it
has the document.

### Whose tasks it sees

Paperless shows a user without staff status only their own tasks, so PaperlessTask: View doesn't show
other people's documents. This was checked against the Paperless-ngx source; older versions of
Paperless may need more.

## Other scanners

Pick a scanner under **Settings > Scanner** if you have more than one. Scan Station only uses
options the scanner reports (`scanimage -A`) and only offers the sides it supports.

- **Pages upside down or sideways:** change **Rotate pages on arrival** in Settings.
- **Colours off:** adjust colour strength and brightness, or `colour.gamma` and `colour.gain`
  in the settings file.
- **Grey strip past the paper:** set `background.grey` to match your scanner's background.
- **Not found:** check `scanimage -L` and the
  [SANE supported devices](http://www.sane-project.org/sane-supported-devices.html) list.
  `SCANSTATION_DEVICE` forces a device name.

If yours works, or needs changes to work, [open an issue](../../issues) with its
`scanimage -L` line and what you changed, so it can get a profile.

## Where files go

- Mac: `~/Library/Application Support/scan-station/`
- Linux: `~/.local/share/scan-station/`
- Container: `/data`

Inside: `config.json` (settings), `presets.json`, `draft/` (documents in progress, deleted once
Paperless accepts them), `sent/` (small copies of recent first pages, for the duplicate
warning) and `outbox/` (PDFs waiting on Paperless; one left there means Paperless rejected it,
and the app says why).

## Troubleshooting

- **Scanner not found:** check it's on and plugged in, then `scanimage -L`. In the container,
  see [USB scanners](#usb-scanners).
- **Jam or double feed:** pages before it are kept. Clear it, reload the rest and choose
  **Scan more into document N**.
- **Can't load lists from Paperless:** press **Test connection** in Settings.
- **400 Bad Request:** see step 3 of [Run it in a container](#run-it-in-a-container).
- **Can't log in, or Forbidden:** use the same address you log in at. With
  `SCANSTATION_HTTPS=1`, login only works over `https://`.
- **Photo cut off or skewed:** use a darker surface, get the whole page in, avoid glare.
- **More detail:** `docker logs scan-station`, or run `./scan-station` from the code and watch
  the terminal.

## Development

Needs Python 3.12 or later and SANE. CI runs on Python 3.12 and 3.14, Linux and macOS.

```bash
./scan-station                               # browser version; creates .venv
.venv/bin/pip install -r requirements.txt    # Mac app extras (pywebview, PyInstaller)
packaging/build.sh                           # builds dist/Scan Station.app
```

The Mac app and browser version share a data folder; run one at a time. To work without a
scanner:

```bash
SCANSTATION_SCANIMAGE=tools/fake_scanimage.py SCANSTATION_DATA=/tmp/scan-test SCANSTATION_PORT=8766 .venv/bin/python app.py
```

Tests and helpers are in [`tools/`](tools): `smoke_test.py` (end to end), `server_test.py`
(container login), `review_test.py` (regressions), and `demo.py` (made-up documents, as in the
screenshot).

Built with Claude Code: Claude wrote most of the code, and I decided what it should do and
tested it on real paperwork.

## Licence

[MIT](LICENSE). Scan Station runs SANE's `scanimage` as a separate program. The Mac and Linux
versions don't include SANE (GPL). The container image includes Debian's SANE, sane-airscan,
zbar and Python, under their own licences, with texts in `/usr/share/doc` and source at
[Debian](https://sources.debian.org/). The Mac app bundles Python libraries (mostly MIT, BSD or
Apache; certifi and pikepdf MPL-2.0; img2pdf LGPL-3.0), listed in
`Scan Station.app/Contents/Resources/THIRD_PARTY_LICENSES.txt`.
