"""Finding SANE scanners and building a scanimage command from what each one accepts.

Every scanner SANE lists can be used. Its options come from `scanimage -d <device> -A`, and
only options it accepts are passed, so one scanner's extras (the DR-C125's double-feed
sensor, say) never break another. Scanners without a tested profile are marked untested.
"""

import re
import subprocess
import time

# ---------------------------------------------------------------- finding scanners

DEVICE_LINE = re.compile(r"device `([^']+)' is a (.+)")


def list_devices(scanimage):
    """[(name, description)] for every scanner SANE can see."""
    out = subprocess.run([scanimage, "-L"], capture_output=True, text=True, timeout=60).stdout
    return [(name, desc.strip()) for name, desc in DEVICE_LINE.findall(out)]


def scanner_key(name, description):
    """A name for a scanner that survives replugging: the backend and the model, not the
    USB address (which changes each time)."""
    return f"{name.split(':', 1)[0]}|{description}"


def choose(devices, wanted="", profiles=()):
    """The scanner to use: the one chosen in Settings if it is here, else the first with a
    tested profile, else the first listed."""
    if wanted:
        for name, desc in devices:
            if scanner_key(name, desc) == wanted:
                return name, desc
    for name, desc in devices:
        if profile_for(name, desc, profiles).get("tested"):
            return name, desc
    return devices[0] if devices else (None, None)


def profile_for(name, description, profiles):
    """The first profile whose `match` (a regular expression) matches "<device> <description>"."""
    text = f"{name} {description}"
    for profile in profiles:
        if re.search(profile.get("match", "$^"), text, re.I):
            return profile
    return {}


# ---------------------------------------------------------------- reading a scanner's options

OPTION_LINE = re.compile(r"^\s{4}(--?[A-Za-z0-9][\w-]*)(\[=\((?P<bool>[^)]*)\)\])?(?:\s(?P<rest>.*))?$")


def parse_options(text):
    """Options from `scanimage -A`, as {name: {"values", "range", "active", "settable"}}.

    Option lines look like:
        --source ADF Front|ADF Back|ADF Duplex [ADF Front]
        --resolution 50..600dpi (in steps of 1) [600]
        -x 0..215.9mm [215.9]
        --swdeskew[=(yes|no)] [no]
        --brightness -127..127 [inactive]
    """
    options = {}
    for line in text.splitlines():
        m = OPTION_LINE.match(line)
        if not m:
            continue
        name = m.group(1).lstrip("-")
        rest = (m.group("rest") or "").strip()
        flags = re.findall(r"\[([^\[\]]*)\]", rest)
        body = re.sub(r"(\s*\[[^\[\]]*\])+\s*$", "", rest).strip()
        info = {"values": None, "range": None, "active": "inactive" not in flags,
                "settable": "read-only" not in flags, "bool": m.group("bool") is not None}
        body = re.sub(r"\s*\(in steps of [^)]*\)", "", body)
        rng = re.fullmatch(r"(-?[\d.]+)\.\.(-?[\d.]+)\s*([a-z%]*)", body)
        if rng:
            info["range"] = (float(rng.group(1)), float(rng.group(2)))
        elif "|" in body or (body and not body.startswith("<")):
            values = [v.strip() for v in body.split("|")]
            # A unit on the last value applies to all: 75|150|300dpi
            unit = re.search(r"[a-z%]+$", values[-1]) if re.fullmatch(r"[\d.]+[a-z%]*", values[-1]) else None
            if unit:
                values = [v[: -len(unit.group())] if v.endswith(unit.group()) else v for v in values]
            info["values"] = values
        options[name] = info
    return options


# Read-only sensor options that some drivers give for a scanner's scan button. The DR-C125's
# (canon_dr) is "start": "Big green or small 1 button".
BUTTONS = ("start", "scan", "button-1", "button")


def pressed(text):
    """True if `scanimage -A` output shows a scan button held down."""
    return any(re.search(rf"^\s+--{name}\[=\(yes\|no\)\] \[yes\]", text, re.M) for name in BUTTONS)


def has_button(text):
    return any(re.search(rf"^\s+--{name}\[=\(yes\|no\)\] \[(yes|no)\]", text, re.M) for name in BUTTONS)


_cache = {}


def device_options(scanimage, device):
    """The device's options, cached for 10 minutes (reading them takes a second or two)."""
    hit = _cache.get(device)
    if hit and time.time() - hit[0] < 600:
        return hit[1]
    out = subprocess.run([scanimage, "-d", device, "-A"], capture_output=True, text=True, timeout=60)
    options = parse_options(out.stdout)
    if out.returncode == 0 and options:  # a busy or unplugged scanner is asked again next time
        _cache[device] = (time.time(), options)
    return options


def usable(options, name):
    o = options.get(name)
    return bool(o and o["active"] and o["settable"])


# ---------------------------------------------------------------- choosing values

MODE_WORDS = {
    "Color": ["color", "colour", "24bit color", "rgb"],
    "Gray": ["gray", "grey", "grayscale", "greyscale", "true gray", "8bit gray"],
    "Lineart": ["lineart", "line art", "binary", "black & white", "black and white", "monochrome", "bw"],
}


def pick_mode(options, mode):
    values = (options.get("mode") or {}).get("values") or []
    for word in MODE_WORDS[mode]:
        for v in values:
            if v.lower() == word:
                return v
    for word in MODE_WORDS[mode]:
        for v in values:
            if word in v.lower():
                return v
    return None


def pick_source(options, source):
    """Map Scan Station's sources (ADF Duplex, ADF Front, Flatbed) to the device's names."""
    values = (options.get("source") or {}).get("values") or []
    low = [v.lower() for v in values]
    if source == "ADF Duplex":
        cands = [v for v, l in zip(values, low) if "duplex" in l]
    elif source == "ADF Front":
        cands = [v for v, l in zip(values, low) if ("adf" in l or "feeder" in l or "adf" in l.replace(" ", ""))
                 and "duplex" not in l and "back" not in l]
        cands = [v for v in cands if "front" in v.lower()] or cands
    else:
        cands = [v for v, l in zip(values, low) if "flatbed" in l or "platen" in l]
    return cands[0] if cands else None


def sources_offered(options):
    """Which of Scan Station's sources this device can do."""
    if not (options.get("source") or {}).get("values"):
        return ["Flatbed"]  # no source option: a plain flatbed
    return [s for s in ("ADF Duplex", "ADF Front", "Flatbed") if pick_source(options, s)] \
        or ["Flatbed"]  # names this app doesn't know: let the scanner use its own choice


def pick_resolution(options, dpi):
    o = options.get("resolution") or {}
    if o.get("values"):
        nums = [float(v) for v in o["values"] if re.fullmatch(r"[\d.]+", v)]
        if nums:
            return int(min(nums, key=lambda v: abs(v - dpi)))
    if o.get("range"):
        lo, hi = o["range"]
        return int(max(lo, min(hi, dpi)))
    return dpi


def clamp(options, name, value):
    o = options.get(name) or {}
    if o.get("range"):
        lo, hi = o["range"]
        return max(lo, min(hi, value))
    return value


def max_of(options, name, default):
    o = options.get(name) or {}
    return o["range"][1] if o.get("range") else default


def build_args(scanimage, device, options, settings, width, length, pattern, extras):
    """The scanimage command for one load. `extras` are option names from the scanner's
    profile with values (e.g. {"swdeskew": "no"}); each is only passed if the device has it.
    Returns (args, problem): problem is a message if the device cannot do what was asked."""
    args = [scanimage, "-d", device]
    source = settings["source"]
    if (options.get("source") or {}).get("values"):
        name = pick_source(options, source)
        # Flatbed with source names this app doesn't know: the scanner uses its own choice, one page.
        if not name and (source != "Flatbed" or sources_offered(options) != ["Flatbed"]):
            return None, ("This scanner can't scan " + {"ADF Duplex": "both sides from the feeder",
                          "ADF Front": "from a feeder", "Flatbed": "from a flatbed"}[source]
                          + ". Pick another option under Sides.")
        if name:
            args += ["--source", name]
    elif source != "Flatbed":
        return None, "This scanner has no document feeder. Choose Flatbed under Sides."
    if usable(options, "mode"):
        mode = pick_mode(options, settings["mode"])
        if not mode:
            return None, ("This scanner can't scan in " + {"Color": "colour", "Gray": "greyscale",
                          "Lineart": "black and white"}[settings["mode"]] + ". Pick another option under Colour.")
        args += ["--mode", mode]
    if usable(options, "resolution"):
        args += ["--resolution", str(pick_resolution(options, settings["resolution"]))]
    # Paper size: the page options (feeder scanners) first, then the scan area.
    if usable(options, "page-width"):
        args += ["--page-width", f"{clamp(options, 'page-width', width):g}"]
    if usable(options, "page-height"):
        args += ["--page-height", f"{clamp(options, 'page-height', length):g}"]
    for opt, value in (("l", 0), ("t", 0), ("x", width), ("y", length)):
        if usable(options, opt):
            args += [f"-{opt}", f"{clamp(options, opt, value):g}"]
    for opt, value in extras.items():
        if usable(options, opt):
            args.append(f"--{opt}={value}" if options[opt]["bool"] else f"--{opt}")
            if not options[opt]["bool"]:
                args.append(str(value))
    args += ["--format=png", f"--batch={pattern}"]
    if source == "Flatbed":
        args.append("--batch-count=1")  # a flatbed has one page to give
    return args, ""
