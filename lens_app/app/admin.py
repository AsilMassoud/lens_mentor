"""Administration (requirement 5): manage accounts, photos, critiques, and site notices.

Open it at /admin/ with a staff account. Superusers can do everything; other staff need the
matching Django permissions (for example "Can view photo") given to them under Users or Groups.
"""
from django.contrib import admin, messages
from django.contrib.auth import get_user_model
from django.contrib.auth.admin import UserAdmin
from django.db import models
from django.db.models import Count, OuterRef, Subquery
from django.forms import Textarea
from django.urls import reverse
from django.utils.html import format_html, format_html_join
from django.utils.safestring import mark_safe

from .models import Critique, FeedbackRating, Photo, QualityReview, SiteNotice, UsabilitySurvey
from .photo_info import camera_rows

admin.site.site_header = "Lens Mentor administration"
admin.site.site_title = "Lens Mentor admin"
admin.site.index_title = "Manage Lens Mentor"


def thumbnail_tag(photo, size=64):
    # Served by the same protected view as the site, so the staff permission check still applies.
    return format_html('<img src="{}" alt="" style="width:{}px;height:{}px;object-fit:cover;border-radius:6px">',
                       reverse("photo_thumbnail", args=[photo.pk]), size, size)


def money(value):
    return f"${value:.4f}" if value is not None else "–"


# --- Accounts ---------------------------------------------------------------------------------------

User = get_user_model()
admin.site.unregister(User)


@admin.register(User)
class AccountAdmin(UserAdmin):
    list_display = ["username", "email", "is_active", "is_staff", "photo_count", "date_joined", "last_login"]
    list_filter = ["is_active", "is_staff", "is_superuser", "date_joined"]
    actions = ["deactivate_accounts", "reactivate_accounts"]

    def get_queryset(self, request):
        return super().get_queryset(request).annotate(photo_total=Count("photos"))

    @admin.display(description="Photos", ordering="photo_total")
    def photo_count(self, user):
        return user.photo_total

    @admin.action(description="Deactivate selected accounts (they can no longer log in; nothing is deleted)")
    def deactivate_accounts(self, request, queryset):
        if queryset.filter(pk=request.user.pk).exists():
            self.message_user(request, "You can’t deactivate your own account.", messages.ERROR)
            return
        changed = queryset.update(is_active=False)
        self.message_user(request, f"Deactivated {changed} account(s).", messages.SUCCESS)

    @admin.action(description="Reactivate selected accounts")
    def reactivate_accounts(self, request, queryset):
        changed = queryset.update(is_active=True)
        self.message_user(request, f"Reactivated {changed} account(s).", messages.SUCCESS)


# --- Photos and critiques ---------------------------------------------------------------------------

class CritiqueInline(admin.TabularInline):
    model = Critique
    extra = 0
    can_delete = False
    show_change_link = True
    fields = ["created_at", "status", "overall", "error_message", "latency_ms", "model_name"]
    readonly_fields = fields

    def has_add_permission(self, request, obj=None):
        return False


@admin.register(Photo)
class PhotoAdmin(admin.ModelAdmin):
    list_display = ["preview_small", "original_name", "owner", "file_format", "megapixels", "uploaded_at", "feedback"]
    list_display_links = ["preview_small", "original_name"]
    list_filter = ["file_format", "uploaded_at"]
    search_fields = ["original_name", "intention", "owner__username", "owner__email"]
    date_hierarchy = "uploaded_at"
    list_per_page = 50
    inlines = [CritiqueInline]
    formfield_overrides = {models.CharField: {"widget": Textarea(attrs={"rows": 3, "cols": 60})}}  # intention
    fields = ["preview", "owner", "original_name", "intention", "file_format", "dimensions", "camera_details",
              "uploaded_at", "files"]
    readonly_fields = ["preview", "owner", "original_name", "file_format", "dimensions", "camera_details",
                       "uploaded_at", "files"]

    def has_add_permission(self, request):
        return False  # photos are uploaded through the site, where they are checked and processed

    def get_queryset(self, request):
        latest = Critique.objects.filter(photo=OuterRef("pk")).order_by("-created_at", "-pk")
        return super().get_queryset(request).select_related("owner").annotate(
            feedback_status=Subquery(latest.values("status")[:1]))

    @admin.display(description="")
    def preview_small(self, photo):
        return thumbnail_tag(photo)

    @admin.display(description="Preview")
    def preview(self, photo):
        return format_html('<a href="{}"><img src="{}" alt="" style="max-width:420px;max-height:320px;border-radius:8px"></a>',
                           reverse("photo_detail", args=[photo.pk]), reverse("photo_display", args=[photo.pk]))

    @admin.display(description="Feedback", ordering="feedback_status")
    def feedback(self, photo):
        return dict(Critique.Status.choices).get(photo.feedback_status, "None yet")

    @admin.display(description="Dimensions")
    def dimensions(self, photo):
        return f"{photo.width} × {photo.height} px ({photo.megapixels} MP)" if photo.width else "–"

    @admin.display(description="Camera")
    def camera_details(self, photo):
        rows = camera_rows(photo.camera)
        return format_html_join(mark_safe("<br>"), "{}: {}", rows) if rows else "No camera settings in this file."

    @admin.display(description="Stored files")
    def files(self, photo):
        return format_html_join(mark_safe("<br>"), "{}", ((field.name,) for field in photo.stored_files()))


@admin.register(Critique)
class CritiqueAdmin(admin.ModelAdmin):
    """Read-only: critiques are written by the AI service and kept for monitoring and evaluation."""

    list_display = ["created_at", "photo_link", "owner", "status", "model_name", "latency", "tokens", "cost", "rated",
                    "error_code"]
    list_filter = ["status", "model_name", "error_code", "rating__helpful", "created_at"]
    search_fields = ["photo__original_name", "photo__owner__username", "request_id", "overall"]
    date_hierarchy = "created_at"
    list_select_related = ["photo", "photo__owner", "rating"]
    list_per_page = 50

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    @admin.display(description="Rating", ordering="rating__helpful")
    def rated(self, critique):
        rating = getattr(critique, "rating", None)
        return f"{rating.helpful}/5" if rating else "–"

    @admin.display(description="Photo", ordering="photo__original_name")
    def photo_link(self, critique):
        return format_html('<a href="{}">{}</a>', reverse("admin:app_photo_change", args=[critique.photo_id]),
                           critique.photo.original_name)

    @admin.display(description="Owner", ordering="photo__owner__username")
    def owner(self, critique):
        return critique.photo.owner

    @admin.display(description="Time", ordering="latency_ms")
    def latency(self, critique):
        return f"{critique.latency_ms / 1000:.1f} s" if critique.latency_ms is not None else "–"

    @admin.display(description="Tokens in / out")
    def tokens(self, critique):
        if critique.input_tokens is None:
            return "–"
        return f"{critique.input_tokens:,} / {critique.output_tokens:,}"

    @admin.display(description="Est. cost")
    def cost(self, critique):
        return money(critique.estimated_cost)


@admin.register(FeedbackRating)
class FeedbackRatingAdmin(admin.ModelAdmin):
    """Read-only: ratings are the photographers' own answers, used as evaluation evidence (Milestone 4)."""

    list_display = ["created_at", "stars", "photo_link", "owner", "most_useful", "comment"]
    list_filter = ["helpful", "most_useful", "created_at"]
    search_fields = ["comment", "critique__photo__original_name", "critique__photo__owner__username"]
    date_hierarchy = "created_at"
    list_select_related = ["critique__photo__owner"]

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    @admin.display(description="Helpful", ordering="helpful")
    def stars(self, rating):
        return f"{'★' * rating.helpful}{'☆' * (5 - rating.helpful)} {rating.get_helpful_display()}"

    @admin.display(description="Photo", ordering="critique__photo__original_name")
    def photo_link(self, rating):
        return format_html('<a href="{}">{}</a>', reverse("admin:app_critique_change", args=[rating.critique_id]),
                           rating.critique.photo.original_name)

    @admin.display(description="Photographer", ordering="critique__photo__owner__username")
    def owner(self, rating):
        return rating.critique.photo.owner


@admin.register(QualityReview)
class QualityReviewAdmin(admin.ModelAdmin):
    """Read-only list of expert reviews (Milestone 4). Reviews are written on the review page (Staff → Review)."""

    list_display = ["updated_at", "photo_link", "reviewer", "average", *QualityReview.CRITERIA, "notes"]
    list_filter = ["reviewer", "updated_at"]
    search_fields = ["notes", "critique__photo__original_name"]
    list_select_related = ["critique__photo", "reviewer"]

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    @admin.display(description="Photo", ordering="critique__photo__original_name")
    def photo_link(self, review):
        return format_html('<a href="{}">{}</a>', reverse("review_critique", args=[review.critique_id]),
                           review.critique.photo.original_name)


@admin.register(UsabilitySurvey)
class UsabilitySurveyAdmin(admin.ModelAdmin):
    """Read-only survey responses (Milestone 4). Open one to see every answer next to its statement."""

    list_display = ["created_at", "user", "score", "grade", "satisfaction", "comment"]
    list_filter = ["satisfaction", "created_at"]
    search_fields = ["user__username", "comment"]
    date_hierarchy = "created_at"
    list_select_related = ["user"]

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    @admin.display(description="SUS score")
    def score(self, survey):
        return f"{survey.sus_score:g}"


# --- Site content -----------------------------------------------------------------------------------

@admin.register(SiteNotice)
class SiteNoticeAdmin(admin.ModelAdmin):
    list_display = ["message", "level", "is_active", "showing_now", "starts_at", "ends_at", "created_at"]
    list_filter = ["is_active", "level"]
    list_editable = ["is_active"]
    search_fields = ["message"]

    @admin.display(description="Showing now", boolean=True)
    def showing_now(self, notice):
        return SiteNotice.objects.current().filter(pk=notice.pk).exists()
