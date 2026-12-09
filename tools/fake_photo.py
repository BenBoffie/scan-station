#!/usr/bin/env python3
"""Make a pretend phone photo of a page, for testing photo pages without a phone.

A white A4 page with text lies at an angle on a dark wooden-ish table, under warm light with a
shadow across one corner. Saved as a JPEG with the EXIF orientation a phone held upright
writes (6: the pixels are sideways and the tag says to turn them).

Use: python tools/fake_photo.py out.jpg [--flat]   (--flat: the page fills the photo)
"""
import random
import sys

from PIL import Image, ImageDraw, ImageFilter, ImageFont


def page(width=1240, height=1754):
    img = Image.new("RGB", (width, height), "white")
    d = ImageDraw.Draw(img)
    try:
        big = ImageFont.truetype("Arial.ttf", 60)
        small = ImageFont.truetype("Arial.ttf", 26)
    except OSError:
        big = small = ImageFont.load_default()
    d.rectangle((90, 90, width - 90, 220), fill=(30, 90, 160))
    d.text((120, 120), "TEST INVOICE 1234", font=big, fill="white")
    rnd = random.Random(4)
    y = 300
    while y < height - 150:
        d.text((120, y), " ".join("lorem" if rnd.random() < .5 else "ipsum" for _ in range(9)),
               font=small, fill=(20, 20, 20))
        y += 46
    return img


def solve(matrix, values):
    n = len(values)
    rows = [row[:] + [v] for row, v in zip(matrix, values)]
    for col in range(n):
        pivot = max(range(col, n), key=lambda r: abs(rows[r][col]))
        rows[col], rows[pivot] = rows[pivot], rows[col]
        for r in range(n):
            if r != col:
                f = rows[r][col] / rows[col][col]
                rows[r] = [a - f * b for a, b in zip(rows[r], rows[col])]
    return [rows[i][n] / rows[i][i] for i in range(n)]


def photo(flat=False):
    sheet = page()
    if flat:
        shot = sheet.resize((1500, 2000))
    else:
        shot = Image.new("RGB", (1500, 2000), (70, 52, 38))
        grain = Image.effect_noise((1500, 2000), 20).convert("RGB")
        shot = Image.blend(shot, grain, 0.15)
        # Where the page's corners land in the photo: tilted, nearer at the bottom.
        quad = [(310, 260), (1190, 330), (1290, 1720), (200, 1690)]
        w, h = sheet.size
        rows, vals = [], []  # map each photo pixel back into the page
        for (u, v), (x, y) in zip(quad, [(0, 0), (w, 0), (w, h), (0, h)]):
            rows.append([u, v, 1, 0, 0, 0, -u * x, -v * x]); vals.append(x)
            rows.append([0, 0, 0, u, v, 1, -u * y, -v * y]); vals.append(y)
        coeffs = solve(rows, vals)
        warped = sheet.transform(shot.size, Image.PERSPECTIVE, coeffs, Image.BICUBIC)
        inside = Image.new("L", sheet.size, 255).transform(shot.size, Image.PERSPECTIVE, coeffs)
        shot.paste(warped, (0, 0), inside)
    # Warm light, darker towards the top left, with a soft hand-shaped shadow.
    light = Image.linear_gradient("L").rotate(-35).crop((64, 64, 192, 192)).resize(shot.size)
    light = light.point(lambda v: 170 + v * 85 // 255)
    shadow = Image.new("L", shot.size, 255)
    ImageDraw.Draw(shadow).ellipse((-300, -200, 700, 700), fill=200)
    lit = Image.merge("RGB", [b.point(lambda v, k=k: v * k) for b, k in zip(shot.split(), (1.0, .93, .8))])
    lit = Image.composite(lit, Image.new("RGB", shot.size), light)
    mask = shadow.filter(ImageFilter.GaussianBlur(60))
    shot = Image.composite(lit, Image.new("RGB", shot.size), mask)
    # Stored sideways, as a phone does, with the tag that says to turn it upright.
    stored = shot.rotate(90, expand=True)
    exif = Image.Exif()
    exif[0x0112] = 6
    return stored, exif


def photo_jpeg(flat=False):
    import io
    img, exif = photo(flat)
    buf = io.BytesIO()
    img.save(buf, "JPEG", quality=88, exif=exif)
    return buf.getvalue()


if __name__ == "__main__":
    img, exif = photo("--flat" in sys.argv)
    img.save(sys.argv[1], quality=88, exif=exif)
