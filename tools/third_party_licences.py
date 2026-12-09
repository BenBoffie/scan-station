#!/usr/bin/env python3
"""Write THIRD_PARTY_LICENSES.txt: the licence of every package bundled into the Mac app.

Run with the environment the app is built from (packaging/build.sh does this). It walks the
dependencies of requirements-web.txt and pywebview, and adds Python's own licence.
"""

import re
import sys
from importlib.metadata import PackageNotFoundError, distribution
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TOP = ["flask", "pillow", "img2pdf", "requests"]
if sys.platform == "darwin":
    TOP.append("pywebview")


def name_of(requirement):
    return re.split(r"[\s;<>=!~\[(]", requirement, maxsplit=1)[0].lower()


def walk():
    seen, order, todo = set(), [], list(TOP)
    while todo:
        name = todo.pop(0)
        if name in seen:
            continue
        seen.add(name)
        try:
            dist = distribution(name)
        except PackageNotFoundError:
            continue  # an optional or other-platform dependency
        order.append(dist)
        for req in dist.requires or []:
            if "extra ==" in req:
                continue
            marker = req.split(";", 1)[1] if ";" in req else ""
            if "sys_platform" in marker or "platform_system" in marker:
                plat = "darwin" if ("darwin" in marker or "Darwin" in marker) else ""
                if ("==" in marker and plat and sys.platform != plat) or ("!=" in marker and plat and sys.platform == plat):
                    continue
            todo.append(name_of(req))
    return sorted(order, key=lambda d: d.metadata["Name"].lower())


def licence_text(dist):
    files = [f for f in dist.files or [] if re.search(r"(licen[cs]e|copying|notice|authors)", f.name, re.I)
             and ".dist-info" in str(f)]
    texts = []
    for f in files:
        try:
            texts.append(f"--- {f.name} ---\n{Path(f.locate()).read_text(errors='replace').strip()}")
        except OSError:
            pass
    if not texts:
        texts.append((dist.metadata.get("License") or "No licence file shipped with this package; "
                      "see its project page.").strip())
    return "\n\n".join(texts)


def summary(dist):
    m = dist.metadata
    lic = m.get("License-Expression") or "; ".join(
        c.split("::")[-1].strip() for c in (m.get_all("Classifier") or []) if c.startswith("License")) \
        or (m.get("License") or "").splitlines()[0:1] and (m.get("License") or "").splitlines()[0][:80] or "see below"
    home = m.get("Home-page") or next((u.split(",", 1)[1].strip() for u in (m.get_all("Project-URL") or [])
                                       if u.lower().startswith(("source", "homepage", "repository"))), "")
    return f"{m['Name']} {dist.version}: {lic}" + (f" ({home})" if home else "")


def main(out):
    dists = walk()
    parts = [
        "Third-party software in Scan Station",
        "=" * 36,
        "",
        "Scan Station itself is MIT licensed (see LICENSE). The Mac app bundles the Python",
        "interpreter and the packages below, each under its own licence, reproduced in full",
        "further down. Their source code is available from the project pages listed. img2pdf",
        "is LGPL-3.0: the bundled copy is unmodified, and you can rebuild the app with your own",
        "version from Scan Station's source (packaging/build.sh).",
        "",
        "SANE (scanimage) is not included. It is installed separately and run as a separate",
        "program.",
        "",
        f"Python {sys.version.split()[0]}: Python Software Foundation License (https://www.python.org)",
        *(summary(d) for d in dists),
        "",
    ]
    py_licence = next((p for p in (Path(sys.base_prefix) / "lib" / f"python{sys.version_info.major}.{sys.version_info.minor}" / "LICENSE.txt",
                                   Path(sys.base_prefix) / "LICENSE.txt") if p.exists()), None)
    if py_licence:
        parts += ["", "=" * 72, "Python", "=" * 72, py_licence.read_text(errors="replace").strip()]
    for d in dists:
        parts += ["", "=" * 72, f"{d.metadata['Name']} {d.version}", "=" * 72, licence_text(d)]
        if d.metadata["Name"].lower() == "img2pdf":  # the LGPL builds on the GPL: include both
            gpl = ROOT / "packaging" / "licences" / "GPL-3.0.txt"
            parts += ["", f"--- GNU General Public License v3 (the LGPL's base) ---\n{gpl.read_text().strip()}"]
    Path(out).write_text("\n".join(parts) + "\n")
    print(f"{out}: Python and {len(dists)} packages")


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else ROOT / "build" / "THIRD_PARTY_LICENSES.txt")
