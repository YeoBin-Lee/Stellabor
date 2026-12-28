"""Creates the Stellabor icon: a constellation of neurons in the same style as the Stellabor Brain.
usage: py assets/make_icon.py   -> assets/stellabor-{16..512}.png, stellabor.ico, stellabor.svg
Large sizes are drawn at 1024 px and scaled down; 16, 24 and 32 px use a simpler drawing with fewer nodes and thicker lines."""
import math, pathlib
from PIL import Image, ImageDraw, ImageFilter

OUT = pathlib.Path(__file__).resolve().parent
BG_TOP, BG_BOT = (24, 33, 58), (9, 12, 20)          # Navy gradient tile
LINE = (124, 156, 255)                                # --accent
CYAN, VIOLET, WHITE = (34, 211, 238), (165, 139, 255), (236, 240, 255)

# Nodes (0-1 coordinates, radius ratio, color): a bright soma in the middle and branch neurons around it
NODES = [
    (0.50, 0.50, 0.085, WHITE),    # 0 = central soma
    (0.25, 0.30, 0.040, CYAN),     # 1
    (0.74, 0.24, 0.048, VIOLET),   # 2
    (0.80, 0.62, 0.036, CYAN),     # 3
    (0.58, 0.81, 0.044, VIOLET),   # 4
    (0.24, 0.71, 0.036, CYAN),     # 5
    (0.40, 0.17, 0.026, WHITE),    # 6
]
EDGES = [(0, 1), (0, 2), (0, 3), (0, 4), (0, 5), (1, 6), (6, 2), (2, 3), (4, 5), (1, 5)]
SMALL_NODES = [NODES[0], NODES[1], NODES[2], NODES[4]]
SMALL_EDGES = [(0, 1), (0, 2), (0, 3)]


def tile(size, radius_ratio=0.22):
    img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    grad = Image.new("RGBA", (size, size))
    gd = ImageDraw.Draw(grad)
    for y in range(size):
        t = y / max(1, size - 1)
        gd.line([(0, y), (size, y)], fill=tuple(int(BG_TOP[i] + (BG_BOT[i] - BG_TOP[i]) * t) for i in range(3)) + (255,))
    mask = Image.new("L", (size, size), 0)
    ImageDraw.Draw(mask).rounded_rectangle((0, 0, size - 1, size - 1), radius=int(size * radius_ratio), fill=255)
    img.paste(grad, (0, 0), mask)
    return img, mask


def curve(p, q, bend):
    """Slightly bent quadratic Bezier between two points."""
    mx, my = (p[0] + q[0]) / 2, (p[1] + q[1]) / 2
    nx, ny = -(q[1] - p[1]), q[0] - p[0]
    cx, cy = mx + nx * bend, my + ny * bend
    pts = []
    for i in range(33):
        t = i / 32
        pts.append(((1 - t) ** 2 * p[0] + 2 * (1 - t) * t * cx + t ** 2 * q[0],
                    (1 - t) ** 2 * p[1] + 2 * (1 - t) * t * cy + t ** 2 * q[1]))
    return pts


def draw(size, nodes, edges, line_w, glow):
    S = size
    img, mask = tile(S)
    P = [(x * S, y * S) for x, y, _, _ in nodes]
    # Branches: glow layer + main line
    layer = Image.new("RGBA", (S, S), (0, 0, 0, 0)); ld = ImageDraw.Draw(layer)
    for k, (a, b) in enumerate(edges):
        ld.line(curve(P[a], P[b], 0.12 if k % 2 else -0.10), fill=LINE + (230,), width=max(1, int(line_w * S)), joint="curve")
    if glow:
        g = layer.filter(ImageFilter.GaussianBlur(S * 0.012))
        img.alpha_composite(g)
    img.alpha_composite(layer)
    # Nodes: halo + core
    halo = Image.new("RGBA", (S, S), (0, 0, 0, 0)); hd = ImageDraw.Draw(halo)
    core = Image.new("RGBA", (S, S), (0, 0, 0, 0)); cd = ImageDraw.Draw(core)
    for (x, y), (_, _, r, col) in zip(P, nodes):
        R = r * S
        if glow:
            hd.ellipse((x - R * 2.4, y - R * 2.4, x + R * 2.4, y + R * 2.4), fill=(LINE if col == WHITE else col) + (110,))
        cd.ellipse((x - R, y - R, x + R, y + R), fill=col + (255,))
        cd.ellipse((x - R * 0.42, y - R * 0.42, x + R * 0.42, y + R * 0.42), fill=WHITE + (255,))
    if glow:
        img.alpha_composite(halo.filter(ImageFilter.GaussianBlur(S * 0.03)))
    img.alpha_composite(core)
    # Clip glow outside the tile
    out = Image.new("RGBA", (S, S), (0, 0, 0, 0)); out.paste(img, (0, 0), mask)
    return out


def main():
    big = draw(1024, NODES, EDGES, 0.016, True)
    files = {}
    for s in (48, 64, 96, 128, 192, 256, 512):
        files[s] = big.resize((s, s), Image.LANCZOS)
    small_src = draw(512, SMALL_NODES, SMALL_EDGES, 0.05, False)
    for s in (16, 24, 32):
        files[s] = small_src.resize((s, s), Image.LANCZOS)
    for s, im in files.items():
        im.save(OUT / ("stellabor-%d.png" % s))
    files[256].save(OUT / "stellabor.ico", sizes=[(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)],
                    append_images=[files[s] for s in (16, 24, 32, 48, 64, 128)])
    # SVG for the browser tab (simplified version of the same design)
    def c(n): return "#%02x%02x%02x" % n
    els = ['<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 64 64">',
           '<defs><linearGradient id="g" x1="0" y1="0" x2="0" y2="1"><stop offset="0" stop-color="%s"/><stop offset="1" stop-color="%s"/></linearGradient></defs>' % (c(BG_TOP), c(BG_BOT)),
           '<rect width="64" height="64" rx="14" fill="url(#g)"/>']
    for a, b in EDGES:
        (x1, y1, *_), (x2, y2, *_) = NODES[a], NODES[b]
        els.append('<line x1="%.1f" y1="%.1f" x2="%.1f" y2="%.1f" stroke="%s" stroke-width="1.6" stroke-linecap="round" opacity=".9"/>' % (x1 * 64, y1 * 64, x2 * 64, y2 * 64, c(LINE)))
    for x, y, r, col in NODES:
        els.append('<circle cx="%.1f" cy="%.1f" r="%.1f" fill="%s"/>' % (x * 64, y * 64, max(1.6, r * 64), c(col)))
    els.append("</svg>")
    (OUT / "stellabor.svg").write_text("\n".join(els), encoding="utf-8")
    print("icons:", sorted(files), "+ stellabor.ico, stellabor.svg")


if __name__ == "__main__":
    main()
