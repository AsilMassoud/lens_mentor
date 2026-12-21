# Lens Mentor

**AI feedback for photographers, judged against what they were trying to capture.**

Graduation project for the BSc in IT & Computing at the Arab Open University – Kuwait.

A photographer uploads a photo and writes the intention behind it, for example "I wanted the subject to read as a silhouette." Lens Mentor sends the photo to a vision model and returns structured feedback on lighting, composition and the overall result, plus one concrete tip for the next shot. Because the model judges the photo against the intention first, a deliberate silhouette is not called "underexposed."

## Features

- **Structured AI critique** through the OpenAI Responses API with structured output, and protection against prompt injection in the intention text.
- **Real camera files:** JPEG, PNG, WebP, HEIC/HEIF (iPhone) and RAW (Sony ARW, Canon CR2/CR3, Nikon NEF, Fujifilm RAF, DNG, Olympus ORF, Panasonic RW2), up to 200 MiB and 120 megapixels.
- **Privacy by design:** every photo is private to its owner. Display copies and thumbnails carry no metadata, so GPS locations are never copied. Other users get a 404.
- **Camera settings** (camera, lens, focal length, aperture, shutter speed, ISO) are read once at upload.
- **History:** a gallery of past uploads with feedback status and the "try next" tip.
- **Administration and monitoring** for staff: accounts, photos, site notices, and a dashboard with success rate, response times, estimated cost and failure reasons.
- **Evaluation tools:** star ratings, a System Usability Scale survey, blind expert reviews, and a report that compares every measure against its target, with anonymous CSV exports.
- **Cost control:** each critique is saved and never paid for twice, one analysis per photo at a time, and a per-account hourly limit.
- **85 automated tests** covering accounts, uploads, privacy, the AI service (with mocked API errors), monitoring and evaluation.

## Tech stack

Python · Django · SQLite · OpenAI API · Pillow · pillow-heif · rawpy (LibRaw) · HTML/CSS/JavaScript

## Run locally

Requires Python 3.14 and Git.

```sh
git clone https://github.com/AsilMassoud/lens_mentor.git
cd lens_mentor
python -m venv venv
source venv/bin/activate          # Windows: venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
cd lens_app
python manage.py migrate
python manage.py test app
python manage.py runserver
```

Then open http://127.0.0.1:8000/. Create an administrator with `python manage.py createsuperuser`.

The site works without an API key; the photo page then says feedback is not configured. To turn on AI feedback, set `OPENAI_API_KEY` in your environment (never in the code).

## Configuration

All settings come from environment variables:

| Variable | Purpose | Default |
|---|---|---|
| `OPENAI_API_KEY` | Enables AI feedback | not set |
| `OPENAI_MODEL` | Vision model used for critiques | `gpt-6.2-sol` |
| `OPENAI_IMAGE_DETAIL` | Image detail sent to the model | `high` |
| `OPENAI_TIMEOUT_SECONDS` | Request timeout | `60` |
| `CRITIQUES_PER_HOUR` | Analyses allowed per account per hour | `30` |
| `DJANGO_DEBUG` | Set to `0` for any deployed copy | on |
| `DJANGO_SECRET_KEY` | Required when debug is off | development key |
| `DJANGO_ALLOWED_HOSTS` | Space-separated host names | `localhost 127.0.0.1` |

## Project structure

```
lens_app/
├── manage.py
├── lens_app/        settings and URL routing
├── templates/admin/ admin branding
└── app/
    ├── critique_service.py   the only module that talks to OpenAI
    ├── imaging.py            checks, decodes and resizes uploads (Pillow, LibRaw)
    ├── monitoring.py         dashboard calculations
    ├── evaluation.py         evaluation report and CSV exports
    ├── models.py, views.py, forms.py, admin.py
    ├── templates/, static/
    └── tests.py              85 automated tests
```

## How a critique works

1. The owner opens a photo that has no feedback yet; the page asks the server for a critique.
2. `critique_service.py` sends a resized JPEG copy, the intention and the camera settings to the model and asks for structured output.
3. The result is saved with the model name, response time and token usage, so reopening the page never pays again.
4. Timeouts, rate limits and other errors are saved as failed critiques with a clear message and a retry button.

Measured on a real 24 MP Sony ARW file: about 10.5 seconds and roughly $0.009 per critique.
