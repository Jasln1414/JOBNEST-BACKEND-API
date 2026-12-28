# WorkNest backend

![Python 3.11](https://img.shields.io/badge/Python-3.11-3776AB?logo=python&logoColor=white) ![Django 5.2](https://img.shields.io/badge/Django-5.2-092E20?logo=django&logoColor=white) ![PostgreSQL database](https://img.shields.io/badge/PostgreSQL-database-4169E1?logo=postgresql&logoColor=white) ![Stripe payments](https://img.shields.io/badge/Stripe-payments-635BFF?logo=stripe&logoColor=white)

The API of WorkNest, a job portal for candidates, employers and admins, built with Django and Django REST Framework.
The website is in [JOBNEST-FRONTEND](https://github.com/Jasln1414/JOBNEST-FRONTEND), with a
[demo video](https://cdn.jsdelivr.net/gh/Jasln1414/JOBNEST-FRONTEND@main/docs/worknest-demo.mp4).

## Features

- Sign-up with email codes or Google; JWT login for candidates, employers and admins
- Jobs with screening questions (written, one choice, several choices, yes/no, number); search by text, location, distance and filters
- Applications with a full status history, saved jobs, private resumes and notifications
- Live chat (Django Channels) and video interviews (ZEGOCLOUD)
- Resume check: compares a resume with a job, by keywords or with Claude
- Employer plans and a candidate Pro plan, paid with Stripe

## Run it on your computer

You need Python 3.11 and PostgreSQL.

```bash
git clone https://github.com/Jasln1414/JOBNEST-BACKEND-API.git
cd JOBNEST-BACKEND-API/worknest_backend/worknest_backend
python -m venv .venv
.venv\Scripts\activate          # Linux and macOS: source .venv/bin/activate
pip install -r requirements.txt
copy .env.example .env          # Linux and macOS: cp .env.example .env
```

Fill in `.env`, create the database, then:

```bash
python manage.py migrate --settings=backend.local_settings
python manage.py createsuperuser --settings=backend.local_settings
python manage.py runserver --settings=backend.local_settings
```

`backend.local_settings` is only for your own computer: it needs no Redis, and while there is no email account it shows
the email codes on the page. Never use it on a real server.

With Docker: `docker compose up --build`

## Settings in `.env`

| Names | For |
| --- | --- |
| `SECRET_KEY`, `DB_*` | Required |
| `EMAIL_HOST_USER`, `EMAIL_HOST_PASSWORD` | Sending codes. For Gmail, use an app password |
| `CLOUDINARY_*` | Pictures |
| `STRIPE_SECRET_KEY`, `STRIPE_WEBHOOK_SECRET` | All payments |
| `STRIPE_PUBLISHABLE_KEY` | Paying in a box on the site. Without it, Stripe's own page opens |
| `STRIPE_PRO_PRICE_ID` | Candidate Pro plan, in rupees |
| `PRO_PRICE_USD` | The same plan in dollars. 4.99 if not set |
| `ANTHROPIC_API_KEY` | Resume advice by Claude. Without it, keywords are compared |
| `ZEGO_*` | Video interviews |

### Stripe

1. Employer plans need nothing in Stripe: the admin sets their prices on the site. For the candidate Pro plan, create a
   product with a price in rupees, and put the price ID (`price_...`) in `STRIPE_PRO_PRICE_ID`.
2. Use a test key on your computer. On a real server, use a restricted key (`rk_...`).
3. On a real server a webhook is required: without it, renewals, failed payments, refunds and disputes are missed.
   Its address is `/api/careers/stripe/webhook/`. Choose the events `checkout.session.completed`,
   `checkout.session.async_payment_succeeded`, `checkout.session.async_payment_failed`, `customer.subscription.created`,
   `customer.subscription.updated`, `customer.subscription.deleted`, `invoice.paid`, `invoice.payment_failed`,
   `charge.refunded`, `charge.dispute.created`, `charge.dispute.closed` and `radar.early_fraud_warning.created`.

### Resume check and privacy

AI is used only when the candidate ticks the box. The name, email, phone number and links are removed first. The result
is shown only to the candidate, never to employers.

## Tests

```bash
python manage.py test tests --settings=backend.test_settings
```

The tests use their own temporary database and never contact Stripe, Google or Claude.
