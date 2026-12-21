import csv
from pathlib import Path

from django.conf import settings
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.core.paginator import Paginator
from django.db import IntegrityError
from django.db.models import Exists, OuterRef, Q, Subquery
from django.http import FileResponse, Http404, HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.template.loader import render_to_string
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods, require_POST, require_safe

from . import critique_service, evaluation, monitoring
from .forms import IntentionForm, PhotoUploadForm, QualityReviewForm, RatingForm, RegisterForm, UsabilitySurveyForm
from .models import Critique, FeedbackRating, Photo, QualityReview, UsabilitySurvey
from .photo_info import camera_rows


@require_http_methods(["GET", "POST"])
def register(request):
    if request.user.is_authenticated:
        return redirect("uploads")
    form = RegisterForm(request.POST if request.method == "POST" else None)
    if request.method == "POST" and form.is_valid():
        form.save()
        messages.success(request, "Your account is ready. Log in to upload your first photograph.")
        return redirect("login")
    return render(request, "app/register.html", {"form": form})


@login_required
@never_cache
@require_safe
def uploads(request):
    """The photographer's history: every photo with the status of its latest feedback."""
    latest = Critique.objects.filter(photo=OuterRef("pk")).order_by("-created_at", "-pk")
    done = Critique.objects.filter(photo=OuterRef("pk"), status=Critique.Status.DONE).order_by("-created_at", "-pk")
    # Subqueries let the database add each photo's latest status in the same query as the photos,
    # instead of one extra query per card.
    photos = request.user.photos.annotate(
        feedback_status=Subquery(latest.values("status")[:1]),
        next_tip=Subquery(done.values("next_shot")[:1]),
        has_feedback=Exists(done),
    )
    counts = {"all": photos.count(), "feedback": photos.filter(has_feedback=True).count()}
    counts["waiting"] = counts["all"] - counts["feedback"]
    show = request.GET.get("show") if request.GET.get("show") in GALLERY_FILTERS else "all"
    if show == "feedback":
        photos = photos.filter(has_feedback=True)
    elif show == "waiting":
        photos = photos.filter(has_feedback=False)
    page = Paginator(photos, PHOTOS_PER_PAGE).get_page(request.GET.get("page"))
    filters = [(key, label, counts[key]) for key, label in GALLERY_FILTERS.items()]
    return render(request, "app/uploads.html", {"page": page, "photos": page.object_list, "show": show,
                                                "filters": filters, "counts": counts,
                                                "survey_invite": should_invite_to_survey(request, counts["feedback"])})


def should_invite_to_survey(request, photos_with_feedback):
    """Milestone 4: invite a photographer to the usability survey once they have used the app enough
    to judge it, unless they already answered or chose "Not now" earlier in this session."""
    return (photos_with_feedback >= settings.SURVEY_AFTER_FEEDBACK
            and not request.session.get("survey_later")
            and not UsabilitySurvey.objects.filter(user=request.user).exists())


GALLERY_FILTERS = {"all": "All", "feedback": "Has feedback", "waiting": "No feedback yet"}
PHOTOS_PER_PAGE = 24


@login_required
@never_cache
@require_http_methods(["GET", "POST"])
def upload_photo(request):
    if request.method == "POST":
        form = PhotoUploadForm(request.POST, request.FILES)
        if form.is_valid():
            photo = form.save(commit=False)
            photo.owner = request.user
            photo.original_name = form.cleaned_data["image"].name
            try:
                photo.image.save(photo.original_name, form.cleaned_data["image"], save=False)
                photo.apply_processed(form.processed)
                photo.processing_ms = form.processing_ms
                photo.save()
            except Exception:
                # Leave no orphaned files behind if storage or the database row fails.
                for stored in photo.stored_files():
                    stored.delete(save=False)
                raise
            messages.success(request, "Photograph saved.")
            if wants_json(request):
                return JsonResponse({"redirect": reverse("photo_detail", args=[photo.pk])})
            return redirect("photo_detail", pk=photo.pk)
        if wants_json(request):
            # The upload page's script shows these errors without reloading, keeping the chosen file.
            return JsonResponse({"errors": {name: list(errors) for name, errors in form.errors.items()}}, status=400)
    else:
        form = PhotoUploadForm()
    return render(request, "app/upload.html", {"form": form})


def wants_json(request):
    return request.headers.get("Accept") == "application/json"


def accessible_photo(user, pk):
    photos = Photo.objects.all()
    if not (user.is_staff and user.has_perm("app.view_photo")):
        photos = photos.filter(owner=user)
    return get_object_or_404(photos, pk=pk)


def owned_photo(user, pk):
    """Changes are owner-only. Staff can view photos for support but cannot edit or delete them here;
    that belongs in the admin site."""
    return get_object_or_404(Photo, pk=pk, owner=user)


@login_required
@never_cache
@require_http_methods(["GET", "POST"])
def edit_intention(request, pk):
    photo = owned_photo(request.user, pk)
    form = IntentionForm(request.POST if request.method == "POST" else None, instance=photo)
    if request.method == "POST" and form.is_valid():
        form.save()
        messages.success(request, "Intention updated.")
        return redirect("photo_detail", pk=photo.pk)
    return render(request, "app/photo_edit.html", {"photo": photo, "form": form})


@login_required
@never_cache
@require_http_methods(["GET", "POST"])
def delete_photo(request, pk):
    photo = owned_photo(request.user, pk)
    if request.method == "POST":
        name = photo.original_name
        # Deleting the row also removes the image and thumbnail files once the transaction commits
        # (see remove_deleted_photo_file in models.py).
        photo.delete()
        messages.success(request, f"Deleted {name}.")
        return redirect("uploads")
    return render(request, "app/photo_delete.html", {"photo": photo})


@login_required
@never_cache
@require_safe
def photo_detail(request, pk):
    photo = accessible_photo(request.user, pk)
    return render(request, "app/photo.html", {
        **feedback_context(request, photo),
        "photo": photo,
        "camera_rows": camera_rows(photo.camera),
        "file_size": file_size(photo.image),
        **neighbours(photo),
    })


def feedback_context(request, photo, reason=None):
    critique = critique_service.latest_critique(photo)
    rating = None
    if critique and critique.status == Critique.Status.DONE:
        rating = FeedbackRating.objects.filter(critique=critique).first()
    return {
        "photo": photo,
        "critique": critique,
        "rating": rating,
        "helpful_choices": FeedbackRating.Helpful.choices,
        "part_choices": FeedbackRating.Part.choices,
        "reason": reason or ("" if critique_service.is_configured() else "not_configured"),
        "is_owner": photo.owner_id == request.user.pk,
        "can_retry": critique is not None and critique.error_code not in critique_service.RETRYABLE_HIDDEN,
        "hourly_limit": settings.CRITIQUES_PER_HOUR,
    }


def feedback_reply(request, photo, reason=None):
    """The feedback panel as HTML (for the page's script) or a redirect (without JavaScript)."""
    context = feedback_context(request, photo, reason)
    if wants_json(request):
        critique = context["critique"]
        return JsonResponse({
            "status": critique.status if critique else "none",
            "html": render_to_string("app/_feedback.html", context, request=request),
        })
    return redirect("photo_detail", pk=photo.pk)


@login_required
@never_cache
@require_POST
def critique_photo(request, pk):
    """Start (or return) the AI critique. Owner-only, POST-only, so a link or a staff visit never pays."""
    photo = owned_photo(request.user, pk)
    _, reason = critique_service.request_critique(photo, force="again" in request.POST)
    return feedback_reply(request, photo, reason)


@login_required
@never_cache
@require_safe
def critique_status(request, pk):
    """Polled by the page while another request is still analysing the photo. Never starts a request."""
    return feedback_reply(request, accessible_photo(request.user, pk))


@login_required
@never_cache
@require_http_methods(["GET", "POST"])
def usability_survey(request):
    """The usability (SUS) and satisfaction survey (Milestone 4). One response per photographer, final once sent,
    so every person counts once in the results."""
    existing = UsabilitySurvey.objects.filter(user=request.user).first()
    if existing:
        return render(request, "app/survey_done.html", {"survey": existing})
    form = UsabilitySurveyForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        survey = form.save(commit=False)
        survey.user = request.user
        try:
            survey.save()
        except IntegrityError:  # sent twice at the same moment (two tabs): the first answer stands
            return redirect("survey")
        messages.success(request, "Thank you! Your answers help evaluate Lens Mentor.")
        return redirect("uploads")
    return render(request, "app/survey.html", {
        "form": form,
        "agreement": UsabilitySurvey.Agreement.choices,
    })


@login_required
@require_POST
def survey_later(request):
    """"Not now": hide the survey invitation until the photographer next logs in."""
    request.session["survey_later"] = True
    return redirect("uploads")


@login_required
@never_cache
@require_POST
def rate_feedback(request, pk):
    """Save the photographer's rating of a critique (Milestone 4). Owner-only; rating again updates it.

    The page's script sends the stars as soon as one is clicked, then the optional details separately.
    It gets JSON back; without JavaScript the form posts normally and the page reloads."""
    photo = owned_photo(request.user, pk)
    critique_id = request.POST.get("critique", "")
    critique = get_object_or_404(Critique, pk=int(critique_id) if critique_id.isdigit() else 0,
                                 photo=photo, status=Critique.Status.DONE)
    rating = FeedbackRating.objects.filter(critique=critique).first()
    form = RatingForm(request.POST, instance=rating or FeedbackRating(critique=critique))
    if form.is_valid():
        rating = form.save()
        if wants_json(request):
            return JsonResponse({"helpful": rating.helpful, "label": rating.get_helpful_display()})
        messages.success(request, "Thank you for rating this feedback.")
    elif wants_json(request):
        return JsonResponse({"errors": form.errors}, status=400)
    else:
        messages.error(request, "Choose from 1 to 5 stars to rate the feedback.")
    return redirect("photo_detail", pk=photo.pk)


def neighbours(photo):
    """Newer and older photos in the gallery's order (newest first), within the same owner's collection.
    Ties on upload time are broken by id, matching Photo.Meta.ordering."""
    collection = Photo.objects.filter(owner_id=photo.owner_id)
    is_newer = Q(uploaded_at__gt=photo.uploaded_at) | Q(uploaded_at=photo.uploaded_at, pk__gt=photo.pk)
    is_older = Q(uploaded_at__lt=photo.uploaded_at) | Q(uploaded_at=photo.uploaded_at, pk__lt=photo.pk)
    newer = collection.filter(is_newer)
    return {
        "newer": newer.order_by("uploaded_at", "pk").first(),
        "older": collection.filter(is_older).order_by("-uploaded_at", "-pk").first(),
        "position": newer.count() + 1,
        "total": collection.count(),
    }


def file_size(field):
    try:
        return field.size
    except OSError:
        return None


def serve_file(field, filename, as_attachment=False):
    try:
        handle = field.open("rb")
    except (FileNotFoundError, ValueError):
        raise Http404("Photograph file unavailable.") from None
    return FileResponse(handle, filename=filename, as_attachment=as_attachment)


@login_required
@never_cache
@require_safe
def photo_image(request, pk):
    """The original upload. RAW and HEIC originals always download, because browsers cannot show them."""
    photo = accessible_photo(request.user, pk)
    download = "download" in request.GET or not photo.is_web_viewable
    return serve_file(photo.image, photo.original_name, as_attachment=download)


@login_required
@never_cache
@require_safe
def photo_display(request, pk):
    """The browser-friendly JPEG copy shown on the photo page. Falls back to the original for old photos."""
    photo = accessible_photo(request.user, pk)
    if photo.display:
        return serve_file(photo.display, f"{Path(photo.original_name).stem}.jpg")
    return serve_file(photo.image, photo.original_name)


@login_required
@never_cache
@require_safe
def photo_thumbnail(request, pk):
    """Small gallery copy, protected exactly like the full image.
    Photos uploaded before thumbnails existed fall back to the full image."""
    photo = accessible_photo(request.user, pk)
    if photo.thumbnail:
        return serve_file(photo.thumbnail, f"{Path(photo.original_name).stem}-thumbnail.jpg")
    return serve_file(photo.image, photo.original_name)


@login_required
@never_cache
@require_safe
def monitoring_dashboard(request):
    """Requirement 5: system performance for staff. Superusers have the permission automatically."""
    if not (request.user.is_staff and request.user.has_perm("app.view_critique")):
        raise PermissionDenied
    data = monitoring.dashboard(request.GET.get("period"))
    return render(request, "app/monitoring.html", {
        "m": data,
        "survey_after": settings.SURVEY_AFTER_FEEDBACK,
        "chart_data": {"unit": data["unit"], "timeline": data["timeline"]},
    })


# --- Expert quality review (Milestone 4) -------------------------------------------------------------

def check_reviewer(user):
    """Reviewers are staff who may add reviews and view photos. Superusers have both permissions."""
    if not (user.is_staff and user.has_perm("app.add_qualityreview") and user.has_perm("app.view_photo")):
        raise PermissionDenied


@login_required
@never_cache
@require_safe
def review_queue(request):
    """Open the next finished critique this reviewer has not reviewed or skipped, oldest first."""
    check_reviewer(request.user)
    skipped = request.session.get("review_skipped", [])
    next_critique = (Critique.objects.filter(status=Critique.Status.DONE)
                     .exclude(reviews__reviewer=request.user).exclude(pk__in=skipped)
                     .order_by("created_at", "pk").first())
    if next_critique:
        return redirect("review_critique", pk=next_critique.pk)
    return render(request, "app/review_done.html", {
        "reviews": QualityReview.objects.filter(reviewer=request.user).select_related("critique__photo")[:50],
        "skipped": len(skipped),
    })


@login_required
@never_cache
@require_http_methods(["GET", "POST"])
def review_critique(request, pk):
    """Score one critique against the rubric. Saving again updates this reviewer's earlier review.

    The review is blind: the page leaves out the photographer's own rating and name, so they cannot
    sway the expert's judgement."""
    check_reviewer(request.user)
    critique = get_object_or_404(Critique.objects.select_related("photo"), pk=pk, status=Critique.Status.DONE)
    existing = QualityReview.objects.filter(critique=critique, reviewer=request.user).first()
    form = QualityReviewForm(request.POST or None,
                             instance=existing or QualityReview(critique=critique, reviewer=request.user),
                             has_intention=bool(critique.intention_used))
    if request.method == "POST" and form.is_valid():
        try:
            form.save()
        except IntegrityError:  # the same reviewer saved from two tabs at once: the first one stands
            pass
        messages.success(request, f"Review of {critique.photo.original_name} saved.")
        return redirect("review_queue")
    done = Critique.objects.filter(status=Critique.Status.DONE)
    return render(request, "app/review.html", {
        "critique": critique,
        "photo": critique.photo,
        "form": form,
        "existing": existing,
        "reviewed": done.filter(reviews__reviewer=request.user).count(),
        "total": done.count(),
    })


@login_required
@require_POST
def skip_review(request, pk):
    """Leave this critique for later (for example, if the photo is outside the reviewer's expertise)."""
    check_reviewer(request.user)
    skipped = request.session.get("review_skipped", [])
    if pk not in skipped:
        request.session["review_skipped"] = [*skipped, pk]
    return redirect("review_queue")


@login_required
@require_POST
def reset_skipped_reviews(request):
    check_reviewer(request.user)
    request.session.pop("review_skipped", None)
    return redirect("review_queue")


# --- Evaluation report (Milestone 4) -----------------------------------------------------------------

def check_evaluator(user):
    """The same staff who can open the monitoring page."""
    if not (user.is_staff and user.has_perm("app.view_critique")):
        raise PermissionDenied


@login_required
@never_cache
@require_safe
def evaluation_report(request):
    check_evaluator(request.user)
    return render(request, "app/evaluation.html", {
        "e": evaluation.summary(request.GET.get("period")),
        "exports": evaluation.EXPORTS,
    })


@login_required
@never_cache
@require_safe
def evaluation_export(request, dataset):
    """One dataset as a CSV file download, for the same period as the report."""
    check_evaluator(request.user)
    result = evaluation.export(dataset, request.GET.get("period"))
    if result is None:
        raise Http404("Unknown dataset.")
    name, header, rows = result
    response = HttpResponse(content_type="text/csv; charset=utf-8")
    response["Content-Disposition"] = f'attachment; filename="{name}-{timezone.localdate():%Y-%m-%d}.csv"'
    response.write("\ufeff")  # byte order mark: tells Excel the file is UTF-8, so “quotes” and accents survive
    writer = csv.writer(response)
    writer.writerow(header)
    writer.writerows(rows)
    return response
