"""Reads a resume and compares its skills with a job, without any outside service."""
import re

from pypdf import PdfReader

MAX_TEXT = 60_000
MAX_PAGES = 30


class ResumeProblem(Exception):
    """The message is shown to the candidate."""


def read_resume(candidate):
    if not candidate.resume:
        raise ResumeProblem('Please upload your resume (PDF) in your profile first.')
    try:
        with candidate.resume.open('rb') as file:
            pages = PdfReader(file).pages
            if len(pages) > MAX_PAGES:
                raise ResumeProblem(f'Your resume has more than {MAX_PAGES} pages. Please upload a shorter one.')
            text = '\n'.join(page.extract_text() or '' for page in pages)
    except ResumeProblem:
        raise
    except Exception as error:  # damaged, locked or missing files fail in many ways
        raise ResumeProblem('We could not open your resume. Please upload it again as a PDF without a password.') from error
    if len(text.split()) < 20:
        raise ResumeProblem('We found almost no text in your resume. It may be a scanned picture; '
                            'please upload a PDF exported from Word or Google Docs.')
    if len(text) > MAX_TEXT:
        raise ResumeProblem('Your resume is too long to check. Please upload a shorter one.')
    return text


# Name shown -> other spellings.
SKILLS = {
    'Python': (), 'Java': (), 'JavaScript': ('es6',), 'TypeScript': (), 'C++': (), 'C#': (), 'PHP': (), 'Ruby': (),
    'Golang': (), 'Kotlin': (), 'Swift': (), 'Dart': (), 'HTML': ('html5',), 'CSS': ('css3',), 'SQL': (),
    'React': ('react.js', 'reactjs'), 'Angular': (), 'Vue': ('vue.js', 'vuejs'), 'Next.js': ('nextjs',),
    'Node.js': ('nodejs', 'node js'), 'Express.js': ('expressjs',), 'Redux': (), 'Tailwind': (), 'Bootstrap': (),
    'Django': (), 'Flask': (), 'FastAPI': (), 'Spring Boot': (), 'Laravel': (), '.NET': ('dotnet',), 'Flutter': (),
    'React Native': (), 'Android': (), 'iOS': (), 'REST API': ('rest apis', 'restful', 'rest framework'), 'GraphQL': (),
    'PostgreSQL': ('postgres',), 'MySQL': (), 'MongoDB': (), 'Redis': (), 'Oracle': (), 'Celery': (), 'Kafka': (),
    'Git': ('github', 'gitlab'), 'Docker': (), 'Kubernetes': ('k8s',), 'Jenkins': (), 'CI/CD': ('ci cd',), 'Terraform': (),
    'Ansible': (), 'Linux': (), 'AWS': ('amazon web services',), 'Azure': (), 'Google Cloud': ('gcp',), 'Networking': (),
    'Machine Learning': (), 'Deep Learning': (), 'TensorFlow': (), 'PyTorch': (), 'Pandas': (), 'NumPy': (),
    'Power BI': (), 'Tableau': (), 'Microsoft Excel': (), 'Statistics': (),
    'Data Analysis': ('data analytics',), 'Selenium': (), 'Manual Testing': (), 'Test Automation': ('automation testing',),
    'Jira': (), 'Agile': (), 'Scrum': (), 'Figma': (), 'Photoshop': (), 'Illustrator': (), 'UI/UX': ('ui ux', 'ux design', 'ui design'),
    'Wireframing': ('wireframes',), 'Prototyping': ('prototypes',), 'Project Management': (), 'Risk Management': (), 'Budgeting': (),
    'Communication': (), 'Leadership': (), 'Teamwork': (), 'Problem Solving': (), 'Time Management': (), 'Customer Service': (),
    'Sales': (), 'Marketing': (), 'Digital Marketing': (), 'SEO': (), 'Content Writing': (), 'Accounting': (), 'Tally': (), 'GST': (),
    'Payroll': (), 'Recruitment': (), 'Patient Care': (), 'First Aid': (), 'Medication Administration': (), 'Infection Control': (),
    'Vital Signs': (), 'Pharmacy': (), 'Phlebotomy': (), 'Laboratory Testing': (), 'Medical Records': (), 'Teaching': (),
    'Stripe': (), 'WebSockets': ('websocket', 'web sockets'), 'JWT': ('json web token', 'json web tokens'), 'OAuth': ('oauth2',),
    'Django Channels': (), 'Firebase': (), 'Supabase': (), 'Cloudinary': (), 'Twilio': (), 'Postman': (), 'Vite': (), 'Webpack': (),
    'jQuery': (), 'Sass': ('scss',), 'Material UI': ('mui',), 'NestJS': ('nest.js',), 'Svelte': (), 'Jest': (), 'Pytest': (),
    'Cypress': (), 'Playwright': (), 'GitHub Actions': (), 'Nginx': (), 'RabbitMQ': (), 'Elasticsearch': (), 'SQLite': (),
    'SQL Server': (), 'Microservices': (), 'Scikit-learn': (), 'LangChain': (), 'LLM': ('llms', 'large language models'),
    'Data Entry': (), 'AutoCAD': (), 'SolidWorks': (), 'Microsoft Office': ('ms office',),
}


def _pattern(words):
    options = '|'.join(re.escape(word).replace(r'\ ', r'[\s-]+') for word in words)
    return re.compile(rf'(?<![\w+#.])(?:{options})(?![\w+#])', re.IGNORECASE)


PATTERNS = {name: _pattern((name, *others)) for name, others in SKILLS.items()}
# Not the verb ("I excel at teamwork"), and not a file a program makes ("PDF and Excel reports").
PATTERNS['Microsoft Excel'] = re.compile(r'(?<!PDF and )(?<!PDF or )(?<!PDF, )(?<!PDF/)\bExcel\b(?! (?:and|or) PDF| exports?\b| downloads?\b)')
PATTERNS['Sales'] = re.compile(r'\bsales\b(?!\s+(?:reports?|data|dashboards?|charts?|pages?|tax)\b)', re.IGNORECASE)

# Where a skill stands in the resume decides how much it counts.
LISTED_WORTH = 0.5
_PROOF = (r'(?:(?:work|professional|relevant|project)\s+)?(?:experience|history)|employment(?:\s+history)?|internships?|'
          r'(?:(?:key|personal|academic|selected|major)\s+)?projects?|certificat(?:es?|ions?)|achievements?|volunteering')
_CLAIM = (r'(?:(?:key|core|technical|professional|soft|other|it)\s+)*skills?(?:\s+(?:summary|set))?|summary|(?:professional|career)\s+(?:summary|objective)|'
          r'profile|objective|about(?:\s+me)?|core\s+competenc(?:y|ies)|interests|hobbies|education|qualifications?|strengths|contact|references|declaration')
_TOOLS = r'technologies|tech\s+stack|tools|languages'  # "Tools: Python" inside a project still belongs to the project
_HEADING = re.compile(rf'\s*(?:(?P<proof>{_PROOF})\s*(?::|$)|(?:{_CLAIM})\s*(?::|$)|(?:{_TOOLS})\s*:?\s*$)', re.IGNORECASE)
_INLINE_HEADING = re.compile(rf'(?<=[.;])\s+(?=(?i:{_PROOF}|{_CLAIM}):)')
_LINKS = re.compile(r'\S+@\S+|(?:https?://|www\.)\S+|\b(?:linkedin|github|gitlab)\.com/\S*', re.IGNORECASE)
# "No experience with Java", "I want to learn AWS": up to the end of the sentence, or a "but".
_REST = r'(?:(?!\.(?:\s|$)|[;!]|\b(?:but|however|although|though)\b)(?:[^\n]|\n(?=[a-z])))*'
_NOT_YET = re.compile(
    r'\b(?:(?:no|not|never|without|lack(?:ing|s)?|little|don.?t|do not|haven.?t|have not)\b(?! only)[^.;,\n]{0,30}?'
    r'\b(?:experience|knowledge|used?|worked|know|familiar|learned)|'
    r'(?:want|wants|plan|plans|hope|hoping|eager|willing|ready|keen|like|love|excited)\s+to\s+learn|will\s+learn|'
    r'(?:currently|now|still)\s+(?:learning|studying)|interested\s+in\s+learning)\b' + _REST, re.IGNORECASE)


def own_skills(candidate):
    return [skill.strip() for skill in (candidate.skills or '').split(',') if skill.strip()][:50]


def find_skills(text, extra=()):
    found = [name for name, pattern in PATTERNS.items() if pattern.search(text)]
    known = {name.lower() for name in found}
    for skill in extra:
        if skill.lower() not in known and _pattern((skill,)).search(text):
            found.append(skill)
            known.add(skill.lower())
    return found


def _is_plain_list(line):
    parts = [part for part in re.split(r'[,|;•·/]', line) if part.strip()]
    return len(parts) >= 3 and sum(len(part.split()) for part in parts) <= 3 * len(parts)


def split_evidence(text):
    """(text about jobs, projects and certificates, text that only claims something)"""
    text = _NOT_YET.sub(' ', _LINKS.sub(' ', text))
    lines = _INLINE_HEADING.sub('\n', text).splitlines()
    headings = [_HEADING.match(line) for line in lines]
    has_sections = any(match and match['proof'] for match in headings)
    proof, claims, in_proof = [], [], False
    for line, heading in zip(lines, headings):
        if heading:
            in_proof = bool(heading['proof'])
        # A resume without clear sections: sentences count, bare lists of words do not.
        shown = in_proof if has_sections else not heading and not _is_plain_list(line)
        (proof if shown else claims).append(line)
    return '\n'.join(proof), '\n'.join(claims)


def resume_skills(text, extra=()):
    """(all skills the resume names, those of them that no job, project or certificate mentions)"""
    proof, claims = split_evidence(text)
    everything = find_skills(f'{proof}\n{claims}', extra)
    shown = {skill.lower() for skill in find_skills(proof, extra)}
    return everything, [skill for skill in everything if skill.lower() not in shown]


def job_text(job):
    return '\n'.join(filter(None, (job.title, job.about, job.responsibility)))


def layout_advice(text):
    checks = (
        (r'[\w.+-]+@[\w-]+\.\w+', 'Add your email address, so employers can reach you.'),
        (r'\+?\d[\d\s()-]{8,}\d', 'Add your phone number.'),
        (r'\b(education|academic|qualification)', 'Add an Education section.'),
        (r'\b(experience|employment|internship|projects?)\b', 'Add your work experience, internships or projects.'),
        (r'linkedin\.com|github\.com|https?://', 'Add a link to your LinkedIn, GitHub or portfolio.'),
        (r'\d+\s?%|\b(increased|reduced|improved|saved|led|built)\b', 'Describe results, with numbers where you can, not only duties.'),
    )
    advice = [tip for pattern, tip in checks if not re.search(pattern, text, re.IGNORECASE)]
    if len(text.split()) > 1200:
        advice.append('Shorten your resume; one or two pages are easier to read.')
    return advice


def keyword_check(candidate, text, job=None):
    mine = own_skills(candidate)
    in_resume, only_listed = resume_skills(text, mine)
    advice = layout_advice(text)
    resume_names = {skill.lower() for skill in in_resume}
    unlisted = [skill for skill in mine if skill.lower() not in resume_names]
    if unlisted:
        advice.insert(0, f'Your profile lists {", ".join(unlisted[:6])}, but your resume does not show them, so they are not counted.')

    if job is None:
        return {
            'score': None,
            'summary': f'We found {len(in_resume)} skills in your resume. {len(in_resume) - len(only_listed)} of them appear '
                       'in a job, project or certificate. Choose a job to see how well they match it.',
            'matched_skills': in_resume, 'weak_skills': only_listed, 'missing_skills': [], 'strengths': [],
            'suggestions': _proof_advice(only_listed) + advice,
            'questions': _questions(in_resume[:3], []),
        }

    wanted = find_skills(job_text(job), mine)
    matched = [skill for skill in wanted if skill.lower() in resume_names]
    missing = [skill for skill in wanted if skill.lower() not in resume_names]
    weak = [skill for skill in matched if skill in only_listed]
    advice = _proof_advice(weak) + advice
    if missing:
        advice.insert(0, f'If you have used {", ".join(missing[:6])}, add it with an example. Only list skills you really have.')
    if wanted:
        score = int(100 * (len(matched) - len(weak) + LISTED_WORTH * len(weak)) / len(wanted) + 0.5)
        summary = f'Your resume names {len(matched)} of the {len(wanted)} skills this job mentions.'
        if weak:
            summary += f' {len(weak)} of them {"is" if len(weak) == 1 else "are"} only listed, so {"it counts" if len(weak) == 1 else "they count"} half.'
    else:
        score = None
        summary = 'This job does not name specific skills, so we cannot give a score. Read its description before you apply.'
    return {
        'score': score, 'summary': summary, 'matched_skills': matched, 'weak_skills': weak, 'missing_skills': missing,
        'strengths': [], 'suggestions': advice, 'questions': _questions(
            weak[:2] + [skill for skill in matched if skill not in weak][:3 - len(weak[:2])] or in_resume[:2], missing[:2]),
    }


def _proof_advice(skills):
    if not skills:
        return []
    return [f'Your resume lists {", ".join(skills[:6])}, but no job or project shows it. '
            'Add where you used it, or remove it if you cannot explain it in an interview.']


def _questions(strong, weak):
    questions = [
        {'question': f'Tell me about a project where you used {skill}.',
         'tip': 'Say what the problem was, what you did yourself, and what the result was.'} for skill in strong]
    questions += [
        {'question': f'This job needs {skill}. How would you get up to speed?',
         'tip': 'Be honest, name something similar you know, and give a short learning plan.'} for skill in weak]
    questions.append({'question': 'Why do you want this job?',
                      'tip': 'Connect one thing about the company with one thing you do well.'})
    return questions
