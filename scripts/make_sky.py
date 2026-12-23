"""Generate the night-sky background art in astrospect/static/astrospect/sky/.

Development tool only: it needs numpy and Pillow, which the app itself does not use.
    python scripts/make_sky.py

Writes:
  stars-faint.svg, stars-mid.svg, stars-bright.svg
      tileable star fields of different sizes, layered so the repeat never lines up.
      Brightness follows a real sky: many faint stars, few bright ones, colors from
      blue-white to warm orange.
  nebula-left.webp, nebula-right.webp
      the index page's side nebulae: glowing gas wound into curls, dark dust lanes and
      dense star fields, fading toward the form on a ragged edge. They are made for the
      page's sky color (SKY) and land on it exactly.
The output is deterministic: the same seeds give the same files.
"""
import math
import pathlib
import random

import numpy as np
from PIL import Image

OUT = pathlib.Path(__file__).resolve().parent.parent / "astrospect" / "static" / "astrospect" / "sky"

# the page's solid night color: keep in step with --night in style.css.
SKY = "#10153b"

# the gas: hydrogen glows rose, dust near hot stars reflects blue, the brightest
# filaments run pale, and a red giant warms the gas around it.
HYDROGEN = "#e2647a"
REFLECTION = "#78a8e6"
FILAMENT = "#ffd6cf"
GIANT = "#f0b46c"

# star colors by temperature, with how often each appears in a dark sky.
STAR_COLORS = (
    ("#ffffff", 0.42),
    ("#fff4e6", 0.2),
    ("#dfe7ff", 0.2),
    ("#ffe6bd", 0.12),
    ("#ffcda8", 0.06),
)


def pick_color(rng):
    roll, total = rng.random(), 0.0
    for color, weight in STAR_COLORS:
        total += weight
        if roll <= total:
            return color
    return STAR_COLORS[0][0]


# a natural, uneven spread: mostly random, partly in loose clusters.
def star_positions(rng, count, width, height, clustered=0.22):
    points = []
    centers = [(rng.uniform(0, width), rng.uniform(0, height)) for _ in range(max(3, count // 60))]
    for _ in range(count):
        if rng.random() < clustered:
            cx, cy = rng.choice(centers)
            points.append(((cx + rng.gauss(0, 38)) % width, (cy + rng.gauss(0, 30)) % height))
        else:
            points.append((rng.uniform(0, width), rng.uniform(0, height)))
    return points


def svg_tile(name, width, height, body, defs=""):
    svg = (
        f"<svg xmlns='http://www.w3.org/2000/svg' width='{width}' height='{height}' "
        f"viewBox='0 0 {width} {height}'>{defs}{body}</svg>"
    )
    (OUT / name).write_text(svg, encoding="utf-8")
    print(f"{name}: {len(svg) / 1024:.1f} KB")


def make_star_tiles():
    rng = random.Random(1961)

    width, height = 1237, 857
    body = "".join(
        f"<circle cx='{x:.1f}' cy='{y:.1f}' r='{rng.uniform(0.3, 0.55):.2f}' "
        f"fill='{pick_color(rng)}' fill-opacity='{rng.uniform(0.2, 0.55):.2f}'/>"
        for x, y in star_positions(rng, 430, width, height)
    )
    svg_tile("stars-faint.svg", width, height, body)

    width, height = 1789, 1213
    body = "".join(
        f"<circle cx='{x:.1f}' cy='{y:.1f}' r='{rng.uniform(0.55, 0.9):.2f}' "
        f"fill='{pick_color(rng)}' fill-opacity='{rng.uniform(0.5, 0.85):.2f}'/>"
        for x, y in star_positions(rng, 120, width, height, clustered=0.1)
    )
    svg_tile("stars-mid.svg", width, height, body)

    # the few bright stars carry a soft halo, like a lens sees them; none sit on a
    # tile edge, so the repeat never cuts one in half.
    width, height = 2371, 1597
    glows = {"#ffffff": "w", "#dfe7ff": "b", "#ffe6bd": "y", "#fff4e6": "i", "#ffcda8": "o"}
    defs = "<defs>" + "".join(
        f"<radialGradient id='{key}'><stop offset='0' stop-color='{color}' stop-opacity='.5'/>"
        f"<stop offset='.3' stop-color='{color}' stop-opacity='.14'/>"
        f"<stop offset='1' stop-color='{color}' stop-opacity='0'/></radialGradient>"
        for color, key in glows.items()
    ) + "</defs>"
    body = []
    for _ in range(16):
        x, y = rng.uniform(12, width - 12), rng.uniform(12, height - 12)
        color = pick_color(rng)
        halo = rng.uniform(3.2, 5.8)
        body.append(
            f"<circle cx='{x:.1f}' cy='{y:.1f}' r='{halo:.1f}' fill='url(#{glows[color]})'/>"
            f"<circle cx='{x:.1f}' cy='{y:.1f}' r='{rng.uniform(0.85, 1.25):.2f}' fill='{color}' fill-opacity='.95'/>"
        )
    svg_tile("stars-bright.svg", width, height, "".join(body), defs)


# smooth value noise in [0, 1] sampled at arbitrary points, with a quintic fade.
def value_noise(x, y, scale, seed):
    table = np.random.default_rng(seed).random((256, 256))
    gx, gy = x / scale, y / scale
    xi, yi = np.floor(gx).astype(np.int64), np.floor(gy).astype(np.int64)
    xf, yf = gx - xi, gy - yi
    u = xf * xf * xf * (xf * (xf * 6 - 15) + 10)
    v = yf * yf * yf * (yf * (yf * 6 - 15) + 10)
    x0, x1, y0, y1 = xi % 256, (xi + 1) % 256, yi % 256, (yi + 1) % 256
    a, b, c, d = table[y0, x0], table[y0, x1], table[y1, x0], table[y1, x1]
    return a + (b - a) * u + (c - a) * v + (a - b - c + d) * u * v


def fbm(x, y, scale, octaves, seed, persistence=0.55):
    total, amplitude, norm = 0.0, 1.0, 0.0
    for octave in range(octaves):
        total = total + amplitude * value_noise(x, y, scale / (2 ** octave), seed + 97 * octave)
        norm += amplitude
        amplitude *= persistence
    return total / norm


# 1 along the crest lines of the noise, falling away on both sides.
def ridged(x, y, scale, octaves, seed):
    return 1 - np.abs(2 * fbm(x, y, scale, octaves, seed) - 1)


def smoothstep(edge0, edge1, value):
    t = np.clip((value - edge0) / (edge1 - edge0), 0.0, 1.0)
    return t * t * (3 - 2 * t)


# turn points around a centre, most at the centre and less further out: the
# differential rotation winds whatever passes through into a curl.
def swirl(x, y, cx, cy, radius, turn):
    dx, dy = x - cx, y - cy
    theta = turn * np.exp(-(dx * dx + dy * dy) / (radius * radius))
    cos, sin = np.cos(theta), np.sin(theta)
    return cx + dx * cos - dy * sin, cy + dx * sin + dy * cos


def srgb_to_linear(value):
    value = np.asarray(value, dtype=np.float64) / 255.0
    return np.where(value <= 0.04045, value / 12.92, ((value + 0.055) / 1.055) ** 2.4)


def linear_to_srgb(value):
    value = np.clip(value, 0.0, 1.0)
    return np.where(value <= 0.0031308, value * 12.92, 1.055 * value ** (1 / 2.4) - 0.055)


def hex_rgb(color):
    color = color.lstrip("#")
    return tuple(int(color[i:i + 2], 16) for i in (0, 2, 4))


# mean over a window of 2r + 1 pixels along one axis, with the edge pixels repeated.
def box_blur(values, r, axis):
    values = np.moveaxis(values, axis, 0)
    padded = np.concatenate([np.repeat(values[:1], r + 1, 0), values, np.repeat(values[-1:], r, 0)])
    total = np.cumsum(padded, axis=0)
    return np.moveaxis((total[2 * r + 1:] - total[:-2 * r - 1]) / (2 * r + 1), 0, axis)


# three box blurs come close to a gaussian blur of about this radius.
def blur(values, r):
    for _ in range(3):
        values = box_blur(box_blur(values, r, 0), r, 1)
    return values


# light of one color, per pixel, in linear RGB.
def tone(color, amount):
    return srgb_to_linear(hex_rgb(color)) * np.clip(amount, 0, None)[..., None]


# the color and alpha that land exactly on `final` when the image is laid over the
# sky color. browsers blend in sRGB, so solve there, keeping alpha as low as it can
# be so the star tiles underneath still show through the thin gas.
def over_sky(final):
    target = linear_to_srgb(final)
    sky = np.array(hex_rgb(SKY)) / 255.0
    lighter = (target - sky) / (1 - sky)
    darker = 1 - target / sky
    alpha = np.clip(np.maximum(lighter, darker).max(axis=-1), 0, 1)
    color = (target - sky * (1 - alpha[..., None])) / np.maximum(alpha[..., None], 1e-6)
    color = np.where(alpha[..., None] > 1 / 512, np.clip(color, 0, 1), sky)
    return color, alpha


def add_star(stars, x, y, peak, sigma, color, halo=0.0):
    height, width = stars.shape[:2]
    reach = int(math.ceil(sigma * (9 if halo else 4)))
    x0, x1 = max(int(x) - reach, 0), min(int(x) + reach + 1, width)
    y0, y1 = max(int(y) - reach, 0), min(int(y) + reach + 1, height)
    if x0 >= x1 or y0 >= y1:
        return
    gy, gx = np.mgrid[y0:y1, x0:x1]
    r2 = (gx - x) ** 2 + (gy - y) ** 2
    spot = peak * np.exp(-r2 / (2 * sigma * sigma))
    if halo:
        spot = spot + halo * peak * np.exp(-r2 / (2 * (sigma * 3.4) ** 2))
    stars[y0:y1, x0:x1] += srgb_to_linear(hex_rgb(color)) * spot[..., None]


# one side nebula. its "inner" edge faces the form in the middle of the page.
#   swirls: (distance from the inner edge px, height fraction, radius px, turn radians)
#   giant:  (distance from the inner edge px, height fraction, glow radius px)
def make_nebula(name, side, seed, swirls, giant):
    width, height = 1100, 1650
    y, x = np.mgrid[0:height, 0:width].astype(np.float64)
    inner = width - 1 - x if side == "left" else x
    outer = width - 1 - inner

    def across(distance):
        return width - 1 - distance if side == "left" else distance

    # turbulence first, then the swirls wind the gas into curls.
    wx = x + 110 * (fbm(x, y, 540, 4, seed + 1) - 0.5)
    wy = y + 110 * (fbm(x, y, 540, 4, seed + 2) - 0.5)
    for distance, fy, radius, turn in swirls:
        wx, wy = swirl(wx, wy, across(distance), fy * height, radius, turn)

    masses = fbm(wx, wy, 520, 4, seed + 3)
    clouds = fbm(wx, wy, 230, 6, seed + 4)
    ridges = ridged(wx, wy, 170, 6, seed + 5)
    wisps = ridged(wx, wy, 85, 5, seed + 6)
    lanes = ridged(wx * 0.85 + 300, wy * 0.85, 300, 5, seed + 7)
    tint = fbm(wx, wy, 420, 4, seed + 8)

    # toward the form the gas ends on a ragged line that wanders down the page and
    # reaches further wherever the clouds are thick, the way a real nebula's edge does.
    # it keeps further back near the top, where the heading is wider than the form.
    wander = fbm(np.zeros_like(y), y, 300, 3, seed + 9)
    edge = 20 + 320 * wander + 90 * (1 - smoothstep(0.2, 0.45, y / height))
    reach = inner + 320 * (masses - 0.5)
    body = smoothstep(edge, edge + 200, reach) * smoothstep(0, 200, outer)

    # gas only where the large masses are, so dark sky stays open between the clouds.
    present = smoothstep(0.42, 0.7, masses)
    gas = present ** 1.3 * (0.35 + 0.65 * smoothstep(0.3, 0.8, clouds))
    core = (present * smoothstep(0.58, 0.86, clouds)) ** 1.8
    blue = smoothstep(0.52, 0.74, tint)
    dust = smoothstep(0.86, 0.97, lanes) * present
    threads = (ridges ** 14 + 0.5 * wisps ** 18) * gas
    clear = body * (1 - 0.9 * dust)

    light = (
        tone(HYDROGEN, (0.18 * gas + 0.5 * core) * (1 - 0.8 * blue) * clear)
        + tone(REFLECTION, (0.2 * gas + 0.35 * core) * blue * clear)
        + tone(FILAMENT, 0.2 * threads * clear)
    )
    gx, gy, spread = across(giant[0]), giant[1] * height, giant[2]
    near_giant = np.exp(-((x - gx) ** 2 + (y - gy) ** 2) / (2 * spread * spread))
    light = light + tone(GIANT, 0.16 * near_giant * (0.3 + gas) * body)
    # glowing gas lights the space around it: a soft bloom keeps it from looking painted.
    light = light + 0.5 * blur(light, 14) + 0.35 * blur(light, 45)

    # stars: thickest where the gas is, hidden behind the dust.
    rng = np.random.default_rng(seed + 11)
    py_rng = random.Random(seed)
    stars = np.zeros((height, width, 3))
    weight = (0.12 + gas + 0.6 * core) * np.sqrt(body) * (1 - 0.85 * dust)
    weight = weight / weight.sum()
    for index in rng.choice(width * height, size=2400, p=weight.ravel()):
        sy, sx = divmod(int(index), width)
        brightness = py_rng.random() ** 7  # many faint stars, a few bright ones
        add_star(
            stars,
            sx + py_rng.random() - 0.5,
            sy + py_rng.random() - 0.5,
            peak=0.12 + 0.9 * brightness,
            sigma=0.65 + 1.2 * brightness ** 2,
            color=pick_color(py_rng),
            halo=0.12 if brightness > 0.85 else 0.0,
        )
    add_star(stars, gx, gy, peak=1.0, sigma=1.9, color="#ffd7a8", halo=0.2)

    sky = srgb_to_linear(hex_rgb(SKY))
    final = sky * (1 - 0.55 * dust * body)[..., None] + light + stars
    color, alpha = over_sky(final)
    dither = rng.random((height, width, 4)) - rng.random((height, width, 4))
    rgba = np.dstack([color * 255, alpha * 255]) + dither * 0.5
    image = Image.fromarray(np.clip(np.rint(rgba), 0, 255).astype(np.uint8), "RGBA")
    image.save(OUT / name, "WEBP", quality=86, alpha_quality=92, method=6)
    print(f"{name}: {(OUT / name).stat().st_size / 1024:.0f} KB")


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    make_star_tiles()
    make_nebula(
        "nebula-left.webp", "left", 71,
        swirls=((380, 0.2, 260, 3.6), (560, 0.55, 220, -3.0), (330, 0.82, 280, 3.2)),
        giant=(470, 0.38, 70),
    )
    make_nebula(
        "nebula-right.webp", "right", 640,
        swirls=((520, 0.12, 230, -3.3), (360, 0.45, 270, 3.4), (540, 0.78, 240, -2.9)),
        giant=(420, 0.66, 60),
    )


if __name__ == "__main__":
    main()
