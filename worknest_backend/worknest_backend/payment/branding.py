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
    # Stripe refuses a logo inside the box, which shows its own.
    if settings.PAYMENT_ICON_URL and not settings.STRIPE_PUBLISHABLE_KEY:
        branding['icon'] = {'type': 'url', 'url': settings.PAYMENT_ICON_URL}
    return branding


def place(done, cancelled):
    """Where people pay: in a box on the website, or on Stripe's own page when the publishable key is missing."""
    if settings.STRIPE_PUBLISHABLE_KEY:
        return {'ui_mode': 'embedded_page', 'return_url': done}
    return {'success_url': done, 'cancel_url': cancelled}


def opened(session):
    """What the website needs to show the payment that was just opened."""
    if settings.STRIPE_PUBLISHABLE_KEY:
        return {'client_secret': session.client_secret, 'publishable_key': settings.STRIPE_PUBLISHABLE_KEY}
    return {'url': session.url}


def note(text):
    """A line next to the pay button."""
    return {'submit': {'message': text}}
