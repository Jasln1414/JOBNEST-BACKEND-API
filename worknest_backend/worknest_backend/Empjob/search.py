"""Smart job search: spelling mistakes, word forms, other names for the same thing, best match first.

Every job keeps its words in search_title, search_place and search_text, written like " develop python ".
They are filled in when a job is saved. After changing the lists below, run: python manage.py rebuild_search
"""
import re
from collections import Counter
from functools import lru_cache

import snowballstemmer
from django.core.cache import cache
from django.db.models import Case, IntegerField, Q, Value, When
from django.utils import timezone

from careers.resume import SKILLS

FIELDS = ('search_title', 'search_place', 'search_text')
MAX_QUERY = 100
MAX_TERMS = 8
VOCABULARY = 'job-search-vocabulary'
VOCABULARY_SECONDS = 300

# Other names -> the name that is searched.
OTHER_NAMES = {
    'javascript': ('js', 'java script'), 'typescript': ('ts',), 'nodejs': ('node',), 'dotnet': ('asp.net',),
    'machine learning': ('ml',), 'artificial intelligence': ('ai',), 'developer': ('dev', 'programmer'),
    'senior': ('sr',), 'junior': ('jr',), 'human resources': ('hr',), 'quality assurance': ('qa',),
    'frontend': ('front end',), 'backend': ('back end',), 'fullstack': ('full stack',),
    'remote': ('work from home', 'wfh'), 'onsite': ('on site', 'work from office'),
    'fulltime': ('full time',), 'parttime': ('part time',), 'internship': ('intern',),
    'productbased': ('product based',), 'servicebased': ('service based',),
    'kochi': ('cochin', 'ernakulam'), 'thiruvananthapuram': ('trivandrum',), 'kozhikode': ('calicut',),
    'thrissur': ('trichur',), 'kannur': ('cannanore',), 'kollam': ('quilon',), 'alappuzha': ('alleppey',),
    'palakkad': ('palghat',), 'bengaluru': ('bangalore',), 'mumbai': ('bombay',), 'chennai': ('madras',),
    'kolkata': ('calcutta',), 'mysuru': ('mysore',), 'mangaluru': ('mangalore',), 'gurugram': ('gurgaon',),
    'puducherry': ('pondicherry',), 'delhi': ('new delhi',), 'pune': ('poona',), 'vadodara': ('baroda',),
    'prayagraj': ('allahabad',), 'varanasi': ('banaras', 'benares'), 'visakhapatnam': ('vizag',), 'nashik': ('nasik',),
    'guwahati': ('gauhati',), 'tiruchirappalli': ('trichy',), 'thoothukudi': ('tuticorin',), 'coimbatore': ('kovai',),
    'udhagamandalam': ('ooty',), 'hubballi': ('hubli',), 'belagavi': ('belgaum',), 'shivamogga': ('shimoga',),
    'kalaburagi': ('gulbarga',), 'thalassery': ('tellicherry',), 'vatakara': ('badagara',),
    'fresher': ('entry level',), 'administrator': ('admin',), 'assistant': ('asst',), 'executive': ('exec',),
    'manager': ('mgr',), 'engineer': ('engr', 'engg'), 'telecaller': ('tele caller', 'telecalling'),
    'receptionist': ('front desk', 'front office'), 'sales': ('salesman', 'saleswoman', 'salesperson'),
    'customer service': ('customer support', 'customer care'), 'teacher': ('tutor',), 'cook': ('chef',),
    'doctor': ('physician',), 'physiotherapist': ('physio',), 'digital marketing': ('online marketing',),
    'business development executive': ('bde',), 'chartered accountant': ('ca',), 'devops': ('dev ops',),
    'excel': ('microsoft excel', 'ms excel'), 'wordpress': ('word press',), 'powerpoint': ('power point',),
}
# Words that say nothing about the job itself.
NOISE = {'a', 'an', 'and', 'the', 'in', 'at', 'for', 'of', 'to', 'with', 'near', 'on', 'or', 'me', 'job', 'jobs', 'vacancy',
         'vacancies', 'opening', 'openings', 'hiring', 'company', 'companies'}
# Asked for in almost every job, so they do not show that a job suits somebody.
SOFT_SKILLS = {'communication', 'leadership', 'teamwork', 'problem solving', 'time management'}

_WORD = re.compile(r'[^\W_]+[+#]*')


def _plain(name):
    return name.lower().replace('.js', 'js').replace('.net', 'dotnet').replace('/', ' ')


def _all_names():
    names = {other: name for name, others in OTHER_NAMES.items() for other in others}
    for skill, others in SKILLS.items():
        for other in (skill.lower(), *others):
            if other not in ('ui design', 'ux design') and other != _plain(skill):  # "design" must stay searchable
                names[other] = _plain(skill)
    return names


NAMES = _all_names()
KNOWN = {word for name in (*NAMES.values(), *map(_plain, SKILLS)) for word in _WORD.findall(name)}
_NAMES = re.compile(
    r'(?<!\w)(?:' + '|'.join(re.escape(name).replace(r'\ ', r'[\s-]+') for name in sorted(NAMES, key=len, reverse=True))
    + r')(?![\w+#])')
_stemmer = snowballstemmer.stemmer('english')


@lru_cache(maxsize=20_000)
def stem(word):
    return _stemmer.stemWord(word)


def same_names(text):
    """The text in small letters, with one name for things that have several."""
    return _NAMES.sub(lambda match: NAMES[re.sub(r'[\s-]+', ' ', match[0])], text.lower())


def _stored(*texts, also=''):
    """Both the words as written and their usual names, once each."""
    text = '\n'.join(filter(None, texts))
    words = _WORD.findall(f'{text.lower()}\n{same_names(text)}\n{same_names(also or "")}')
    return f" {' '.join(dict.fromkeys(map(stem, words)))} " if words else ''


def fill(job):
    place = (job.location, job.city, job.state, job.country)
    job.search_title = _stored(job.title)
    job.search_place = _stored(*place)
    job.search_text = _stored(
        job.title, job.employer.user.full_name, job.industry, *place, job.jobmode, job.jobtype, job.experience,
        job.about, job.responsibility, also=job.company_type)


def rebuild(jobs):
    """Fill in the words of these jobs again, without loading all of them at once."""
    batch = []
    for job in jobs.select_related('employer__user').iterator(chunk_size=500):
        fill(job)
        batch.append(job)
        if len(batch) == 500:
            jobs.model.objects.bulk_update(batch, FIELDS)
            batch = []
    if batch:
        jobs.model.objects.bulk_update(batch, FIELDS)


def open_jobs():
    from .models import Jobs
    return Jobs.objects.filter(active=True).filter(
        Q(applyBefore__isnull=True) | Q(applyBefore__gte=timezone.localdate()))


def terms_of(text):
    """The words to search for, in the order they were typed."""
    words = dict.fromkeys(_WORD.findall(same_names(text[:MAX_QUERY])))
    return [word for word in words if word not in NOISE][:MAX_TERMS]


def vocabulary():
    """Words of the open jobs, and how often they are used."""
    words = cache.get(VOCABULARY)
    if words is None:
        words = Counter(KNOWN)
        rows = open_jobs().values_list(
            'title', 'industry', 'location', 'city', 'state', 'employer__user__full_name')
        for row in rows.iterator():
            words.update(_WORD.findall(' '.join(filter(None, row)).lower()))
        words = {word: count for word, count in words.items() if len(word) > 3 and not word.isdigit()}
        cache.set(VOCABULARY, words, VOCABULARY_SECONDS)
    return words


def distance(a, b):
    """How many typing mistakes lie between two words; two swapped letters are one mistake."""
    before, last = None, list(range(len(b) + 1))
    for i, x in enumerate(a, 1):
        row = [i]
        for j, y in enumerate(b, 1):
            cost = min(last[j] + 1, row[-1] + 1, last[j - 1] + (x != y))
            if i > 1 and j > 1 and x == b[j - 2] and a[i - 2] == y:
                cost = min(cost, before[j - 2] + 1)
            row.append(cost)
        before, last = last, row
    return last[-1]


def corrected(word):
    """The word that was probably meant, or None."""
    if len(word) < 4 or word in KNOWN or not word.isalpha():
        return None
    allowed = 2 if len(word) >= 8 else 1
    letters, found = set(word), []
    for other, count in vocabulary().items():
        if abs(len(other) - len(word)) > allowed or len(letters ^ set(other)) > 2 * allowed:
            continue
        if len(word) <= 5 and len(other) == len(word) and sorted(other) != sorted(word):
            continue  # in short words another letter is usually another word: "salem", "sales"
        mistakes = distance(word, other)
        if 0 < mistakes <= allowed:
            found.append((mistakes, other[0] != word[0], -count, other))
    return min(found)[-1] if found else None


class Query:
    """Typed words, matched with the words of the open jobs."""

    def __init__(self, text, field='search_text'):
        self.typed = text[:MAX_QUERY]
        self.field = field
        self.patterns = []
        self.shown = self.typed
        for word in terms_of(self.typed):
            self.patterns.append(self._match(word))

    @property
    def correction(self):
        """What was searched instead, when a word was misspelled."""
        return self.shown if self.shown != self.typed else None

    def _found(self, pattern):
        return open_jobs().filter(**{f'{self.field}__contains': pattern}).exists()

    def _match(self, word):
        root = stem(word)
        exact = f' {root} '
        if self._found(exact) or word in KNOWN:
            return exact
        start = f' {root if word.startswith(root) else word}'
        if len(word) > 1 and self._found(start):  # still typing: "pyth"
            return start
        meant = corrected(word)
        if meant is None:
            return exact
        self.shown = re.sub(rf'(?<!\w){re.escape(word)}(?!\w)', meant, self.shown, flags=re.IGNORECASE)
        # The correction may be another name too: "bangalor" -> "bangalore" -> "bengaluru".
        return f" {stem(_WORD.findall(same_names(meant))[0])} "

    def condition(self):
        """Every word is in the job."""
        return Q(*((f'{self.field}__contains', pattern) for pattern in self.patterns))

    def filter(self, jobs):
        """Jobs that have every word."""
        return jobs.filter(self.condition())

    def score(self):
        """Words in the title count most, then the place, then the rest of the job."""
        score = _points(Q(title__icontains=self.shown.strip()), 3) if self.shown.strip() else Value(0)
        for pattern in self.patterns:
            score = score + _points(Q(search_title__contains=pattern), 4) + _points(Q(search_place__contains=pattern), 2)
        return score


def _points(condition, points):
    return Case(When(condition, then=Value(points)), default=Value(0), output_field=IntegerField())


def _skill_patterns(skills):
    patterns = {}
    for skill in skills:
        words = tuple(f' {stem(word)} ' for word in terms_of(skill))
        if words and words not in patterns.values():
            patterns[skill] = words
    return patterns


def jobs_for(skills, jobs, limit):
    """The open jobs that ask for most of these skills. Each gets matched_skills."""
    patterns = _skill_patterns([skill for skill in skills if skill.lower() not in SOFT_SKILLS] or skills)
    if not patterns:
        return []
    any_skill, score = Q(), Value(0)
    for words in patterns.values():
        in_text, in_title = Q(), Q()
        for word in words:
            in_text &= Q(search_text__contains=word)
            in_title &= Q(search_title__contains=word)
        any_skill |= in_text
        score = score + _points(in_text, 2) + _points(in_title, 3)
    found = list(jobs.filter(any_skill).annotate(match=score).order_by('-match', '-posteDate', '-id')[:limit])
    for job in found:
        job.matched_skills = [
            skill for skill, words in patterns.items() if all(word in job.search_text for word in words)]
    return found
