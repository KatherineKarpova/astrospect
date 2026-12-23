from django import template

from astrospect.services import style_chart_svg


register = template.Library()


SIGN_NAMES = {
    'Ari': 'Aries',
    'Tau': 'Taurus',
    'Gem': 'Gemini',
    'Can': 'Cancer',
    'Leo': 'Leo',
    'Vir': 'Virgo',
    'Lib': 'Libra',
    'Sco': 'Scorpio',
    'Sag': 'Sagittarius',
    'Cap': 'Capricorn',
    'Aqu': 'Aquarius',
    'Pis': 'Pisces',
}


@register.filter
# expand the abbreviated zodiac sign used in chart data.
def full_sign(sign):
    return SIGN_NAMES.get(sign, sign)


@register.filter
# show a chart saved before the night-sky look with that look too.
def night_wheel(svg):
    return style_chart_svg(svg)