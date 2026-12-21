from pathlib import Path
from uuid import uuid4

from django.conf import settings
from django.core.files.base import ContentFile
from django.db import models, transaction
from django.db.models.signals import post_delete
from django.dispatch import receiver
from django.utils import timezone

from . import imaging


def photo_path(instance, filename):
    suffix = Path(filename).suffix.lower()
    return f"photos/{instance.owner_id}/{uuid4().hex}{suffix}"


def display_path(instance, filename):
    return f"display/{instance.owner_id}/{uuid4().hex}.jpg"


def thumbnail_path(instance, filename):
    return f"thumbnails/{instance.owner_id}/{uuid4().hex}.jpg"


class Photo(models.Model):
    owner = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="photos"
    )
    # The original upload, kept exactly as received (JPEG, PNG, HEIC, WebP, or camera RAW).
    image = models.FileField(upload_to=photo_path)
    # JPEG copies made from the original (see imaging.py). Blank for photos uploaded before they
    # existed; `python manage.py make_renditions` fills those in.
    display = models.ImageField(upload_to=display_path, blank=True)
    thumbnail = models.ImageField(upload_to=thumbnail_path, blank=True)
    original_name = models.CharField(max_length=255)
    intention = models.CharField(max_length=500, blank=True)
    uploaded_at = models.DateTimeField(auto_now_add=True)
    # Read once from the original at upload time.
    file_format = models.CharField(max_length=40, blank=True)
    width = models.PositiveIntegerField(null=True, blank=True)
    height = models.PositiveIntegerField(null=True, blank=True)
    camera = models.JSONField(default=dict, blank=True)
    # How long checking and processing the upload took on the server, for monitoring.
    processing_ms = models.PositiveIntegerField(null=True, blank=True)

    class Meta:
        ordering = ["-uploaded_at", "-pk"]

    def __str__(self):
        return self.original_name

    @property
    def is_web_viewable(self):
        """Whether browsers can show the original file itself (not true for RAW or most HEIC files)."""
        return Path(self.image.name).suffix.lower() in imaging.WEB_VIEWABLE_EXTENSIONS

    @property
    def megapixels(self):
        if self.width and self.height:
            return round(self.width * self.height / 1_000_000, 1)
        return None

    def apply_processed(self, processed):
        """Store the results of imaging.process(). Saves the files but not the database row."""
        self.file_format = processed.format_label
        self.width, self.height = processed.width, processed.height
        self.camera = processed.camera
        self.display.save("display.jpg", ContentFile(processed.display), save=False)
        self.thumbnail.save("thumbnail.jpg", ContentFile(processed.thumbnail), save=False)

    def make_renditions(self):
        """Rebuild the display copy, thumbnail, and details from the stored original."""
        old = [field.name for field in (self.display, self.thumbnail) if field.name]
        with self.image.open("rb") as original:
            processed = imaging.process(original, self.image.name)
        self.apply_processed(processed)
        self.save()
        for name in old:
            self.image.storage.delete(name)

    def stored_files(self):
        return [field for field in (self.image, self.display, self.thumbnail) if field.name]


class Critique(models.Model):
    """One AI analysis of a photo. Kept after it finishes, so reopening the page never pays for a new one,
    and so earlier critiques remain available for evaluation (Milestone 4)."""

    class Status(models.TextChoices):
        RUNNING = "running", "Analysing"
        DONE = "done", "Done"
        FAILED = "failed", "Failed"

    photo = models.ForeignKey(Photo, on_delete=models.CASCADE, related_name="critiques")
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.RUNNING)
    # The four parts of the feedback.
    lighting = models.TextField(blank=True)
    composition = models.TextField(blank=True)
    overall = models.TextField(blank=True)
    next_shot = models.TextField(blank=True)
    next_shot_reason = models.TextField(blank=True)
    # What the model was given, so a critique can be explained and compared later.
    intention_used = models.CharField(max_length=500, blank=True)
    model_name = models.CharField(max_length=80, blank=True)
    # Failure details: a short code for monitoring and a message written for the photographer.
    error_code = models.CharField(max_length=40, blank=True)
    error_message = models.CharField(max_length=300, blank=True)
    # Performance and cost data for monitoring (Milestone 3).
    request_id = models.CharField(max_length=120, blank=True)
    latency_ms = models.PositiveIntegerField(null=True, blank=True)
    input_tokens = models.PositiveIntegerField(null=True, blank=True)
    output_tokens = models.PositiveIntegerField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    finished_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-created_at", "-pk"]
        constraints = [
            # The database itself refuses a second analysis of the same photo while one is running,
            # so a double click or two open tabs can never cause two paid requests.
            models.UniqueConstraint(
                fields=["photo"], condition=models.Q(status="running"), name="one_running_critique_per_photo"
            ),
        ]

    def __str__(self):
        return f"Critique of {self.photo} ({self.status})"

    @property
    def estimated_cost(self):
        from .monitoring import estimated_cost
        return estimated_cost(self.model_name, self.input_tokens, self.output_tokens)

    @property
    def is_outdated(self):
        """The photographer edited their intention after this feedback was written."""
        return self.status == self.Status.DONE and self.intention_used != self.photo.intention


class FeedbackRating(models.Model):
    """The photographer's own verdict on one critique (Milestone 4: feedback quality and satisfaction).

    One rating per critique, given by the photo's owner and changeable later. A fresh critique of the
    same photo gets its own rating, so each AI answer is judged on its own."""

    class Helpful(models.IntegerChoices):
        # A 5-point scale (Likert), the usual choice in user studies: easy to answer and to average.
        NOT = 1, "Not helpful"
        SLIGHTLY = 2, "Slightly helpful"
        SOMEWHAT = 3, "Somewhat helpful"
        HELPFUL = 4, "Helpful"
        VERY = 5, "Very helpful"

    class Part(models.TextChoices):
        LIGHTING = "lighting", "Lighting"
        COMPOSITION = "composition", "Composition"
        OVERALL = "overall", "Overall"
        NEXT_SHOT = "next_shot", "Try this next"

    critique = models.OneToOneField(Critique, on_delete=models.CASCADE, related_name="rating")
    helpful = models.PositiveSmallIntegerField(choices=Helpful.choices)
    most_useful = models.CharField("Most useful part", max_length=20, choices=Part.choices, blank=True)
    comment = models.CharField(max_length=500, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-created_at"]
        constraints = [
            # The database itself refuses anything outside 1 to 5.
            models.CheckConstraint(condition=models.Q(helpful__gte=1, helpful__lte=5), name="helpful_between_1_and_5"),
        ]

    def __str__(self):
        return f"{self.helpful}/5 for {self.critique.photo}"


class QualityReview(models.Model):
    """An expert's rubric scores for one critique (Milestone 4: feedback quality).

    Photographer ratings say whether feedback felt helpful; a beginner cannot always tell whether it
    is right. Staff reviewers score each critique on fixed criteria, so quality is measured the same
    way every time. Each reviewer reviews a critique once (and can revise it)."""

    # name: (short label, the question the reviewer answers, meaning of 1, meaning of 5)
    CRITERIA = {
        "specific": ("Specific to this photo", "Does the feedback describe this photograph, rather than give advice that fits any photo?",
                     "Generic", "Clearly about this photo"),
        "accurate": ("Accurate", "Are the observations about light, composition and quality correct?",
                     "Mostly wrong", "All correct"),
        "intention": ("Respects the intention", "Does it judge the photo against what the photographer wanted to capture?",
                      "Ignores it", "Built around it"),
        "actionable": ("Actionable next shot", "Could a beginner do the suggested next shot, and would it improve the photo?",
                       "Vague or unhelpful", "Concrete and useful"),
        "clear": ("Clear for a beginner", "Is it easy to understand and encouraging, without unexplained jargon?",
                  "Confusing or harsh", "Clear and encouraging"),
    }

    class Score(models.IntegerChoices):
        VERY_POOR = 1, "Very poor"
        POOR = 2, "Poor"
        ADEQUATE = 3, "Adequate"
        GOOD = 4, "Good"
        EXCELLENT = 5, "Excellent"

    critique = models.ForeignKey(Critique, on_delete=models.CASCADE, related_name="reviews")
    reviewer = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="quality_reviews")
    specific = models.PositiveSmallIntegerField(CRITERIA["specific"][0], choices=Score.choices)
    accurate = models.PositiveSmallIntegerField(CRITERIA["accurate"][0], choices=Score.choices)
    # Empty when the photographer gave no intention: there was nothing to respect.
    intention = models.PositiveSmallIntegerField(CRITERIA["intention"][0], choices=Score.choices, null=True, blank=True)
    actionable = models.PositiveSmallIntegerField(CRITERIA["actionable"][0], choices=Score.choices)
    clear = models.PositiveSmallIntegerField(CRITERIA["clear"][0], choices=Score.choices)
    notes = models.TextField(max_length=1000, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-updated_at"]
        constraints = [
            models.UniqueConstraint(fields=["critique", "reviewer"], name="one_review_per_reviewer"),
            *[models.CheckConstraint(condition=models.Q(**{f"{name}__gte": 1, f"{name}__lte": 5}), name=f"review_{name}_1_to_5")
              for name in ["specific", "accurate", "actionable", "clear"]],
            models.CheckConstraint(condition=models.Q(intention__isnull=True) | models.Q(intention__gte=1, intention__lte=5),
                                   name="review_intention_1_to_5_or_empty"),
        ]

    def __str__(self):
        return f"Review of {self.critique.photo} by {self.reviewer}"

    @property
    def scores(self):
        """The criteria that were scored (intention is left out when it did not apply)."""
        return [getattr(self, name) for name in self.CRITERIA if getattr(self, name) is not None]

    @property
    def average(self):
        return round(sum(self.scores) / len(self.scores), 1)

    @classmethod
    def average_per_critique(cls, reviews):
        """{critique id: expert score} for a queryset of reviews. Each review's score is the mean of the
        criteria it scored; a critique reviewed by several experts gets the mean of their scores,
        so every critique counts once in the results."""
        per_critique = {}
        for row in reviews.values("critique_id", *cls.CRITERIA):
            scored = [row[name] for name in cls.CRITERIA if row[name] is not None]
            per_critique.setdefault(row["critique_id"], []).append(sum(scored) / len(scored))
        return {critique_id: sum(scores) / len(scores) for critique_id, scores in per_critique.items()}


def sus_score(answers):
    """The System Usability Scale score (0-100) from the ten answers, each 1 to 5 (Brooke, 1996).

    Odd statements are positive ("easy to use"): each contributes answer - 1.
    Even statements are negative ("unnecessarily complex"): each contributes 5 - answer.
    The sum (0-40) is multiplied by 2.5. 68 is the average across published studies."""
    total = sum(answer - 1 if number % 2 else 5 - answer for number, answer in enumerate(answers, start=1))
    return total * 2.5


def sus_grade(score):
    """A plain-words grade for a SUS score, after Bangor, Kortum and Miller (2009)."""
    for minimum, grade in [(85, "Excellent"), (71, "Good"), (51, "OK"), (36, "Poor")]:
        if score >= minimum:
            return grade
    return "Awful"


# Field names of the ten statements. Module level, because the Meta class below cannot see
# names defined in the body of the class around it.
SURVEY_QUESTIONS = [f"q{number}" for number in range(1, 11)]


class UsabilitySurvey(models.Model):
    """One photographer's answers to the usability and satisfaction survey (Milestone 4).

    The ten statements are the standard System Usability Scale, with "the system" replaced by
    "Lens Mentor". They must stay in this order: the score treats odd and even statements differently."""

    STATEMENTS = [
        "I think that I would like to use Lens Mentor frequently.",
        "I found Lens Mentor unnecessarily complex.",
        "I thought Lens Mentor was easy to use.",
        "I think that I would need the support of a technical person to be able to use Lens Mentor.",
        "I found the various functions in Lens Mentor were well integrated.",
        "I thought there was too much inconsistency in Lens Mentor.",
        "I would imagine that most people would learn to use Lens Mentor very quickly.",
        "I found Lens Mentor very cumbersome to use.",
        "I felt very confident using Lens Mentor.",
        "I needed to learn a lot of things before I could get going with Lens Mentor.",
    ]
    QUESTIONS = SURVEY_QUESTIONS

    class Agreement(models.IntegerChoices):
        STRONGLY_DISAGREE = 1, "Strongly disagree"
        DISAGREE = 2, "Disagree"
        NEUTRAL = 3, "Neither agree nor disagree"
        AGREE = 4, "Agree"
        STRONGLY_AGREE = 5, "Strongly agree"

    class Satisfaction(models.IntegerChoices):
        VERY_DISSATISFIED = 1, "Very dissatisfied"
        DISSATISFIED = 2, "Dissatisfied"
        NEUTRAL = 3, "Neither satisfied nor dissatisfied"
        SATISFIED = 4, "Satisfied"
        VERY_SATISFIED = 5, "Very satisfied"

    user = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="usability_survey")
    q1 = models.PositiveSmallIntegerField(STATEMENTS[0], choices=Agreement.choices)
    q2 = models.PositiveSmallIntegerField(STATEMENTS[1], choices=Agreement.choices)
    q3 = models.PositiveSmallIntegerField(STATEMENTS[2], choices=Agreement.choices)
    q4 = models.PositiveSmallIntegerField(STATEMENTS[3], choices=Agreement.choices)
    q5 = models.PositiveSmallIntegerField(STATEMENTS[4], choices=Agreement.choices)
    q6 = models.PositiveSmallIntegerField(STATEMENTS[5], choices=Agreement.choices)
    q7 = models.PositiveSmallIntegerField(STATEMENTS[6], choices=Agreement.choices)
    q8 = models.PositiveSmallIntegerField(STATEMENTS[7], choices=Agreement.choices)
    q9 = models.PositiveSmallIntegerField(STATEMENTS[8], choices=Agreement.choices)
    q10 = models.PositiveSmallIntegerField(STATEMENTS[9], choices=Agreement.choices)
    satisfaction = models.PositiveSmallIntegerField("Overall, how satisfied are you with Lens Mentor?",
                                                    choices=Satisfaction.choices)
    comment = models.TextField("Anything you would change or add?", max_length=1000, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]
        # The database refuses any answer outside 1 to 5.
        constraints = [
            models.CheckConstraint(condition=models.Q(**{f"{name}__gte": 1, f"{name}__lte": 5}), name=f"survey_{name}_1_to_5")
            for name in [*SURVEY_QUESTIONS, "satisfaction"]
        ]

    def __str__(self):
        return f"Survey by {self.user} ({self.sus_score:g})"

    @property
    def answers(self):
        return [getattr(self, name) for name in self.QUESTIONS]

    @property
    def sus_score(self):
        return sus_score(self.answers)

    @property
    def grade(self):
        return sus_grade(self.sus_score)


class SiteNoticeQuerySet(models.QuerySet):
    def current(self):
        now = timezone.now()
        return self.filter(
            models.Q(starts_at__isnull=True) | models.Q(starts_at__lte=now),
            models.Q(ends_at__isnull=True) | models.Q(ends_at__gt=now),
            is_active=True,
        )


class SiteNotice(models.Model):
    """An announcement shown at the top of every page, managed by staff in the admin site."""

    class Level(models.TextChoices):
        INFO = "info", "Information"
        WARNING = "warning", "Warning"

    message = models.CharField(max_length=300)
    level = models.CharField(max_length=10, choices=Level.choices, default=Level.INFO)
    is_active = models.BooleanField(default=True, help_text="Untick to hide the notice without deleting it.")
    starts_at = models.DateTimeField(null=True, blank=True, help_text="Optional. Leave empty to show it straight away.")
    ends_at = models.DateTimeField(null=True, blank=True, help_text="Optional. Leave empty to show it until you hide it.")
    created_at = models.DateTimeField(auto_now_add=True)

    objects = SiteNoticeQuerySet.as_manager()

    class Meta:
        ordering = ["-created_at"]

    def __str__(self):
        return self.message


@receiver(post_delete, sender=Photo)
def remove_deleted_photo_file(sender, instance, using, **kwargs):
    # Account deletion cascades to Photo. Wait until that deletion commits.
    files = [(field.storage, field.name) for field in instance.stored_files()]

    def delete_files():
        for storage, name in files:
            storage.delete(name)

    transaction.on_commit(delete_files, using=using)
