from django.contrib.auth import views as auth_views
from django.urls import path

from . import views
from .forms import LoginForm

urlpatterns = [
    path("", views.uploads, name="uploads"),
    path("accounts/register/", views.register, name="register"),
    path("staff/monitoring/", views.monitoring_dashboard, name="monitoring"),
    path("staff/evaluation/", views.evaluation_report, name="evaluation"),
    path("staff/evaluation/<slug:dataset>.csv", views.evaluation_export, name="evaluation_export"),
    path("staff/reviews/", views.review_queue, name="review_queue"),
    path("staff/reviews/<int:pk>/", views.review_critique, name="review_critique"),
    path("staff/reviews/<int:pk>/skip/", views.skip_review, name="skip_review"),
    path("staff/reviews/skipped/reset/", views.reset_skipped_reviews, name="reset_skipped_reviews"),
    path("survey/", views.usability_survey, name="survey"),
    path("survey/later/", views.survey_later, name="survey_later"),
    path("accounts/login/", auth_views.LoginView.as_view(template_name="app/login.html", authentication_form=LoginForm), name="login"),
    path("accounts/logout/", auth_views.LogoutView.as_view(), name="logout"),
    path("photos/upload/", views.upload_photo, name="upload"),
    path("photos/<int:pk>/", views.photo_detail, name="photo_detail"),
    path("photos/<int:pk>/image/", views.photo_image, name="photo_image"),
    path("photos/<int:pk>/thumbnail/", views.photo_thumbnail, name="photo_thumbnail"),
    path("photos/<int:pk>/display/", views.photo_display, name="photo_display"),
    path("photos/<int:pk>/edit/", views.edit_intention, name="edit_intention"),
    path("photos/<int:pk>/delete/", views.delete_photo, name="delete_photo"),
    path("photos/<int:pk>/critique/", views.critique_photo, name="critique_photo"),
    path("photos/<int:pk>/critique/status/", views.critique_status, name="critique_status"),
    path("photos/<int:pk>/rating/", views.rate_feedback, name="rate_feedback"),
]
