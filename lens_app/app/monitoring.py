"""Shared helpers for the admin site and the monitoring dashboard."""
import math
import os
from collections import Counter
from datetime import timedelta
from decimal import Decimal

from django.conf import settings
from django.contrib.auth import get_user_model
from django.utils import timezone

# US dollars per 1 million tokens (input, output), from developers.openai.com/api/docs/models,
# checked December 2026. Update these when prices change; estimates are only as good as this table.
PRICES_PER_MILLION = {
    "gpt-6.2-astra": (Decimal("8"), Decimal("40")),
    "gpt-6.2-sol": (Decimal("2"), Decimal("10")),
    "gpt-6.1-terra": (Decimal("1"), Decimal("5")),
    "gpt-6-luna": (Decimal("0.1"), Decimal("0.5")),
}


def price_for(model_name):
    """Match dated model names such as 'gpt-6.2-sol-2026-11-01' to their base model."""
    for base in sorted(PRICES_PER_MILLION, key=len, reverse=True):
        if model_name == base or model_name.startswith(base + "-"):
            return PRICES_PER_MILLION[base]
    return None


def estimated_cost(model_name, input_tokens, output_tokens):
    """Estimated cost in dollars, or None when the model or token counts are unknown."""
    price = price_for(model_name or "")
    if price is None or input_tokens is None or output_tokens is None:
        return None
    return (input_tokens * price[0] + output_tokens * price[1]) / Decimal(1_000_000)


# --- Monitoring dashboard ---------------------------------------------------------------------------

PERIODS = {  # key: (label, length, chart bucket)
    "24h": ("Last 24 hours", timedelta(hours=24), "hour"),
    "7d": ("Last 7 days", timedelta(days=7), "day"),
    "30d": ("Last 30 days", timedelta(days=30), "day"),
    "90d": ("Last 90 days", timedelta(days=90), "day"),
}
DEFAULT_PERIOD = "7d"

FAILURE_NAMES = {
    "timeout": "Timed out",
    "connection": "Could not connect",
    "rate_limited": "Rate limited by OpenAI",
    "api_error": "OpenAI server error",
    "bad_request": "Request rejected",
    "auth": "Key or permission problem",
    "refused": "Model refused",
    "incomplete": "Incomplete answer",
    "interrupted": "Interrupted (server restart)",
    "image_unreadable": "Photo could not be read",
}


def failure_name(code):
    return FAILURE_NAMES.get(code.split(":")[0], code or "Unknown")


def percentile(values, share):
    """Nearest-rank percentile: the smallest value with at least `share` of the values at or below it."""
    if not values:
        return None
    ordered = sorted(values)
    return ordered[max(0, math.ceil(share * len(ordered)) - 1)]


def _buckets(start, now, unit):
    """Bucket start times covering the period, oldest first, so empty days still appear on the chart."""
    if unit == "hour":
        first = (start + timedelta(hours=1)).replace(minute=0, second=0, microsecond=0)
        return [first + timedelta(hours=i) for i in range(24)], timedelta(hours=1)
    days = (now - start).days
    today = timezone.localtime(now).replace(hour=0, minute=0, second=0, microsecond=0)
    return [today - timedelta(days=days - 1 - i) for i in range(days)], timedelta(days=1)


def _bucket_label(moment, unit):
    return moment.strftime("%H:00") if unit == "hour" else f"{moment.day} {moment:%b}"


def storage_bytes():
    total = 0
    for folder, _, files in os.walk(settings.MEDIA_ROOT):
        for name in files:
            try:
                total += os.path.getsize(os.path.join(folder, name))
            except OSError:
                pass
    return total


def dashboard(period_key, now=None):
    """Every number on the monitoring page, for one period. All figures come from the same slice."""
    # Imported here: models.py imports this module for cost estimates.
    from .models import Critique, FeedbackRating, Photo, QualityReview, UsabilitySurvey, sus_grade, sus_score

    period_key = period_key if period_key in PERIODS else DEFAULT_PERIOD
    label, length, unit = PERIODS[period_key]
    now = now or timezone.now()
    start = now - length

    critiques = list(Critique.objects.filter(created_at__gte=start).values(
        "status", "error_code", "latency_ms", "input_tokens", "output_tokens", "model_name", "created_at", "photo__owner_id"))
    done = [c for c in critiques if c["status"] == Critique.Status.DONE]
    failed = [c for c in critiques if c["status"] == Critique.Status.FAILED]
    finished = len(done) + len(failed)
    latencies = [c["latency_ms"] for c in done if c["latency_ms"] is not None]
    costs = [estimated_cost(c["model_name"], c["input_tokens"], c["output_tokens"]) for c in done]
    known_costs = [cost for cost in costs if cost is not None]

    uploads = list(Photo.objects.filter(uploaded_at__gte=start).values("owner_id", "processing_ms"))
    processing = [u["processing_ms"] for u in uploads if u["processing_ms"] is not None]
    active = {u["owner_id"] for u in uploads} | {c["photo__owner_id"] for c in critiques}

    # Chart series: one bucket per hour (24 h) or per day, including empty ones.
    starts, step = _buckets(start, now, unit)
    per_bucket = [[] for _ in starts]
    for c in critiques:
        moment = timezone.localtime(c["created_at"])
        for index, bucket in enumerate(starts):
            if bucket <= moment < bucket + step:
                per_bucket[index].append(c)
                break
    timeline = []
    for bucket, items in zip(starts, per_bucket):
        bucket_latencies = [c["latency_ms"] for c in items if c["status"] == "done" and c["latency_ms"] is not None]
        median = percentile(bucket_latencies, 0.5)
        timeline.append({
            "label": _bucket_label(bucket, unit),
            "critiques": len(items),
            "failed": sum(1 for c in items if c["status"] == "failed"),
            "median_s": round(median / 1000, 1) if median is not None else None,
        })

    reasons = Counter(failure_name(c["error_code"]) for c in failed)
    models = {}
    for c, cost in zip(done, costs):
        row = models.setdefault(c["model_name"] or "Unknown", {"name": c["model_name"] or "Unknown", "count": 0,
                                                               "input": 0, "output": 0, "cost": Decimal(0)})
        row["count"] += 1
        row["input"] += c["input_tokens"] or 0
        row["output"] += c["output_tokens"] or 0
        row["cost"] += cost or 0
    for row in models.values():
        row["avg_input"], row["avg_output"] = round(row["input"] / row["count"]), round(row["output"] / row["count"])

    # Photographers' ratings (Milestone 4) of the critiques written in this period, the same slice as above.
    ratings = list(FeedbackRating.objects.filter(critique__created_at__gte=start).values("helpful", "most_useful"))
    stars = Counter(r["helpful"] for r in ratings)
    parts = Counter(r["most_useful"] for r in ratings if r["most_useful"])
    top_stars = max(stars.values(), default=0)
    top_part = max(parts.values(), default=0)

    # Expert quality reviews (Milestone 4) of the critiques written in this period.
    criteria = QualityReview.CRITERIA
    review_set = QualityReview.objects.filter(critique__created_at__gte=start)
    reviews = list(review_set.values("critique_id", *criteria))
    expert = QualityReview.average_per_critique(review_set)  # a critique reviewed by several experts counts once
    criteria_rows = []
    for name, (criterion, *_question_and_ends) in criteria.items():
        values = [review[name] for review in reviews if review[name] is not None]
        criteria_rows.append({"name": criterion, "count": len(values),
                              "avg": round(sum(values) / len(values), 1) if values else None})
    # The same critiques judged by both an expert and the photographer: do they agree?
    photographer = dict(FeedbackRating.objects.filter(critique_id__in=expert).values_list("critique_id", "helpful"))
    both = [critique_id for critique_id in expert if critique_id in photographer]

    # Usability survey (Milestone 4): responses sent in this period.
    questions = UsabilitySurvey.QUESTIONS
    surveys = list(UsabilitySurvey.objects.filter(created_at__gte=start).values(*questions, "satisfaction"))
    sus_scores = [sus_score([s[name] for name in questions]) for s in surveys]
    sus_avg = round(sum(sus_scores) / len(sus_scores), 1) if surveys else None

    accounts = get_user_model().objects
    return {
        "period": period_key,
        "period_label": label,
        "periods": [(key, value[0]) for key, value in PERIODS.items()],
        "unit": unit,
        "critiques": len(critiques),
        "done": len(done),
        "failed": len(failed),
        "running": len(critiques) - finished,
        "success_rate": round(100 * len(done) / finished) if finished else None,
        "median_s": round(percentile(latencies, 0.5) / 1000, 1) if latencies else None,
        "p95_s": round(percentile(latencies, 0.95) / 1000, 1) if latencies else None,
        "cost": sum(known_costs, Decimal(0)),
        "cost_per_critique": (sum(known_costs, Decimal(0)) / len(known_costs)) if known_costs else None,
        "uncosted": len(costs) - len(known_costs),
        "uploads": len(uploads),
        "processing_median_s": round(percentile(processing, 0.5) / 1000, 1) if processing else None,
        "active_photographers": len(active),
        "accounts": accounts.count(),
        "active_accounts": accounts.filter(is_active=True).count(),
        "photos_total": Photo.objects.count(),
        "storage_bytes": storage_bytes(),
        "timeline": timeline,
        "failure_reasons": [{"name": name, "count": count} for name, count in reasons.most_common()],
        "models": sorted(models.values(), key=lambda row: -row["count"]),
        "recent_failures": Critique.objects.filter(status="failed", created_at__gte=start)
                                           .select_related("photo", "photo__owner")[:8],
        "ratings": len(ratings),
        "helpful_avg": round(sum(r["helpful"] for r in ratings) / len(ratings), 1) if ratings else None,
        # How many finished critiques the photographers rated: a low share makes the average less reliable.
        "rated_share": round(100 * len(ratings) / len(done)) if done else None,
        "helpful_counts": [{"value": value, "name": label, "count": stars[value], "top": top_stars}
                           for value, label in reversed(FeedbackRating.Helpful.choices)],
        "useful_parts": [{"name": label, "count": parts[value], "top": top_part}
                         for value, label in FeedbackRating.Part.choices],
        "reviews": len(reviews),
        "reviewed_critiques": len(expert),
        "reviewed_share": round(100 * len(expert) / len(done)) if done else None,
        "review_avg": round(sum(expert.values()) / len(expert), 1) if expert else None,
        "review_criteria": criteria_rows,
        "both_count": len(both),
        "both_expert": round(sum(expert[c] for c in both) / len(both), 1) if both else None,
        "both_photographer": round(sum(photographer[c] for c in both) / len(both), 1) if both else None,
        "surveys": len(surveys),
        "sus_avg": sus_avg,
        "sus_grade": sus_grade(sus_avg) if surveys else None,
        "satisfaction_avg": round(sum(s["satisfaction"] for s in surveys) / len(surveys), 1) if surveys else None,
        # Mean answer (1-5) per statement. Odd statements are positive, so higher is better;
        # even statements are negative ("complex", "cumbersome"), so lower is better.
        "statement_means": [{"number": number, "text": text, "positive": number % 2 == 1,
                             "mean": round(sum(s[f"q{number}"] for s in surveys) / len(surveys), 1) if surveys else None}
                            for number, text in enumerate(UsabilitySurvey.STATEMENTS, start=1)],
        "recent_comments": FeedbackRating.objects.filter(critique__created_at__gte=start).exclude(comment="")
                                                 .select_related("critique__photo__owner")[:6],
    }
