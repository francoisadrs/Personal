"""Génère icon.png (1024×1024, style icône macOS) — nécessite Pillow.

    python3 make_icon.py
"""
import math
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter

S = 1024
SS = 4  # suréchantillonnage pour des bords lisses
W = S * SS


def lerp(a, b, t):
    return tuple(int(a[i] + (b[i] - a[i]) * t) for i in range(3))


def main():
    # Fond : carré arrondi façon macOS (824 px dans un canevas de 1024), dégradé diagonal.
    inset, size, radius = 100 * SS, 824 * SS, 185 * SS
    top, bottom = (58, 112, 238), (122, 62, 214)
    grad = Image.new("RGB", (W, W))
    gd = ImageDraw.Draw(grad)
    for y in range(W):
        gd.line([(0, y), (W, y)], fill=lerp(top, bottom, y / W))
    mask = Image.new("L", (W, W), 0)
    ImageDraw.Draw(mask).rounded_rectangle([inset, inset, inset + size, inset + size], radius, fill=255)

    shadow = Image.new("RGBA", (W, W), (0, 0, 0, 0))
    ImageDraw.Draw(shadow).rounded_rectangle([inset, inset + 14 * SS, inset + size, inset + size + 14 * SS],
                                             radius, fill=(0, 0, 0, 90))
    shadow = shadow.filter(ImageFilter.GaussianBlur(18 * SS))

    img = Image.new("RGBA", (W, W), (0, 0, 0, 0))
    img.alpha_composite(shadow)
    img.paste(grad, (0, 0), mask)

    # Trois faders de console (le « mixage » de tes plug-ins) … dessinés sur un calque
    # séparé pour que les transparences se mélangent au fond au lieu de le trouer.
    layer = Image.new("RGBA", (W, W), (0, 0, 0, 0))
    d = ImageDraw.Draw(layer)
    cx = [W * 0.36, W * 0.5, W * 0.64]
    knob_y = [W * 0.60, W * 0.40, W * 0.53]
    y0, y1 = W * 0.27, W * 0.73
    for x, ky in zip(cx, knob_y):
        d.rounded_rectangle([x - 9 * SS, y0, x + 9 * SS, y1], 9 * SS, fill=(255, 255, 255, 110))
        d.rounded_rectangle([x - 48 * SS, ky - 26 * SS, x + 48 * SS, ky + 26 * SS], 16 * SS,
                            fill=(255, 255, 255, 255))
        d.line([x - 30 * SS, ky, x + 30 * SS, ky], fill=(90, 90, 200, 255), width=5 * SS)

    # … et deux flèches de synchronisation, en haut et en bas.
    def arc_arrow(box, start, end, tip_at_end, tip_dir):
        d.arc(box, start, end, fill=(255, 255, 255, 235), width=20 * SS)
        tx, ty = tip_at_end
        dx, dy = tip_dir
        L = 38 * SS
        px, py = -dy, dx
        d.polygon([(tx + dx * L, ty + dy * L),
                   (tx + px * L * 0.8, ty + py * L * 0.8),
                   (tx - px * L * 0.8, ty - py * L * 0.8)], fill=(255, 255, 255, 235))

    r = W * 0.335
    c = W / 2
    box = [c - r, c - r, c + r, c + r]
    def pt(deg):
        a = math.radians(deg)
        return (c + r * math.cos(a), c + r * math.sin(a))
    arc_arrow(box, 205, 250, pt(250), (math.cos(math.radians(340)), math.sin(math.radians(340))))
    arc_arrow(box, 25, 70, pt(70), (math.cos(math.radians(160)), math.sin(math.radians(160))))

    img.alpha_composite(layer)
    out = img.resize((S, S), Image.LANCZOS)
    out.save(Path(__file__).with_name("icon.png"))


if __name__ == "__main__":
    main()
