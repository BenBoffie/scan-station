#!/usr/bin/env python3
"""A stand-in for zbar's zbarimg, for tests where zbar isn't installed.

It "reads" the separator the stand-in scanner draws on its "patcht" pages: a solid black
square of at least 16 by 16 pixels, which text never makes. Found, it prints PATCHT and exits
0; otherwise it exits 4, as zbarimg does when there is no barcode.
"""

import sys

from PIL import Image

with Image.open(sys.argv[-1]) as img:
    small = img.convert("L").reduce(16)
sys.exit(print("PATCHT") or 0 if min(small.getdata()) < 40 else 4)
