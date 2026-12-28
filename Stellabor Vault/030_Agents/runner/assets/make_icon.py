"""Creates the Stellabor icon: the letter S as a constellation in front of the Milky Way, with a star at its center.
usage: py assets/make_icon.py   -> assets/stellabor-{16..512}.png, stellabor.ico, stellabor.svg
Large sizes are drawn at 1024 px and scaled down; 16, 24 and 32 px use thicker lines, larger dots and no background stars."""
import math, pathlib, random
from PIL import Image, ImageChops, ImageDraw, ImageFilter

OUT = pathlib.Path(__file__).resolve().parent
S = 1024
NIGHT_TOP, NIGHT_BOT = (22, 24, 66), (7, 9, 28)        # night sky
BAND = [(0.30, (74, 52, 158), 150), (0.17, (142, 84, 190), 150), (0.08, (226, 158, 206), 135), (0.035, (255, 226, 200), 120)]   # Milky Way: half width, color, opacity
LINE, NODE, END, STAR = (190, 208, 255), (156, 196, 255), (255, 255, 255), (255, 236, 190)
P = [(.715, .293), (.512, .191), (.309, .313), (.5, .5), (.699, .676), (.492, .809), (.285, .707)]     # the S, top to bottom


def star(cx, cy, r, k=.47):
    return [(cx + (r if i % 2 == 0 else r * k) * math.cos(math.radians(-90 + 36 * i)),
             cy + (r if i % 2 == 0 else r * k) * math.sin(math.radians(-90 + 36 * i))) for i in range(10)]


def sky(dots=True):
    im = Image.new("RGB", (S, S)); d = ImageDraw.Draw(im)
    for y in range(S):
        t = y / S; d.line((0, y, S, y), fill=tuple(round(a + (b - a) * t) for a, b in zip(NIGHT_TOP, NIGHT_BOT)))
    rnd = random.Random(7)
    for w, col, op in BAND:                             # soft diagonal band with uneven edges
        m = Image.new("L", (S, S), 0); q = ImageDraw.Draw(m)
        for i in range(60):
            t = i / 59 * 1.5 - .25; j = (rnd.random() - .5) * w * .7; r = w * S * (.45 + rnd.random() * .45)
            x, y = (t + j) * S, (1 - t + j) * S; q.ellipse((x - r, y - r, x + r, y + r), fill=op)
        m = m.filter(ImageFilter.GaussianBlur(w * S * .42 + 14)); im.paste(Image.new("RGB", (S, S), col), (0, 0), m)
    if dots:
        g = Image.new("L", (S, S), 0); q = ImageDraw.Draw(g)
        for _ in range(170):
            t = rnd.random() * 1.3 - .15; o = rnd.gauss(0, .17); x, y = (t + o) * S, (1 - t + o) * S; r = rnd.choice((1.6, 2, 2.6, 3.6, 5))
            q.ellipse((x - r, y - r, x + r, y + r), fill=rnd.randint(110, 235))
        im.paste(Image.new("RGB", (S, S), (255, 255, 255)), (0, 0), g)
    return im


def draw(small=False):
    im = sky(not small)
    if small: im = Image.blend(im, Image.new("RGB", (S, S), (24, 18, 72)), .62)
    shade = Image.new("L", (S, S), 0); q = ImageDraw.Draw(shade)
    pts = [(x * S, y * S) for x, y in P]; lw = 74 if small else 34; rn, re, rs = (70, 96, 150) if small else (50, 66, 138)
    q.line(pts, fill=150, width=lw + 70, joint="curve")   # darkens the sky behind the S so it stays readable
    im.paste(Image.new("RGB", (S, S), (10, 11, 36)), (0, 0), shade.filter(ImageFilter.GaussianBlur(34)))
    glow = Image.new("RGB", (S, S)); q = ImageDraw.Draw(glow)
    for i, (x, y) in enumerate(pts):
        r = (rs if i == 3 else re if i in (0, 6) else rn) * 1.25; q.ellipse((x - r, y - r, x + r, y + r), fill=(96, 84, 40) if i == 3 else (52, 70, 130))
    if not small: im = ImageChops.add(im, glow.filter(ImageFilter.GaussianBlur(40)))
    d = ImageDraw.Draw(im)
    for a, b in zip(pts, pts[1:]):
        d.line((*a, *b), fill=LINE, width=lw)
    for i, (x, y) in enumerate(pts):
        if i != 3:
            r = re if i in (0, 6) else rn; d.ellipse((x - r, y - r, x + r, y + r), fill=END if i in (0, 6) else NODE)
    d.line(star(*pts[3], rs) + star(*pts[3], rs)[:2], fill=STAR, width=26, joint="curve"); d.polygon(star(*pts[3], rs), fill=STAR)
    mask = Image.new("L", (S, S), 0); ImageDraw.Draw(mask).rounded_rectangle((0, 0, S - 1, S - 1), radius=224, fill=255)
    im.putalpha(mask); return im


def svg():
    pts = [(x * 512, y * 512) for x, y in P]; f = lambda v: "%.1f" % v; rnd = random.Random(7)
    dots = "".join('<circle cx="%s" cy="%s" r="%s" opacity=".7"/>' % (f((t + o) * 512), f((1 - t + o) * 512), rnd.choice((".9", "1.2", "1.8")))
                   for t, o in ((rnd.random(), rnd.gauss(0, .15)) for _ in range(60)))
    nodes = "".join('<circle cx="%s" cy="%s" r="%d" fill="%s"/>' % (f(x), f(y), 33 if i in (0, 6) else 25, "#fff" if i in (0, 6) else "#9cc4ff") for i, (x, y) in enumerate(pts) if i != 3)
    return ('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 512 512"><defs><linearGradient id="n" x1="0" y1="0" x2="1" y2="1">'
            '<stop offset="0" stop-color="#161842"/><stop offset=".3" stop-color="#4a349e"/><stop offset=".5" stop-color="#b978c4"/><stop offset=".7" stop-color="#4a349e"/><stop offset="1" stop-color="#07091c"/></linearGradient></defs>'
            '<rect width="512" height="512" rx="112" fill="url(#n)"/><g fill="#fff">%s</g><path d="M%s" fill="none" stroke="#0a0b24" stroke-width="46" stroke-linejoin="round" stroke-linecap="round" opacity=".45"/>'
            '<path d="M%s" fill="none" stroke="#bed0ff" stroke-width="17"/>%s<polygon points="%s" fill="#ffecbe" stroke="#ffecbe" stroke-width="13" stroke-linejoin="round"/></svg>\n'
            % (dots, "L".join(f(x) + "," + f(y) for x, y in pts), "L".join(f(x) + "," + f(y) for x, y in pts), nodes, " ".join(f(x) + "," + f(y) for x, y in star(*pts[3], 69))))


if __name__ == "__main__":
    big, tiny = draw(), draw(True); im = {}
    for n in (16, 24, 32, 48, 64, 96, 128, 192, 256, 512):
        im[n] = (tiny if n <= 32 else big).resize((n, n), Image.LANCZOS); im[n].save(OUT / ("stellabor-%d.png" % n))
    im[256].save(OUT / "stellabor.ico", sizes=[(n, n) for n in (16, 24, 32, 48, 64, 128, 256)], append_images=[im[n] for n in (16, 24, 32, 48, 64, 128)])
    (OUT / "stellabor.svg").write_text(svg(), encoding="utf-8", newline="\n")
    print("icons written to", OUT)
