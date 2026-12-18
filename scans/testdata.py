"""Builds fake scanned stacks for the tests: pages are photos (JPEG), like the HP scanner makes."""
import io
import random

import segno
from PIL import Image, ImageDraw, ImageFilter

A4 = (1240, 1754)  # 150 dpi


def page(kind='text', qr=None, seed=0):
    rnd = random.Random(seed)
    img = Image.new('L', A4, 246)
    d = ImageDraw.Draw(img)
    # scanner shadow along the edges, which must not count as print
    d.rectangle((0, 0, A4[0], 25), fill=120)
    d.rectangle((0, 0, 20, A4[1]), fill=140)
    if kind == 'text':
        for y in range(180, 1500, 38):
            x = 120
            while x < 1050:
                w = rnd.randint(30, 140)
                d.rectangle((x, y, x + w, y + 14), fill=rnd.randint(20, 70))
                x += w + rnd.randint(12, 30)
    if qr:
        buf = io.BytesIO()
        segno.make(qr, error='m').save(buf, kind='png', scale=4, border=2)
        buf.seek(0)
        q = Image.open(buf).convert('L')
        img.paste(q, (A4[0] - q.width - 120, 120))
    # paper grain / scanner noise
    for _i in range(1500):
        x, y = rnd.randrange(A4[0]), rnd.randrange(A4[1])
        d.point((x, y), fill=rnd.randint(170, 230))
    return img.filter(ImageFilter.GaussianBlur(0.6))


def stack(pages):
    """pages: list of PIL images -> PDF bytes with each page as a JPEG, like a scanner's output."""
    out = io.BytesIO()
    rgb = [p.convert('RGB') for p in pages]
    rgb[0].save(out, 'PDF', save_all=True, append_images=rgb[1:], resolution=150, quality=80)
    return out.getvalue()
