"""Milestone 4: the evaluation report. Answers four questions from the project plan, each with targets.

    Feedback quality   expert rubric scores (QualityReview) and photographer ratings (FeedbackRating)
    Response time      how fast and how reliably critiques finish (Critique.latency_ms, status)
    Ease of use        the System Usability Scale (UsabilitySurvey, questions 1-10)
    Satisfaction       the survey's overall satisfaction question

Every metric shows its value, its target, how many data points it is based on (n), and a verdict.
A verdict needs at least MIN_SAMPLE data points; with fewer, one person's answer decides the result.
"""
from datetime import timedelta

from django.utils import timezone

from .monitoring import percentile

PERIODS = {
    "all": ("All time", None),
    "90d": ("Last 90 days", timedelta(days=90)),
    "30d": ("Last 30 days", timedelta(days=30)),
}
DEFAULT_PERIOD = "all"
MIN_SAMPLE = 5

# The targets. They are the project's own success criteria, chosen before looking at the results:
# 4 of 5 means "good" on every 5-point scale used here; 68 is the published SUS average (Sauro, 2011);
# the time targets match what the photo page promises ("usually 10 to 30 seconds").
TARGET_SCORE = 4.0            # expert rubric, photographer helpfulness, satisfaction (out of 5)
TARGET_SHARE = 80             # % of photographers answering 4 or 5
TARGET_SUCCESS = 95           # % of finished critiques that succeed
TARGET_MEDIAN_S = 15
TARGET_P95_S = 30
TARGET_SUS = 68


def metric(name, value, shown, target, met, n, detail=""):
    """One row of the report. `met` is a function deciding whether `value` reaches the target."""
    if value is None:
        status = "none"
    elif n < MIN_SAMPLE:
        status = "few"
    else:
        status = "met" if met(value) else "missed"
    return {"name": name, "shown": shown if value is not None else "–", "target": target, "n": n,
            "status": status, "detail": detail}


def mean(values):
    return sum(values) / len(values) if values else None


def share(part, whole):
    return round(100 * part / whole) if whole else None


def summary(period_key=None, now=None):
    from .models import Critique, FeedbackRating, QualityReview, UsabilitySurvey, sus_grade, sus_score

    period_key = period_key if period_key in PERIODS else DEFAULT_PERIOD
    label, length = PERIODS[period_key]
    now = now or timezone.now()
    since = now - length if length else None

    def in_period(queryset, field):
        return queryset.filter(**{f"{field}__gte": since}) if since else queryset

    critiques = list(in_period(Critique.objects, "created_at").values("status", "latency_ms", "photo__owner_id"))
    done = [c for c in critiques if c["status"] == Critique.Status.DONE]
    failed = [c for c in critiques if c["status"] == Critique.Status.FAILED]
    latencies = [c["latency_ms"] / 1000 for c in done if c["latency_ms"] is not None]
    median_s, p95_s = percentile(latencies, 0.5), percentile(latencies, 0.95)
    success = share(len(done), len(done) + len(failed))

    reviews = in_period(QualityReview.objects, "critique__created_at")
    expert = QualityReview.average_per_critique(reviews)
    expert_avg = mean(list(expert.values()))
    criteria = []
    for name, (criterion, question, _low, _high) in QualityReview.CRITERIA.items():
        values = [score for score in reviews.values_list(name, flat=True) if score is not None]
        criteria.append({"name": criterion, "question": question, "n": len(values),
                         "avg": round(mean(values), 1) if values else None})

    helpful = list(in_period(FeedbackRating.objects, "critique__created_at").values_list("helpful", flat=True))
    helpful_avg = mean(helpful)
    helpful_share = share(sum(1 for value in helpful if value >= 4), len(helpful))

    surveys = list(in_period(UsabilitySurvey.objects, "created_at").values(*UsabilitySurvey.QUESTIONS, "satisfaction"))
    scores = [sus_score([s[name] for name in UsabilitySurvey.QUESTIONS]) for s in surveys]
    sus_avg = mean(scores)
    satisfaction = [s["satisfaction"] for s in surveys]
    satisfaction_avg = mean(satisfaction)
    satisfied_share = share(sum(1 for value in satisfaction if value >= 4), len(satisfaction))

    sections = [
        {
            "title": "Feedback quality",
            "question": "Is the AI feedback accurate, specific to the photo, and useful?",
            "metrics": [
                metric("Expert rubric score", expert_avg, f"{expert_avg:.1f} / 5" if expert_avg else "",
                       f"≥ {TARGET_SCORE:g} / 5", lambda v: v >= TARGET_SCORE, len(expert), "critiques reviewed by staff"),
                metric("Photographer helpfulness", helpful_avg, f"{helpful_avg:.1f} / 5" if helpful_avg else "",
                       f"≥ {TARGET_SCORE:g} / 5", lambda v: v >= TARGET_SCORE, len(helpful), "ratings"),
                metric("Rated helpful or very helpful", helpful_share, f"{helpful_share}%",
                       f"≥ {TARGET_SHARE}%", lambda v: v >= TARGET_SHARE, len(helpful), "ratings of 4 or 5 stars"),
            ],
            "method": "Staff score each critique blind (without the photographer’s rating) on five 1–5 criteria; "
                      "photographers rate each critique from 1 to 5 stars.",
        },
        {
            "title": "Response time",
            "question": "Does feedback arrive quickly and reliably?",
            "metrics": [
                metric("Critiques that succeed", success, f"{success}%", f"≥ {TARGET_SUCCESS}%",
                       lambda v: v >= TARGET_SUCCESS, len(done) + len(failed), "finished critiques"),
                metric("Median response time", median_s, f"{median_s:.1f} s" if median_s is not None else "",
                       f"≤ {TARGET_MEDIAN_S} s", lambda v: v <= TARGET_MEDIAN_S, len(latencies), "successful critiques"),
                metric("95th percentile response time", p95_s, f"{p95_s:.1f} s" if p95_s is not None else "",
                       f"≤ {TARGET_P95_S} s", lambda v: v <= TARGET_P95_S, len(latencies), "successful critiques"),
            ],
            "method": "Measured by the server for every critique, from sending the photo to OpenAI until the feedback is saved. "
                      "The 95th percentile means 95 of every 100 critiques are at least this fast, so it shows the slow cases a median hides.",
        },
        {
            "title": "Ease of use",
            "question": "Can beginner photographers use Lens Mentor without difficulty?",
            "metrics": [
                metric("System Usability Scale", sus_avg, f"{sus_avg:.1f} / 100 · {sus_grade(sus_avg)}" if sus_avg is not None else "",
                       f"≥ {TARGET_SUS}", lambda v: v >= TARGET_SUS, len(scores), "survey responses"),
            ],
            "method": "The standard ten-statement System Usability Scale (Brooke, 1996), scored 0–100. "
                      "68 is the average across published studies; grades follow Bangor, Kortum and Miller (2009).",
        },
        {
            "title": "Satisfaction",
            "question": "Are photographers satisfied with Lens Mentor?",
            "metrics": [
                metric("Satisfaction", satisfaction_avg, f"{satisfaction_avg:.1f} / 5" if satisfaction_avg else "",
                       f"≥ {TARGET_SCORE:g} / 5", lambda v: v >= TARGET_SCORE, len(satisfaction), "survey responses"),
                metric("Satisfied or very satisfied", satisfied_share, f"{satisfied_share}%",
                       f"≥ {TARGET_SHARE}%", lambda v: v >= TARGET_SHARE, len(satisfaction), "answers of 4 or 5"),
            ],
            "method": "The survey’s closing question, “Overall, how satisfied are you with Lens Mentor?”, answered from 1 to 5.",
        },
    ]
    every_metric = [m for section in sections for m in section["metrics"]]
    return {
        "period": period_key,
        "period_label": label,
        "periods": [(key, value[0]) for key, value in PERIODS.items()],
        "sections": sections,
        "criteria": criteria,
        "met": sum(1 for m in every_metric if m["status"] == "met"),
        "judged": sum(1 for m in every_metric if m["status"] in ("met", "missed")),
        "not_judged": sum(1 for m in every_metric if m["status"] not in ("met", "missed")),
        "min_sample": MIN_SAMPLE,
        "collected": {
            "photographers": len({c["photo__owner_id"] for c in critiques}),
            "critiques": len(critiques),
            "ratings": len(helpful),
            "reviews": reviews.count(),
            "surveys": len(surveys),
        },
    }


# --- CSV exports -------------------------------------------------------------------------------------
# Raw data for analysis in a spreadsheet or statistics program. People appear as codes (P12 for a
# photographer, R3 for a reviewer), never by username or email, so the files can go into the report.

def participant(user_id):
    return f"P{user_id}"


def safe_text(value):
    """Spreadsheet programs run cells that start with = + - @ as formulas ("CSV injection").
    A leading apostrophe makes them plain text. Applied to everything people typed."""
    value = value or ""
    return f"'{value}" if value[:1] in ("=", "+", "-", "@") else value


def export(dataset, period_key=None, now=None):
    """(file name stem, header row, data rows) for one dataset; None if the dataset is unknown."""
    from .models import Critique, FeedbackRating, QualityReview, UsabilitySurvey
    from .monitoring import estimated_cost

    period_key = period_key if period_key in PERIODS else DEFAULT_PERIOD
    length = PERIODS[period_key][1]
    since = (now or timezone.now()) - length if length else None

    def in_period(queryset, field):
        return queryset.filter(**{f"{field}__gte": since}) if since else queryset

    if dataset == "critiques":
        critiques = in_period(Critique.objects, "created_at").select_related("photo").order_by("created_at", "pk")
        expert = QualityReview.average_per_critique(QualityReview.objects.filter(critique__in=critiques))
        ratings = dict(FeedbackRating.objects.filter(critique__in=critiques).values_list("critique_id", "helpful"))
        header = ["critique_id", "created_at", "photographer", "photo_id", "status", "error_code", "model",
                  "latency_s", "input_tokens", "output_tokens", "estimated_cost_usd", "had_intention",
                  "photographer_rating", "expert_score"]
        rows = [[c.pk, c.created_at.isoformat(), participant(c.photo.owner_id), c.photo_id, c.status, c.error_code,
                 c.model_name, c.latency_ms / 1000 if c.latency_ms is not None else "", c.input_tokens or "",
                 c.output_tokens or "", estimated_cost(c.model_name, c.input_tokens, c.output_tokens) or "",
                 int(bool(c.intention_used)), ratings.get(c.pk, ""),
                 round(expert[c.pk], 2) if c.pk in expert else ""] for c in critiques]
    elif dataset == "ratings":
        ratings = in_period(FeedbackRating.objects, "critique__created_at").select_related("critique__photo").order_by("created_at")
        header = ["critique_id", "photographer", "rated_at", "helpful", "most_useful", "comment"]
        rows = [[r.critique_id, participant(r.critique.photo.owner_id), r.updated_at.isoformat(), r.helpful,
                 r.most_useful, safe_text(r.comment)] for r in ratings]
    elif dataset == "surveys":
        surveys = in_period(UsabilitySurvey.objects, "created_at").order_by("created_at")
        header = ["photographer", "answered_at", *UsabilitySurvey.QUESTIONS, "sus_score", "grade", "satisfaction", "comment"]
        rows = [[participant(s.user_id), s.created_at.isoformat(), *s.answers, s.sus_score, s.grade, s.satisfaction,
                 safe_text(s.comment)] for s in surveys]
    elif dataset == "reviews":
        reviews = in_period(QualityReview.objects, "critique__created_at").order_by("created_at")
        header = ["critique_id", "reviewer", "reviewed_at", *QualityReview.CRITERIA, "average", "notes"]
        rows = [[r.critique_id, f"R{r.reviewer_id}", r.updated_at.isoformat(),
                 *[getattr(r, name) if getattr(r, name) is not None else "" for name in QualityReview.CRITERIA],
                 r.average, safe_text(r.notes)] for r in reviews]
    else:
        return None
    return f"lens-mentor-{dataset}-{period_key}", header, rows


EXPORTS = [
    ("critiques", "Critiques", "One row per AI critique: status, response time, tokens, cost, and its photographer and expert scores."),
    ("ratings", "Photographer ratings", "Stars, most useful part and comment for each rated critique."),
    ("surveys", "Survey responses", "All ten SUS answers, the score and grade, satisfaction and comment."),
    ("reviews", "Expert reviews", "The five rubric scores, average and notes for each review."),
]
