import time

from django import forms
from django.contrib.auth.forms import AuthenticationForm, UserCreationForm

from .imaging import ACCEPTED_EXTENSIONS, MAX_UPLOAD_BYTES, MAX_UPLOAD_MIB, ImageRejected, process
from .models import FeedbackRating, Photo, QualityReview, UsabilitySurvey


class NoColonLabelsMixin:
    """Django adds a colon after every label ("Username:"). The design uses plain labels."""

    def __init__(self, *args, **kwargs):
        kwargs.setdefault("label_suffix", "")
        super().__init__(*args, **kwargs)


class LoginForm(NoColonLabelsMixin, AuthenticationForm):
    pass


class RegisterForm(NoColonLabelsMixin, UserCreationForm):
    """Django's sign-up form with shorter help text. The password rules themselves are unchanged:
    AUTH_PASSWORD_VALIDATORS in settings.py still enforces them and explains any failure."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["username"].help_text = "Letters, numbers, and @ . + - _ only."
        self.fields["password1"].help_text = (
            "At least 8 characters. Avoid common passwords, numbers only, and anything close to your username."
        )
        self.fields["password2"].label = "Confirm password"
        self.fields["password2"].help_text = ""


INTENTION_LABEL = "What were you trying to capture?"
INTENTION_HELP = "Optional · Up to 500 characters"


class IntentionForm(NoColonLabelsMixin, forms.ModelForm):
    """Edit only the intention of an existing photo."""

    class Meta:
        model = Photo
        fields = ["intention"]
        labels = {"intention": INTENTION_LABEL}
        widgets = {"intention": forms.Textarea(attrs={"rows": 4})}
        help_texts = {"intention": INTENTION_HELP}


class PhotoUploadForm(NoColonLabelsMixin, forms.ModelForm):
    image = forms.FileField(
        label="Photograph",
        help_text=f"JPEG, PNG, HEIC, WebP, or camera RAW (ARW, CR3, NEF, RAF, DNG and more) · Up to {MAX_UPLOAD_MIB} MiB",
        widget=forms.FileInput(attrs={
            # Image MIME types let phones offer the photo library; extensions cover RAW files,
            # which browsers do not recognise as images.
            "accept": ",".join(["image/jpeg", "image/png", "image/heic", "image/heif", "image/webp", *ACCEPTED_EXTENSIONS]),
            "data-max-bytes": MAX_UPLOAD_BYTES,
            "data-extensions": " ".join(ACCEPTED_EXTENSIONS),
        }),
    )

    class Meta:
        model = Photo
        fields = ["image", "intention"]
        labels = {"intention": INTENTION_LABEL}
        widgets = {"intention": forms.Textarea(attrs={"rows": 3})}
        help_texts = {"intention": INTENTION_HELP}

    def clean_image(self):
        upload = self.cleaned_data["image"]
        if upload.size > MAX_UPLOAD_BYTES:
            raise forms.ValidationError(f"Choose a photograph of {MAX_UPLOAD_MIB} MiB or less.")
        try:
            # Checking and processing are one step: a file that passes is already fully decoded,
            # and the display copy, thumbnail, and camera details are ready to save.
            started = time.monotonic()
            self.processed = process(upload, upload.name)
            self.processing_ms = round((time.monotonic() - started) * 1000)
        except ImageRejected as error:
            raise forms.ValidationError(str(error)) from error
        finally:
            upload.seek(0)
        return upload


class RatingForm(forms.ModelForm):
    """The photographer's rating of one critique. Only the stars are required; the rest is optional."""

    class Meta:
        model = FeedbackRating
        fields = ["helpful", "most_useful", "comment"]


class UsabilitySurveyForm(forms.ModelForm):
    """The usability (SUS) and satisfaction survey. Every statement and the satisfaction question are required."""

    class Meta:
        model = UsabilitySurvey
        fields = [*UsabilitySurvey.QUESTIONS, "satisfaction", "comment"]
        widgets = {"comment": forms.Textarea(attrs={"rows": 3, "maxlength": 1000})}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for name in [*UsabilitySurvey.QUESTIONS, "satisfaction"]:
            field = self.fields[name]
            # Radio buttons, without Django's empty "---------" choice (an answer is required).
            field.widget = forms.RadioSelect()
            field.choices = [choice for choice in field.choices if choice[0] != ""]
            field.error_messages["required"] = "Please choose an answer."

    def statement_fields(self):
        return [self[name] for name in UsabilitySurvey.QUESTIONS]


class QualityReviewForm(forms.ModelForm):
    """A reviewer's rubric scores for one critique. Each criterion is a 1-5 scale with its question as help text.
    The intention criterion is removed when the photographer gave no intention, so it is saved empty."""

    class Meta:
        model = QualityReview
        fields = [*QualityReview.CRITERIA, "notes"]
        widgets = {"notes": forms.Textarea(attrs={"rows": 3, "maxlength": 1000})}
        labels = {"notes": "Notes"}

    def __init__(self, *args, has_intention=True, **kwargs):
        super().__init__(*args, **kwargs)
        if not has_intention:
            del self.fields["intention"]
        for name, (label, question, low, high) in QualityReview.CRITERIA.items():
            if name not in self.fields:
                continue
            field = self.fields[name]
            field.required = True
            field.widget = forms.RadioSelect()
            field.choices = [choice for choice in field.choices if choice[0] != ""]
            field.help_text = question
            field.error_messages["required"] = "Please choose a score."
            field.low, field.high = f"1 · {low}", f"5 · {high}"  # words at the ends of the scale

    def criteria_fields(self):
        return [self[name] for name in QualityReview.CRITERIA if name in self.fields]
