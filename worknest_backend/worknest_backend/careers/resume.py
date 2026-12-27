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
    'Data Entry': (), 'AutoCAD': (), 'SolidWorks': (), 'Microsoft Office': ('ms office',),
}


def _pattern(words):
    options = '|'.join(re.escape(word).replace(r'\ ', r'[\s-]+') for word in words)
    return re.compile(rf'(?<![\w+#.])(?:{options})(?![\w+#])', re.IGNORECASE)


PATTERNS = {name: _pattern((name, *others)) for name, others in SKILLS.items()}
PATTERNS['Microsoft Excel'] = re.compile(r'\bExcel\b')  # not the verb: "I excel at teamwork"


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
    in_resume = find_skills(text, mine)
    advice = layout_advice(text)
    resume_names = {skill.lower() for skill in in_resume}
    unlisted = [skill for skill in mine if skill.lower() not in resume_names]
    if unlisted:
        advice.insert(0, f'Your profile lists {", ".join(unlisted[:6])}, but your resume does not mention them.')

    if job is None:
        return {
            'score': None,
            'summary': f'We found {len(in_resume)} skills in your resume. Choose a job to see how well they match it.',
            'matched_skills': in_resume, 'missing_skills': [], 'strengths': [],
            'suggestions': advice,
            'questions': _questions(in_resume[:3], []),
        }

    wanted = find_skills(job_text(job), mine)
    have = resume_names | {skill.lower() for skill in mine}
    matched = [skill for skill in wanted if skill.lower() in have]
    missing = [skill for skill in wanted if skill.lower() not in have]
    if missing:
        advice.insert(0, f'If you have used {", ".join(missing[:6])}, add it with an example. Only list skills you really have.')
    if wanted:
        score = round(100 * len(matched) / len(wanted))
        summary = f'You have {len(matched)} of the {len(wanted)} skills this job mentions.'
    else:
        score = None
        summary = 'This job does not name specific skills, so we cannot give a score. Read its description before you apply.'
    return {
        'score': score, 'summary': summary, 'matched_skills': matched, 'missing_skills': missing,
        'strengths': [], 'suggestions': advice, 'questions': _questions(matched[:3] or in_resume[:2], missing[:2]),
    }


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
