"""Where a city is on the map, so that jobs can be found by distance.

"Tampa, FL" -> Place(city='Tampa', state='Florida', country='USA', lat=27.9475, lng=-82.4584)
The list data/cities.tsv has the cities of the USA and India with 5,000 people or more, the biggest first.
"""
import math
import re
from functools import lru_cache
from pathlib import Path
from typing import NamedTuple, Optional

from . import search

CITIES = Path(__file__).parent / 'data' / 'cities.tsv'
COUNTRIES = {'US': 'USA', 'IN': 'India'}
COUNTRY_NAMES = {
    'usa': 'USA', 'us': 'USA', 'united states': 'USA', 'united states of america': 'USA', 'america': 'USA', 'india': 'India'}
US_STATES = {
    'al': 'Alabama', 'ak': 'Alaska', 'az': 'Arizona', 'ar': 'Arkansas', 'ca': 'California', 'co': 'Colorado',
    'ct': 'Connecticut', 'de': 'Delaware', 'dc': 'District of Columbia', 'fl': 'Florida', 'ga': 'Georgia', 'hi': 'Hawaii',
    'id': 'Idaho', 'il': 'Illinois', 'in': 'Indiana', 'ia': 'Iowa', 'ks': 'Kansas', 'ky': 'Kentucky', 'la': 'Louisiana',
    'me': 'Maine', 'md': 'Maryland', 'ma': 'Massachusetts', 'mi': 'Michigan', 'mn': 'Minnesota', 'ms': 'Mississippi',
    'mo': 'Missouri', 'mt': 'Montana', 'ne': 'Nebraska', 'nv': 'Nevada', 'nh': 'New Hampshire', 'nj': 'New Jersey',
    'nm': 'New Mexico', 'ny': 'New York', 'nc': 'North Carolina', 'nd': 'North Dakota', 'oh': 'Ohio', 'ok': 'Oklahoma',
    'or': 'Oregon', 'pa': 'Pennsylvania', 'ri': 'Rhode Island', 'sc': 'South Carolina', 'sd': 'South Dakota',
    'tn': 'Tennessee', 'tx': 'Texas', 'ut': 'Utah', 'vt': 'Vermont', 'va': 'Virginia', 'wa': 'Washington',
    'wv': 'West Virginia', 'wi': 'Wisconsin', 'wy': 'Wyoming',
}
OTHER_NAMES = {'new york': 'new york city', 'nyc': 'new york city', 'washington dc': 'washington'}
# Written alone, these mean the city and not the state.
CITY_FIRST = {'new york', 'washington', 'delhi', 'chandigarh', 'puducherry'}
KM_PER_DEGREE = 111.2
FIELDS = ('latitude', 'longitude', 'city', 'state', 'country')  # of a job


class Place(NamedTuple):
    city: Optional[str]  # None when only a state was written
    state: str
    country: str
    lat: Optional[float] = None
    lng: Optional[float] = None

    @property
    def name(self):
        return ', '.join(filter(None, (self.city, self.state)))

    def of_jobs(self):
        """Filter for the jobs in this city, or in this state."""
        return {name: getattr(self, name) for name in ('city', 'state', 'country') if getattr(self, name)}


def _key(text):
    """One way of writing: "St. Petersburg" and "Saint Petersburg", "Cochin" and "Kochi" are the same."""
    words = re.sub(r'[^\w\s]', '', text.lower().replace('-', ' ')).split()
    name = ' '.join({'saint': 'st', 'fort': 'ft', 'mount': 'mt'}.get(word, word) for word in words)
    return search.same_names(OTHER_NAMES.get(name, name))


@lru_cache(maxsize=1)
def _cities():
    """All places, the places of every name, and the states."""
    places, names, states = [], {}, {}
    for line in CITIES.read_text(encoding='utf-8').splitlines():
        if line.startswith('#'):
            continue
        city, state, country, lat, lng = line.split('\t')
        place = Place(city, state, COUNTRIES[country], float(lat), float(lng))
        places.append(place)
        names.setdefault(_key(city), []).append(place)
        states.setdefault(_key(state), Place(None, state, COUNTRIES[country]))
    return places, names, states


def _state(text):
    code = re.sub(r'[^a-z]', '', text.lower())
    if len(code) == 2 and code in US_STATES:
        return Place(None, US_STATES[code], 'USA')
    return _cities()[2].get(_key(text))


def _city(text, state, country):
    """The biggest city with this name, in this state and country when they are known."""
    for place in _cities()[1].get(_key(text), ()):
        if (state is None or place.state == state.state) and country in (None, place.country):
            return place
    return None


@lru_cache(maxsize=2000)
def find(text):
    """The place that a text such as "Infopark, Kochi, Kerala" or "tampa fl" means, or None."""
    parts = [part.strip() for part in re.sub(r'\b\d{5,6}(-\d{4})?\b', ' ', text or '').split(',') if part.strip()]
    country = COUNTRY_NAMES.get(_plain(parts[-1])) if parts else None
    if country:
        parts.pop()
    if not parts:
        return None
    state = None
    if len(parts) > 1:
        state = _state(parts[-1])
        if state:
            parts.pop()
    elif _key(parts[0]) not in map(_key, CITY_FIRST):
        state = _state(parts[0])
        if state:
            return state if country in (None, state.country) else None
    for part in reversed(parts):  # the street or the building comes first, the city last
        place = _city(part, state, country) or (None if state else _without_commas(part, country))
        if place:
            return place
    return state if state and country in (None, state.country) else None


def _plain(text):
    return re.sub(r'[^a-z ]', '', text.lower()).strip()


def _without_commas(text, country):
    """ "tampa fl", "new york ny usa", "kochi kerala" """
    words = text.split()
    for count in (4, 3, 2, 1):
        if country is None and len(words) > count and _plain(' '.join(words[-count:])) in COUNTRY_NAMES:
            country, words = COUNTRY_NAMES[_plain(' '.join(words[-count:]))], words[:-count]
            break
    name = ' '.join(words)
    for count in (3, 2, 1):
        state = _state(' '.join(words[-count:])) if len(words) > count else None
        place = state and _city(' '.join(words[:-count]), state, country)
        if place:
            return place
    return _city(name, None, country)


def nearest(lat, lng, limit=50):
    """The city around this point, to tell people where we think they are. None if it is far from every city."""
    shrink = math.cos(math.radians(lat))

    def away(place):
        side = abs(place.lng - lng)
        return math.hypot(place.lat - lat, min(side, 360 - side) * shrink)
    place = min(_cities()[0], key=away)
    return place if away(place) * KM_PER_DEGREE <= limit else None


def suggest(text, limit=5):
    """Cities that start with these letters, the biggest first."""
    start = _key(text)
    typed = re.sub(r'\s+', ' ', text.lower()).strip()
    if len(typed) < 2:
        return []
    found = [place for place in _cities()[0] if place.name.lower().startswith(typed)][:limit]
    known = find(text)
    if start and known and known.city and known not in found:
        found = [known, *found][:limit]
    return [place.name for place in found]


def fill(job):
    """Give a job its map position, city, state and country, from the location that the employer typed."""
    place = find(job.location)
    if place is None:
        return
    if place.city and (job.latitude is None or job.longitude is None):
        job.latitude, job.longitude = place.lat, place.lng
    if not job.city and not job.state:
        job.city, job.state, job.country = place.city, place.state, place.country
