"""Make an A4 test page for measuring where the scanner loses or shifts the page.

Print it at 100% (no "fit to page"), scan it, and measure_test_page.py reports how much of
each edge is missing. A box sits exactly 10 mm in from every edge, with mm rulers along
each edge. Usage: make_test_page.py out.pdf
"""
import io
import sys

import img2pdf
from PIL import Image, ImageDraw, ImageFont

DPI = 300
MM = DPI / 25.4
W, H = round(210 * MM), round(297 * MM)

img = Image.new("L", (W, H), 255)
d = ImageDraw.Draw(img)
font = ImageFont.load_default(size=round(5 * MM))
small = ImageFont.load_default(size=round(2.6 * MM))

# The box, 10 mm in from each edge, 0.5 mm line.
m, line = round(10 * MM), round(0.5 * MM)
d.rectangle((m, m, W - m, H - m), outline=0, width=line)

# Rulers from each edge inward: a tick every mm, longer every 5, numbered every 5.
for mm in range(0, 31):
    p = round(mm * MM)
    long = round((4 if mm % 5 == 0 else 2) * MM)
    for x in (W * 0.3, W * 0.7):           # top and bottom edges
        x = round(x)
        d.line((x, p, x + long, p), fill=0, width=2)
        d.line((x, H - 1 - p, x + long, H - 1 - p), fill=0, width=2)
        if mm % 5 == 0 and mm:
            d.text((x + long + 6, p - 14), str(mm), fill=0, font=small)
            d.text((x + long + 6, H - 1 - p - 14), str(mm), fill=0, font=small)
    for y in (H * 0.3, H * 0.7):           # left and right edges
        y = round(y)
        d.line((p, y, p, y + long), fill=0, width=2)
        d.line((W - 1 - p, y, W - 1 - p, y + long), fill=0, width=2)

d.text((W / 2, m + round(8 * MM)), "TOP", fill=0, font=font, anchor="mm")
d.text((W / 2, H - m - round(8 * MM)), "BOTTOM", fill=0, font=font, anchor="mm")
d.text((m + round(14 * MM), H / 2), "LEFT", fill=0, font=font, anchor="mm")
d.text((W - m - round(14 * MM), H / 2), "RIGHT", fill=0, font=font, anchor="mm")
d.text((W / 2, H / 2), "Scan Station edge test\nPrint at 100%, A4\nBox is 10 mm from every edge",
       fill=0, font=font, anchor="mm", align="center")

buf = io.BytesIO()
img.save(buf, format="PNG", dpi=(DPI, DPI))
layout = img2pdf.get_fixed_dpi_layout_fun((DPI, DPI))
with open(sys.argv[1], "wb") as f:
    f.write(img2pdf.convert(buf.getvalue(), layout_fun=layout))
