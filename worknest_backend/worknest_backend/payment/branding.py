"""How Stripe's payment page looks: the name, logo and colours of the website."""
from django.conf import settings


def look():
    """For every payment page that is opened. The colours are those of the website's first theme."""
    branding = {
        'display_name': 'WorkNest',
        'background_color': '#120d2b',
        'button_color': '#7c3aed',
        'border_style': 'rounded',
        'font_family': 'be_vietnam_pro',
    }
    if settings.PAYMENT_ICON_URL:
        branding['icon'] = {'type': 'url', 'url': settings.PAYMENT_ICON_URL}
    return branding


def note(text):
    """A line next to the pay button."""
    return {'submit': {'message': text}}
