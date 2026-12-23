import json
import math
import random
import re
from datetime import time
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import urlopen
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from django.conf import settings
from kerykeion import AstrologicalSubject, KerykeionChartSVG

# the wheel on the night sky, in the hour before sunrise: warm ivory linework and
# element tints like first light on clay, saffron, sage and dusk violet.
NIGHT = "#10153b"  # the page's sky; keep in step with --night in style.css
WHEEL_GROUND = "#151a40"  # a shade lighter, inside the rings
IVORY_LINE = "#efe5d3"
IVORY_LABEL = "#fbf6ec"
FIRST_LIGHT = "#e9bf7c"

# (segment tint, glyph color) for each element. glyphs keep at least 3:1 on their tint.
ELEMENT_COLORS = {
    "fire": ("#e0a050", "#f5c879"),
    "earth": ("#c06a55", "#f0a690"),
    "air": ("#8a7fd0", "#c4baf5"),
    "water": ("#5fae93", "#9fdcc0"),
}
SIGN_ELEMENTS = (
    "fire", "earth", "air", "water",
    "fire", "earth", "air", "water",
    "fire", "earth", "air", "water",
)
SIGN_INDEX = {
    "Ari": 0, "Tau": 1, "Gem": 2, "Can": 3,
    "Leo": 4, "Vir": 5, "Lib": 6, "Sco": 7,
    "Sag": 8, "Cap": 9, "Aqu": 10, "Pis": 11,
}
PLANET_VARIABLES = (
    "sun", "moon", "mercury", "venus", "mars", "jupiter", "saturn",
    "true-node", "mean-node",
)

# muted aspect colors that stay visible on the night ground without glowing.
ASPECT_COLORS = {
    "conjunction": "#d9b46c",
    "semi-sextile": "#a8a0cc",
    "semi-square": "#c98d7c",
    "sextile": "#9ca5dc",
    "quintile": "#8fb8b1",
    "square": "#cf8571",
    "trine": "#94c3a5",
    "sesquiquadrate": "#c89c78",
    "biquintile": "#abb98c",
    "quincunx": "#89b4b9",
    "opposition": "#d58e9c",
}

WHEEL_CENTER = 240
ANGLE_CUSP_VARIABLES = ("chiron", "first-house", "tenth-house", "seventh-house")
# set on the root <svg> once the wheel has this styling, so it is never applied twice.
NIGHT_STYLE_MARK = "data-wheel-style='night'"


# a point on the wheel, measured clockwise from the top.
def polar(radius, degrees):
    angle = math.radians(degrees)
    return (
        WHEEL_CENTER + radius * math.sin(angle),
        WHEEL_CENTER - radius * math.cos(angle),
    )


# the sky color behind the rings, so the page's stars never show inside the chart.
def build_wheel_ground():
    return (
        f"<circle class='wheel-ground' cx='{WHEEL_CENTER}' cy='{WHEEL_CENTER}' r='240' "
        f"style='fill: var(--night, {NIGHT})' pointer-events='none'/>"
    )


# the wheel as the sun before it rises: fine rays of uneven length fan out above
# the wheel's horizontal and fade in and out. no ring is drawn, so nothing outside
# the wheel reads as a frame.
def build_corona():
    rng = random.Random(1961)
    rays = {0.45: [], 0.65: [], 0.9: []}
    degrees = -82.0
    while degrees <= 82.0:
        reach = math.cos(math.radians(degrees * 0.95)) ** 1.15
        length = 8 + 46 * reach * rng.uniform(0.25, 1.0)
        if rng.random() < 0.09:
            length = 34 + 22 * reach
        base = 245 + rng.uniform(0, 10)
        x0, y0 = polar(base, degrees)
        x1, y1 = polar(base + length, degrees)
        roll = rng.random()
        width = 0.45 if roll < 0.55 else 0.65 if roll < 0.88 else 0.9
        rays[width].append(f"M{x0:.1f} {y0:.1f}L{x1:.1f} {y1:.1f}")
        degrees += rng.uniform(1.8, 3.9)
    paths = "".join(
        f"<path d='{''.join(segments)}' stroke-width='{width}'/>"
        for width, segments in rays.items()
    )
    return (
        "<g class='wheel-corona' pointer-events='none'>"
        "<defs>"
        f"<radialGradient id='wheel-rays' gradientUnits='userSpaceOnUse' "
        f"cx='{WHEEL_CENTER}' cy='{WHEEL_CENTER}' r='300'>"
        f"<stop offset='0.815' stop-color='{FIRST_LIGHT}' stop-opacity='0'/>"
        f"<stop offset='0.85' stop-color='{FIRST_LIGHT}' stop-opacity='0.72'/>"
        f"<stop offset='0.9' stop-color='{FIRST_LIGHT}' stop-opacity='0.38'/>"
        f"<stop offset='0.99' stop-color='{FIRST_LIGHT}' stop-opacity='0'/>"
        "</radialGradient>"
        "</defs>"
        f"<g fill='none' stroke='url(#wheel-rays)' stroke-linecap='round'>{paths}</g>"
        "</g>"
    )


# one lotus petal as a closed curve from the base radius out to the tip.
def petal(base, tip, degrees, half_width):
    x0, y0 = polar(base, degrees)
    x1, y1 = polar(tip, degrees)
    near = base + (tip - base) * 0.35
    far = base + (tip - base) * 0.8
    la = polar(near, degrees - half_width)
    lb = polar(far, degrees - half_width * 0.55)
    ra = polar(far, degrees + half_width * 0.55)
    rb = polar(near, degrees + half_width)
    return (
        f"M{x0:.1f} {y0:.1f}C{la[0]:.1f} {la[1]:.1f} {lb[0]:.1f} {lb[1]:.1f} {x1:.1f} {y1:.1f}"
        f"C{ra[0]:.1f} {ra[1]:.1f} {rb[0]:.1f} {rb[1]:.1f} {x0:.1f} {y0:.1f}Z"
    )


# a faint twelve-petal lotus behind the aspect lines, with a saffron bindu.
def build_lotus():
    outer = "".join(petal(22, 104, step * 30, 15) for step in range(12))
    inner = "".join(petal(22, 66, step * 30 + 15, 13) for step in range(12))
    return (
        "<g class='wheel-lotus' pointer-events='none' fill='none' "
        f"stroke='{IVORY_LINE}' stroke-linecap='round' stroke-linejoin='round'>"
        f"<path d='{outer}' stroke-width='0.6' stroke-opacity='0.2'/>"
        f"<path d='{inner}' stroke-width='0.55' stroke-opacity='0.09'/>"
        f"<circle cx='{WHEEL_CENTER}' cy='{WHEEL_CENTER}' r='2.2' "
        f"fill='{FIRST_LIGHT}' fill-opacity='0.7' stroke='none'/>"
        "</g>"
    )


# fine ivory lines across the zodiac ring at each sign boundary, read from the
# zodiac segments themselves so they follow any rotation.
def build_sign_lines(svg):
    zodiac = re.search(r"<g kr:node='Zodiac'>(.*?)<!-- First Circle -->", svg, re.DOTALL)
    if not zodiac:
        return ""
    lines = []
    for x, y in re.findall(r"<path d='M240,240 L([-\d.]+),([-\d.]+) A240,240", zodiac.group(1)):
        dx, dy = float(x) - WHEEL_CENTER, float(y) - WHEEL_CENTER
        length = math.hypot(dx, dy) or 1
        ux, uy = dx / length, dy / length
        lines.append(
            f"M{WHEEL_CENTER + ux * 204:.1f} {WHEEL_CENTER + uy * 204:.1f}"
            f"L{WHEEL_CENTER + ux * 240:.1f} {WHEEL_CENTER + uy * 240:.1f}"
        )
    return (
        "<g class='wheel-sign-lines' pointer-events='none' fill='none' "
        f"stroke='{IVORY_LINE}' stroke-width='0.7' stroke-opacity='0.3'>"
        f"<path d='{''.join(lines)}'/></g>"
    )


# change only line weights, dashes and opacities so the wheel reads on the
# night ground. positions and shapes stay exactly as kerykeion drew them.
def restyle_for_night(svg):
    svg = re.sub(
        r"(fill:var\(--kerykeion-chart-color-zodiac-bg-\d+\); fill-opacity: )0\.5;",
        r"\g<1>0.3;",
        svg,
    )
    # the outermost circle is hidden; the degree ticks and tints are the wheel's edge.
    svg = re.sub(
        r"(<g kr:node='First_Circle'>\s*<circle [^>]*?style=')[^']*'",
        r"\g<1>fill: none; stroke: none;'",
        svg,
        count=1,
    )
    bead = 2 * math.pi * 204 / 270
    svg = re.sub(
        r"(<g kr:node='Second_Circle'>\s*<circle [^>]*?style=')[^']*'",
        lambda match: (
            f"{match.group(1)}fill: var(--kerykeion-chart-color-paper-1); fill-opacity: .72; "
            "stroke: var(--kerykeion-chart-color-zodiac-radix-ring-1); stroke-opacity: .6; "
            f"stroke-width: 1.6px; stroke-linecap: round; stroke-dasharray: 0 {bead:.4f}'"
        ),
        svg,
        count=1,
    )
    svg = re.sub(
        r"(<g kr:node='Third_Circle'>\s*<circle [^>]*?style=')[^']*'",
        r"\g<1>fill: var(--kerykeion-chart-color-paper-1); fill-opacity: .88; "
        r"stroke: var(--kerykeion-chart-color-zodiac-radix-ring-0); stroke-opacity: .55; "
        r"stroke-width: .8px'",
        svg,
        count=1,
    )
    svg = svg.replace(
        "stroke: var(--kerykeion-chart-color-paper-0); stroke-width: 1px; stroke-opacity:.9;",
        "stroke: var(--kerykeion-chart-color-paper-0); stroke-width: .8px; stroke-opacity: .55;",
    )

    # the four angles keep a fine solid line; the other cusps become dotted.
    def cusp(match):
        variable = match.group(2)
        if variable in ANGLE_CUSP_VARIABLES:
            weight = "stroke-width: .9px; stroke-opacity: .6;"
        else:
            weight = (
                "stroke-width: 1.1px; stroke-linecap: round; "
                "stroke-dasharray: 0 3.2; stroke-opacity: .55;"
            )
        return f"{match.group(1)}style='stroke: var(--kerykeion-chart-color-{variable}); {weight}'"

    svg = re.sub(
        r"(<g kr:node='Cusp'><line [^>]*?)style='stroke: var\(--kerykeion-chart-color-([a-z-]+)\); "
        r"stroke-width: 1px; stroke-dasharray:3,2; stroke-opacity:\.4;'",
        cusp,
        svg,
    )
    svg = re.sub(
        r"(<line class='aspect' [^>]*?style='stroke: var\(--kerykeion-chart-color-[a-z-]+\); )"
        r"stroke-width: 1; stroke-opacity: \.9;",
        r"\g<1>stroke-width: .9; stroke-opacity: .82;",
        svg,
    )
    svg = re.sub(
        r"(<symbol id='(?:Ascendant|Descendant|Medium_Coeli|Imum_Coeli)'>\s*<text y='20' style=')"
        r"(?!font-family)",
        r"\g<1>font-family: Sahitya, Georgia, serif; font-weight: 400; ",
        svg,
    )
    return svg


# make global array so the 4 angels I want in the chart are included on top of the 7 planets and true nodes in active_points
TRADITIONAL_CHART_POINTS = [ 
    'Sun',
    'Moon',
    'Mercury',
    'Venus',
    'Mars',
    'Jupiter',
    'Saturn',
    'True_Node',
    'Ascendant',
    'Descendant',
    'Medium_Coeli',
    'Imum_Coeli',
]


class BirthplaceLookupError(ValueError):
    """Raised when a typed birthplace cannot be resolved to chart coordinates."""


# look up a typed birthplace and validate its coordinates and time zone.
def resolve_birthplace(query):
    if not settings.GEOAPIFY_API_KEY:
        raise BirthplaceLookupError(
            "Birthplace lookup is not configured. Choose a suggested location "
            "or leave the birthplace blank."
        )

    parameters = urlencode({
        "text": query,
        "type": "city",
        "format": "json",
        "limit": 1,
        "apiKey": settings.GEOAPIFY_API_KEY,
    })
    url = f"https://api.geoapify.com/v1/geocode/search?{parameters}"
    try:
        with urlopen(url, timeout=8) as response:
            payload = json.loads(response.read())
    except (HTTPError, URLError, TimeoutError, json.JSONDecodeError) as exc:
        raise BirthplaceLookupError(
            "The birthplace lookup service could not be reached. Please try "
            "again or choose a suggested location."
        ) from exc

    if not isinstance(payload, dict):
        raise BirthplaceLookupError(
            "The birthplace lookup returned an unexpected response. Please "
            "choose a suggested location or try again."
        )
    results = payload.get("results", [])
    place = results[0] if results else None
    if not isinstance(place, dict):
        raise BirthplaceLookupError(
            "We could not find that birthplace. Choose a suggested location "
            "or check the spelling."
        )

    timezone_details = place.get("timezone")
    timezone_name = (
        timezone_details.get("name")
        if isinstance(timezone_details, dict)
        else None
    )
    latitude = place.get("lat")
    longitude = place.get("lon")
    place_id = place.get("place_id")
    if not isinstance(timezone_name, str) or not timezone_name or not place_id:
        raise BirthplaceLookupError(
            "That location did not include the required time-zone details. "
            "Choose a more specific birthplace suggestion."
        )
    try:
        latitude = float(latitude)
        longitude = float(longitude)
    except (TypeError, ValueError) as exc:
        raise BirthplaceLookupError(
            "That location did not include valid coordinates. Choose a "
            "suggested birthplace."
        ) from exc
    if (
        not math.isfinite(latitude)
        or not math.isfinite(longitude)
        or not -90 <= latitude <= 90
        or not -180 <= longitude <= 180
    ):
        raise BirthplaceLookupError(
            "That location returned coordinates outside the valid range. "
            "Choose a suggested birthplace."
        )
    try:
        ZoneInfo(timezone_name)
    except (ZoneInfoNotFoundError, ValueError) as exc:
        raise BirthplaceLookupError(
            "The birthplace lookup returned an invalid time zone. Choose a "
            "suggested location or try a more specific place."
        ) from exc
    return {
        "birthplace": place.get("formatted") or query,
        "location_id": place_id,
        "latitude": latitude,
        "longitude": longitude,
        "birth_timezone": timezone_name,
        "has_birth_location": True,
    }


# calculate chart placements with the selected zodiac and house methods.
def calculate_birth_chart(data, timezone_name):
    birth_date = data["birth_date"]
    birth_time = data["birth_time"]
    has_birth_location = data.get("has_birth_location", True)
    zodiac_system = data.get("zodiac_system", "tropical")
    house_system = data.get("house_system", "whole_sign")

    zodiac_types = {"tropical": "Tropic", "sidereal": "Sidereal"}
    house_systems = {"whole_sign": "W", "placidus": "P"}
    if zodiac_system not in zodiac_types or house_system not in house_systems:
        raise ValueError("Choose a supported zodiac and house system.")

    if not has_birth_location:
        birth_time = data.get("birth_time")
        hour = birth_time.hour if birth_time else 12
        minute = birth_time.minute if birth_time else 0
        latitude = 0
        longitude = 0
        timezone_name = "UTC"
    elif birth_time is None:
        hour = 12
        minute = 0
        latitude = data["latitude"]
        longitude = data["longitude"]
    else:
        hour = birth_time.hour
        minute = birth_time.minute
        latitude = data["latitude"]
        longitude = data["longitude"]

    chart_options = {
        "name": data.get("name") or "Your Chart",
        "year": birth_date.year,
        "month": birth_date.month,
        "day": birth_date.day,
        "hour": hour,
        "minute": minute,
        "lat": latitude,
        "lng": longitude,
        "tz_str": timezone_name,
        "online": False,
        "zodiac_type": zodiac_types[zodiac_system],
        "houses_system_identifier": house_systems[house_system],
    }
    if zodiac_system == "sidereal":
        chart_options["sidereal_mode"] = "LAHIRI"

    return AstrologicalSubject(**chart_options)


# find planets that cross a sign boundary during the birth date.
def calculate_daily_sign_changes(data):
    """Return planets whose selected zodiac signs differ across the UTC date."""
    birth_date = data["birth_date"]
    zodiac_type = (
        "Sidereal" if data.get("zodiac_system") == "sidereal" else "Tropic"
    )
    chart_options = {
        "name": "Daily Sign Check",
        "year": birth_date.year,
        "month": birth_date.month,
        "day": birth_date.day,
        "lat": 0,
        "lng": 0,
        "tz_str": "UTC",
        "online": False,
        "zodiac_type": zodiac_type,
        "houses_system_identifier": "W",
    }
    if zodiac_type == "Sidereal":
        chart_options["sidereal_mode"] = "LAHIRI"

    sign_names = (
        "Aries", "Taurus", "Gemini", "Cancer",
        "Leo", "Virgo", "Libra", "Scorpio",
        "Sagittarius", "Capricorn", "Aquarius", "Pisces",
    )
    day_start = AstrologicalSubject(
        **chart_options,
        hour=0,
        minute=0,
    )
    day_end = AstrologicalSubject(
        **chart_options,
        hour=23,
        minute=59,
    )
    planet_names = ("Sun", "Moon", "Mercury", "Venus", "Mars", "Jupiter", "Saturn")
    changed_signs = {}
    for name in planet_names:
        start_sign = sign_names[getattr(day_start, name.lower()).sign_num]
        end_sign = sign_names[getattr(day_end, name.lower()).sign_num]
        if start_sign != end_sign:
            changed_signs[name] = [start_sign, end_sign]
    return changed_signs

# render the chart wheel and apply the app's display styling.
def generate_chart_svg(chart, show_houses=True):
    # traditional active points excludes uranus, neptune, pluto, chiron, and lilith
    # takes the astrological subject object and creates a chart data object specifically to render
    drawer = KerykeionChartSVG(chart, active_points=TRADITIONAL_CHART_POINTS)
    svg = drawer.makeWheelOnlyTemplate()
    svg = re.sub(
        r"<title>.*?</title>",
        "<title>Birth Chart</title>",
        svg,
        count=1,
        flags=re.DOTALL,
    )
    # remove houses from made svg if show houses is False, as determined by no birth time given
    if not show_houses:
        svg = remove_houses_from_svg(svg)
    return style_chart_svg(svg)


# give a kerykeion wheel the night-sky look. charts saved before this look was
# added are stored with the old colors, so the chart page runs them through here
# too; a wheel that already has the look comes back unchanged.
def style_chart_svg(svg):
    if not svg or NIGHT_STYLE_MARK in svg or "--kerykeion-chart-color-" not in svg:
        return svg
    color_overrides = {
        "paper-0": IVORY_LINE,
        "paper-1": WHEEL_GROUND,
        "chiron": IVORY_LABEL,
        "house-number": IVORY_LABEL,
        "houses-radix-line": IVORY_LINE,
        "houses-transit-line": IVORY_LINE,
        "first-house": IVORY_LABEL,
        "tenth-house": IVORY_LABEL,
        "seventh-house": IVORY_LABEL,
        "fourth-house": IVORY_LABEL,
    }
    color_overrides.update(ASPECT_COLORS)
    color_overrides.update({
        f"zodiac-radix-ring-{index}": IVORY_LINE
        for index in range(4)
    })
    color_overrides.update({
        f"zodiac-transit-ring-{index}": IVORY_LINE
        for index in range(4)
    })
    for sign_index, element in enumerate(SIGN_ELEMENTS):
        background, foreground = ELEMENT_COLORS[element]
        color_overrides[f"zodiac-bg-{sign_index}"] = background
        color_overrides[f"zodiac-icon-{sign_index}"] = foreground
    for variable, color in color_overrides.items():
        svg = re.sub(
            rf"(--kerykeion-chart-color-{re.escape(variable)}):\s*#[0-9a-f]{{3,8}}",
            rf"\1: {color}",
            svg,
            flags=re.IGNORECASE,
        )
    # an older saved chart already carries a style here; it is replaced, not repeated.
    chart_point = re.compile(
        r"(<g kr:node='ChartPoint'[^>]*?kr:sign='([A-Za-z]+)'[^>]*?)(?: style='[^']*')?(>)"
    )

    # color each chart point according to its zodiac sign element.
    def color_chart_point(match):
        sign_index = SIGN_INDEX.get(match.group(2))
        if sign_index is None:
            return match.group(0)
        foreground = ELEMENT_COLORS[SIGN_ELEMENTS[sign_index]][1]
        style = ";".join(
            f"--kerykeion-chart-color-{variable}: {foreground}"
            for variable in PLANET_VARIABLES
        )
        return f"{match.group(1)} style='{style}'{match.group(3)}"

    svg = chart_point.sub(color_chart_point, svg)
    house_number_pattern = re.compile(
        r"<g kr:node='HouseNumber'><text[^>]*><tspan "
        r"x='([^']+)' y='([^']+)'>(\d{1,2})</tspan></text></g>"
    )
    # restyle the house numbers for clear contrast on the night ground.
    svg = house_number_pattern.sub(
        lambda match: (
            f"<g kr:node='HouseNumber'><text "
            f"style='fill: {IVORY_LABEL}; font-size: 14px; font-weight: 500; "
            f"font-family: Mukta, sans-serif'><tspan x='{match.group(1)}' "
            f"y='{match.group(2)}'>{match.group(3)}</tspan></text></g>"
        ),
        svg,
    )
    svg = restyle_for_night(svg)
    # room around the wheel for the corona; the wheel stays centred.
    svg = svg.replace("viewBox='40 40 500 500'", "viewBox='-10 -10 600 570'", 1)
    # no paper-colored rectangle behind the wheel: it sits on the page's night sky.
    svg = svg.replace(
        "background-color: var(--kerykeion-chart-color-paper-1)",
        "background-color: transparent",
        1,
    )
    # ornaments sit in their own groups, outside the chart's data groups.
    sign_lines = build_sign_lines(svg)
    svg = re.sub(
        r"(<g kr:node='Main_Content'[^>]*>)",
        lambda match: match.group(1) + build_wheel_ground() + build_corona(),
        svg,
        count=1,
    )
    svg = svg.replace("<!-- First Circle -->", sign_lines + "<!-- First Circle -->", 1)
    svg = svg.replace("<!-- Transit_Ring -->", build_lotus() + "<!-- Transit_Ring -->", 1)
    return re.sub(r"<svg\b", f"<svg {NIGHT_STYLE_MARK}", svg, count=1)


# remove house details when the birth time is unknown.
def remove_houses_from_svg(svg):
    houses_start = svg.find('<!-- Houses -->')
    planets_start = svg.find('<!-- Planets -->')

    if houses_start != -1 and planets_start != -1:
        svg = svg[:houses_start] + svg[planets_start:]

    return svg