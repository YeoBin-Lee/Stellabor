"""Creates the Stellabor icon: scattered pieces travel in along five spiral arms and join into one star.
Colors follow a spiral galaxy: a warm, old center and cooler, younger arms.
usage: py assets/make_icon.py   -> assets/stellabor-{16..512}.png, stellabor.ico, stellabor.svg
24 and 32 px use fewer, thicker arm pieces; 16 px shows the star alone, so both stay readable."""
import math, pathlib
from PIL import Image, ImageDraw

OUT = pathlib.Path(__file__).resolve().parent
SPACE = "#0c111c"
STAR = ["#fff6e0", "#f2d8a0", "#d3a968", "#d3a968", "#f2d8a0"]   # five pieces, clockwise from the top
ARM = ["#f0e2c6", "#b5c9e0", "#7a9fca", "#4a6f9c"]                # from the star outwards
CX, CY = 256, 262                                                 # drawn on a 512 x 512 canvas


def polar(r, a):
    return r * math.cos(math.radians(a)), r * math.sin(math.radians(a))


def star(size, gap):
    """Five kites around the center, pushed apart by gap."""
    for i in range(5):
        a = -90 + 72 * i; dx, dy = polar(gap, a)
        pts = [(0, 0), polar(size * .442, a - 36), polar(size, a), polar(size * .442, a + 36)]
        yield [(CX + dx + x, CY + dy + y) for x, y in pts], STAR[i], 5


def arm(start, sweep, r0, r1, w0, w1, gap, colors):
    """One spiral arm cut into pieces that get shorter and thinner outwards."""
    share = [.8 ** k for k in range(len(colors))]; cuts = [0]
    for v in share:
        cuts.append(cuts[-1] + v / sum(share))

    def at(t, side):
        x, y = polar(r0 + (r1 - r0) * t + side * (w0 + (w1 - w0) * t) / 2, start + sweep * t)
        return CX + x, CY + y
    for k, col in enumerate(colors):
        a, b = cuts[k] + (gap / 2 if k else 0), cuts[k + 1] - gap / 2
        ts = [a + (b - a) * u / 6 for u in range(7)]
        yield [at(max(0, t - .022), 1) for t in ts] + [at(min(1, t + .022), -1) for t in ts[::-1]], col, 2


def shapes(px):
    if px <= 16:
        return list(star(208, 16))
    if px <= 32:
        arms = [s for i in range(5) for s in arm(-70 + 72 * i, 58, 200, 216, 42, 20, .10, [ARM[0], ARM[2]])]
        return list(star(146, 12)) + arms
    arms = [s for i in range(5) for s in arm(-81 + 72 * i, 86, 142, 212, 34, 8, .055, ARM)]
    return list(star(124, 7)) + arms


def png(px):
    k = 4 if px > 32 else 2; n = 512 * k                          # drawn large, then scaled down
    im = Image.new("RGB", (n, n), SPACE); d = ImageDraw.Draw(im)
    for pts, col, edge in shapes(px):
        p = [(x * k, y * k) for x, y in pts]; r = edge * k / 2
        d.polygon(p, fill=col); d.line(p + p[:1], fill=col, width=round(edge * k))
        for x, y in p:
            d.ellipse((x - r, y - r, x + r, y + r), fill=col)     # rounded corners
    mask = Image.new("L", (n, n), 0); ImageDraw.Draw(mask).rounded_rectangle((0, 0, n - 1, n - 1), radius=112 * k, fill=255)
    im.putalpha(mask); return im.resize((px, px), Image.LANCZOS)


def svg():
    body = "".join('<polygon points="%s" fill="%s" stroke="%s" stroke-width="%d"/>' % (" ".join("%.1f,%.1f" % p for p in pts), col, col, edge) for pts, col, edge in shapes(512))
    return '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 512 512"><rect width="512" height="512" rx="112" fill="%s"/><g stroke-linejoin="round">%s</g></svg>\n' % (SPACE, body)


if __name__ == "__main__":
    im = {n: png(n) for n in (16, 24, 32, 48, 64, 96, 128, 192, 256, 512)}
    for n, i in im.items():
        i.save(OUT / ("stellabor-%d.png" % n))
    ico = (16, 24, 32, 48, 64, 128)
    im[256].save(OUT / "stellabor.ico", sizes=[(n, n) for n in ico + (256,)], append_images=[im[n] for n in ico])
    (OUT / "stellabor.svg").write_text(svg(), encoding="utf-8", newline="\n")
    print("icons written to", OUT)
