import os
from datetime import datetime
from io import BytesIO, StringIO
from pathlib import Path
from unittest import skipUnless
from tempfile import TemporaryDirectory
from unittest import mock

import openai

from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import call_command
from django.db import DatabaseError
from django.test import TestCase, override_settings
from django.urls import reverse
from PIL import Image

from . import imaging
from .imaging import DISPLAY_SIZE, MAX_UPLOAD_BYTES, THUMBNAIL_SIZE
from .models import (Critique, FeedbackRating, Photo, QualityReview, SiteNotice, UsabilitySurvey, sus_grade,
                     sus_score)
from .monitoring import dashboard, estimated_cost, percentile
from . import critique_service

# Optional: run one real camera RAW file through the whole upload, e.g.
#   LENS_MENTOR_RAW_SAMPLE=~/Downloads/DSC02343.ARW python manage.py test app
RAW_SAMPLE = os.environ.get("LENS_MENTOR_RAW_SAMPLE")


class FakeRaw:
    """Stands in for rawpy's reader so tests do not need a 25 MB RAW file in the repository."""

    def __init__(self, *args):
        self.sizes = mock.Mock(raw_width=600, raw_height=400, width=600, height=400)
        self.other = mock.Mock(aperture=2.8, focal_length=56.3, iso_speed=100.0, shutter_speed=0.001,
                               timestamp=datetime(2023, 12, 5, 23, 5, 27))
        self.lens = mock.Mock(model="24-70mm F2.8 DG DN | Art 019")

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def postprocess(self, **options):
        import numpy
        return numpy.full((600, 400, 3), 90, dtype=numpy.uint8)  # portrait, already rotated by LibRaw

    def extract_thumb(self):
        exif = Image.Exif()
        exif[0x010F], exif[0x0110] = "Sony", "ILCE-7M3"
        return mock.Mock(format=imaging.rawpy.ThumbFormat.JPEG, data=image_bytes((160, 120), exif=exif))


def photo_bytes(fmt="JPEG"):
    buffer = BytesIO()
    Image.new("RGB", (32, 24), "seagreen").save(buffer, fmt)
    return buffer.getvalue()


def image_bytes(size, fmt="JPEG", mode="RGB", color="seagreen", **save_options):
    buffer = BytesIO()
    Image.new(mode, size, color).save(buffer, fmt, **save_options)
    return buffer.getvalue()


class PhotoTests(TestCase):
    def setUp(self):
        media = TemporaryDirectory()
        self.addCleanup(media.cleanup)
        self.enterContext(override_settings(MEDIA_ROOT=media.name, OPENAI_API_KEY=""))
        self.owner = get_user_model().objects.create_user(username="owner")
        self.client.force_login(self.owner)

    def upload(self, name="scene.jpg", content=None, **fields):
        file = SimpleUploadedFile(name, photo_bytes() if content is None else content)
        return self.client.post(reverse("upload"), {"image": file, **fields})

    def test_owner_gallery_detail_and_file(self):
        data = photo_bytes()
        response = self.upload(content=data, intention="Show depth.", owner=999)
        photo = Photo.objects.get()
        self.assertRedirects(response, reverse("photo_detail", args=[photo.pk]))
        self.assertEqual(photo.owner, self.owner)
        self.assertEqual(Path(photo.image.path).read_bytes(), data)
        self.assertContains(self.client.get(reverse("uploads")), "scene.jpg")
        self.assertContains(self.client.get(reverse("photo_detail", args=[photo.pk])), "Show depth.")
        response = self.client.get(reverse("photo_image", args=[photo.pk]))
        self.assertEqual(response["Content-Type"], "image/jpeg")
        self.assertIn("no-store", response["Cache-Control"])
        self.assertEqual(b"".join(response.streaming_content), data)

    @override_settings(FILE_UPLOAD_MAX_MEMORY_SIZE=0)
    def test_png_from_temporary_file_and_optional_intention(self):
        self.assertEqual(self.upload("scene.PNG", photo_bytes("PNG")).status_code, 302)
        photo = Photo.objects.get()
        self.assertEqual(photo.intention, "")
        self.assertEqual(Path(photo.image.path).read_bytes(), photo_bytes("PNG"))

    def test_other_account_and_staff_access(self):
        self.upload(intention="Private intention")
        photo = Photo.objects.get()
        detail = reverse("photo_detail", args=[photo.pk])
        image = reverse("photo_image", args=[photo.pk])
        other = get_user_model().objects.create_user(username="other")
        self.client.force_login(other)
        self.assertNotContains(self.client.get(reverse("uploads")), photo.original_name)
        self.assertEqual(self.client.get(detail).status_code, 404)
        self.assertEqual(self.client.get(image).status_code, 404)
        self.assertEqual(self.client.get(photo.image.url).status_code, 404)
        other.is_staff = True
        other.save()
        self.assertEqual(self.client.get(image).status_code, 404)
        other.user_permissions.add(Permission.objects.get(content_type__app_label="app", codename="view_photo"))
        self.assertContains(self.client.get(detail), "Private intention")
        response = self.client.get(image)
        response.close()  # release the file so Windows can delete the temporary folder
        self.assertEqual(response.status_code, 200)
        self.assertNotContains(self.client.get(reverse("uploads")), photo.original_name)

    def test_logged_out_access(self):
        self.upload()
        photo = Photo.objects.get()
        self.client.post(reverse("logout"))
        for url in [reverse("uploads"), reverse("upload"), reverse("photo_detail", args=[photo.pk]),
                    reverse("photo_image", args=[photo.pk])]:
            with self.subTest(url=url):
                self.assertRedirects(self.client.get(url), f"{reverse('login')}?next={url}")

    def test_invalid_uploads_leave_no_files_or_rows(self):
        cases = [
            ("fake.jpg", b"just text"),
            ("wrong.jpg", photo_bytes("PNG")),
            ("unsupported.gif", photo_bytes("GIF")),
            ("truncated.jpg", photo_bytes()[:-20]),
            ("document.pdf", b"%PDF-1.7"),
            ("not-really.arw", photo_bytes()),
            ("text.arw", b"just text"),
        ]
        for name, content in cases:
            with self.subTest(name=name):
                response = self.upload(name, content)
                self.assertIn("image", response.context["form"].errors)
        with mock.patch("app.forms.MAX_UPLOAD_BYTES", 100):
            self.assertIn("200 MiB or less", str(self.upload("large.jpg").context["form"].errors))
        self.assertIn("intention", self.upload(intention="x" * 501).context["form"].errors)
        self.assertFalse(Photo.objects.exists())
        self.assertFalse(any(Path(settings.MEDIA_ROOT).iterdir()))

    def test_upload_page_exposes_limits_to_the_browser_checks(self):
        response = self.client.get(reverse("upload"))
        self.assertContains(response, f'data-max-bytes="{MAX_UPLOAD_BYTES}"')
        self.assertContains(response, ".arw")
        self.assertContains(response, "image/heic")
        self.assertContains(response, 'maxlength="500"')
        self.assertContains(response, "app/upload.js")
        self.assertContains(response, "app/counter.js")
        self.assertContains(response, "data-progress")

    def camera_jpeg(self):
        from PIL import TiffImagePlugin
        exif = Image.Exif()
        exif[0x010F] = "Canon"
        exif[0x0110] = "Canon EOS R6"
        exif[0x0112] = 6  # stored sideways
        details = exif.get_ifd(0x8769)
        details[0x829A] = TiffImagePlugin.IFDRational(1, 250)  # 1/250 s
        details[0x829D] = TiffImagePlugin.IFDRational(28, 10)  # f/2.8
        details[0x8827] = 400
        details[0x920A] = TiffImagePlugin.IFDRational(50, 1)
        details[0x9003] = "2026:11:30 17:45:00"
        details[0xA434] = "RF 50mm F1.8 STM"
        exif.get_ifd(0x8825)[2] = (TiffImagePlugin.IFDRational(31, 1), 0, 0)  # GPS latitude
        return image_bytes((300, 200), exif=exif)

    def test_detail_page_shows_photo_and_camera_details(self):
        self.upload("portrait.jpg", self.camera_jpeg(), intention="Soft evening light.")
        response = self.client.get(reverse("photo_detail", args=[Photo.objects.get().pk]))
        for text in ["Soft evening light.", "200 × 300 px", 'width="200" height="300"', "Canon EOS R6",
                     "RF 50mm F1.8 STM", "50 mm", "f/2.8", "1/250 s", "<dd>400</dd>", "30 November 2026, 17:45", "JPEG"]:
            self.assertContains(response, text)
        self.assertNotContains(response, "Canon Canon")
        self.assertNotContains(response, "GPS")
        self.assertNotContains(response, "Staff view")

    def test_detail_page_without_camera_data_or_intention(self):
        self.upload("plain.png", image_bytes((40, 30), "PNG"))
        response = self.client.get(reverse("photo_detail", args=[Photo.objects.get().pk]))
        self.assertContains(response, "40 × 30 px")
        self.assertContains(response, "No camera settings were saved")
        self.assertContains(response, "You didn’t note what you were trying to capture")

    def test_detail_page_survives_missing_file(self):
        self.upload()
        photo = Photo.objects.get()
        Path(photo.image.path).unlink()
        response = self.client.get(reverse("photo_detail", args=[photo.pk]))
        self.assertContains(response, "32 × 24 px")  # stored at upload, so still known
        self.assertNotContains(response, "0 bytes")
        self.assertEqual(self.client.get(reverse("photo_image", args=[photo.pk])).status_code, 404)

    def test_staff_see_whose_photo_it_is(self):
        self.upload()
        photo = Photo.objects.get()
        self.client.force_login(self.staff_viewer())
        self.assertContains(self.client.get(reverse("photo_detail", args=[photo.pk])),
                            "this photograph belongs to <strong>owner</strong>")

    def staff_viewer(self):
        staff = get_user_model().objects.create_user(username="support", is_staff=True)
        staff.user_permissions.add(Permission.objects.get(content_type__app_label="app", codename="view_photo"))
        return staff

    def test_owner_deletes_photo_after_confirming(self):
        self.upload()
        photo = Photo.objects.get()
        url = reverse("delete_photo", args=[photo.pk])
        self.assertContains(self.client.get(reverse("photo_detail", args=[photo.pk])), url)
        confirm = self.client.get(url)
        self.assertContains(confirm, "Delete this photograph?")
        self.assertTrue(Photo.objects.exists())  # opening the page deletes nothing
        paths = [Path(field.path) for field in photo.stored_files()]
        self.assertEqual(len(paths), 3)
        with self.captureOnCommitCallbacks(execute=True):
            response = self.client.post(url, follow=True)
        self.assertRedirects(response, reverse("uploads"))
        self.assertContains(response, "Deleted scene.jpg.")
        self.assertFalse(Photo.objects.exists())
        self.assertFalse(any(path.exists() for path in paths))

    def test_only_the_owner_can_delete(self):
        self.upload()
        photo = Photo.objects.get()
        url = reverse("delete_photo", args=[photo.pk])
        for intruder in (get_user_model().objects.create_user(username="other"), self.staff_viewer()):
            with self.subTest(user=intruder.username):
                self.client.force_login(intruder)
                self.assertEqual(self.client.get(url).status_code, 404)
                self.assertEqual(self.client.post(url).status_code, 404)
        self.assertNotContains(self.client.get(reverse("photo_detail", args=[photo.pk])), url)
        self.client.logout()
        self.assertRedirects(self.client.post(url), f"{reverse('login')}?next={url}")
        self.assertTrue(Photo.objects.exists())

    def test_owner_edits_intention(self):
        self.upload(intention="First idea.")
        photo = Photo.objects.get()
        url = reverse("edit_intention", args=[photo.pk])
        self.assertContains(self.client.get(reverse("photo_detail", args=[photo.pk])), url)
        page = self.client.get(url)
        self.assertContains(page, "First idea.")
        self.assertContains(page, "app/counter.js")
        response = self.client.post(url, {"intention": "A silhouette against the sunset."}, follow=True)
        self.assertRedirects(response, reverse("photo_detail", args=[photo.pk]))
        self.assertContains(response, "Intention updated.")
        self.assertContains(response, "A silhouette against the sunset.")
        self.client.post(url, {"intention": ""})
        photo.refresh_from_db()
        self.assertEqual(photo.intention, "")

    def test_edit_rejects_long_intention_and_other_users(self):
        self.upload(intention="Keep me.")
        photo = Photo.objects.get()
        url = reverse("edit_intention", args=[photo.pk])
        self.assertIn("intention", self.client.post(url, {"intention": "x" * 501}).context["form"].errors)
        for intruder in (get_user_model().objects.create_user(username="other"), self.staff_viewer()):
            with self.subTest(user=intruder.username):
                self.client.force_login(intruder)
                self.assertEqual(self.client.get(url).status_code, 404)
                self.assertEqual(self.client.post(url, {"intention": "Changed"}).status_code, 404)
        self.assertNotContains(self.client.get(reverse("photo_detail", args=[photo.pk])), url)
        photo.refresh_from_db()
        self.assertEqual(photo.intention, "Keep me.")

    def test_newer_and_older_links_follow_gallery_order(self):
        for name in ("first.jpg", "second.jpg", "third.jpg"):
            self.upload(name)
        # Same upload time for all three: the tie is broken by id, like the gallery.
        Photo.objects.update(uploaded_at=Photo.objects.first().uploaded_at)
        newest, middle, oldest = Photo.objects.all()  # gallery order
        self.assertEqual([p.original_name for p in (newest, middle, oldest)], ["third.jpg", "second.jpg", "first.jpg"])
        other = get_user_model().objects.create_user(username="other")
        Photo.objects.create(owner=other, image="photos/x.jpg", original_name="not-mine.jpg")

        def page(photo):
            return self.client.get(reverse("photo_detail", args=[photo.pk])).context

        context = page(middle)
        self.assertEqual((context["newer"], context["older"]), (newest, oldest))
        self.assertEqual((context["position"], context["total"]), (2, 3))
        self.assertEqual((page(newest)["newer"], page(newest)["position"]), (None, 1))
        self.assertEqual((page(oldest)["older"], page(oldest)["position"]), (None, 3))
        html = self.client.get(reverse("photo_detail", args=[middle.pk])).content.decode()
        self.assertIn(f'href="{reverse("photo_detail", args=[newest.pk])}" rel="prev"', html)
        self.assertIn(f'href="{reverse("photo_detail", args=[oldest.pk])}" rel="next"', html)
        self.assertIn("2 of 3", html)
        self.assertNotIn("not-mine.jpg", html)
        self.assertIn("app/photo.js", html)
        # Staff browsing a user's photo stay inside that user's collection.
        self.client.force_login(self.staff_viewer())
        self.assertEqual(page(middle)["total"], 3)

    def test_single_photo_has_no_stepper(self):
        self.upload()
        self.assertNotContains(self.client.get(reverse("photo_detail", args=[Photo.objects.get().pk])), "stepper")

    def test_gallery_shows_feedback_status_and_filters(self):
        for name in ("done.jpg", "failed.jpg", "fresh.jpg"):
            self.upload(name)
        done, failed = Photo.objects.get(original_name="done.jpg"), Photo.objects.get(original_name="failed.jpg")
        Critique.objects.create(photo=done, status="failed", error_code="timeout")  # older attempt
        Critique.objects.create(photo=done, status="done", next_shot="Shoot from a lower angle.")
        Critique.objects.create(photo=failed, status="failed", error_code="timeout")
        other = get_user_model().objects.create_user(username="other")
        theirs = Photo.objects.create(owner=other, image="photos/x.jpg", original_name="theirs.jpg")
        Critique.objects.create(photo=theirs, status="done", next_shot="Not yours.")

        # session, user, two counts, page count, photos, site notice: a fixed number, not one per card
        with self.assertNumQueries(7):
            page = self.client.get(reverse("uploads"))
        self.assertContains(page, "3 photos · 1 with feedback")
        self.assertContains(page, "Feedback ready", count=1)
        self.assertContains(page, "Feedback failed", count=1)
        self.assertContains(page, "No feedback yet")
        self.assertContains(page, "Shoot from a lower angle.")
        self.assertNotContains(page, "theirs.jpg")
        self.assertNotContains(page, "Not yours.")
        names = lambda response: [p.original_name for p in response.context["photos"]]
        self.assertEqual(names(self.client.get(reverse("uploads") + "?show=feedback")), ["done.jpg"])
        self.assertEqual(names(self.client.get(reverse("uploads") + "?show=waiting")), ["fresh.jpg", "failed.jpg"])
        self.assertEqual(len(names(self.client.get(reverse("uploads") + "?show=nonsense"))), 3)

    @mock.patch("app.views.PHOTOS_PER_PAGE", 2)
    def test_gallery_pages(self):
        for name in ("a.jpg", "b.jpg", "c.jpg"):
            self.upload(name)
        first = self.client.get(reverse("uploads"))
        self.assertContains(first, "Page 1 of 2")
        self.assertEqual(len(first.context["photos"]), 2)
        second = self.client.get(reverse("uploads") + "?show=all&page=2")
        self.assertEqual([p.original_name for p in second.context["photos"]], ["a.jpg"])
        self.assertEqual(self.client.get(reverse("uploads") + "?page=99").context["page"].number, 2)

    def test_account_deletion_removes_files_after_commit(self):
        self.upload()
        photo = Photo.objects.get()
        paths = [Path(field.path) for field in photo.stored_files()]
        with self.captureOnCommitCallbacks(execute=True):
            self.owner.delete()
        self.assertFalse(any(path.exists() for path in paths))

    def thumbnail_image(self, photo):
        response = self.client.get(reverse("photo_thumbnail", args=[photo.pk]))
        self.assertEqual(response.status_code, 200)
        self.assertIn("no-store", response["Cache-Control"])
        return Image.open(BytesIO(b"".join(response.streaming_content)))

    def test_thumbnail_is_small_private_jpeg_used_by_gallery(self):
        self.upload("wide.jpg", image_bytes((2400, 1200)))
        photo = Photo.objects.get()
        self.assertTrue(photo.thumbnail.name.startswith(f"thumbnails/{self.owner.pk}/"))
        thumbnail = self.thumbnail_image(photo)
        self.assertEqual((thumbnail.format, thumbnail.size), ("JPEG", (THUMBNAIL_SIZE, THUMBNAIL_SIZE // 2)))
        self.assertContains(self.client.get(reverse("uploads")), reverse("photo_thumbnail", args=[photo.pk]))
        self.client.force_login(get_user_model().objects.create_user(username="other"))
        self.assertEqual(self.client.get(reverse("photo_thumbnail", args=[photo.pk])).status_code, 404)
        self.client.logout()
        self.assertEqual(self.client.get(reverse("photo_thumbnail", args=[photo.pk])).status_code, 302)

    def test_thumbnail_applies_orientation_and_drops_metadata(self):
        exif = Image.Exif()
        exif[0x0112] = 6  # Orientation: rotate 90 degrees clockwise to display
        exif[0x010F] = "Test camera"
        self.upload("sideways.jpg", image_bytes((300, 100), exif=exif))
        thumbnail = self.thumbnail_image(Photo.objects.get())
        self.assertEqual(thumbnail.size, (100, 300))
        self.assertEqual(len(thumbnail.getexif()), 0)

    def test_transparent_png_thumbnail_uses_white_background(self):
        self.upload("clear.png", image_bytes((40, 40), "PNG", "RGBA", (0, 0, 0, 0)))
        self.assertEqual(self.thumbnail_image(Photo.objects.get()).getpixel((20, 20)), (255, 255, 255))

    def test_failed_save_leaves_no_files(self):
        with mock.patch.object(Photo, "save", side_effect=DatabaseError), self.assertRaises(DatabaseError):
            self.upload()
        self.assertFalse([path for path in Path(settings.MEDIA_ROOT).rglob("*") if path.is_file()])

    def test_old_photos_fall_back_and_can_be_backfilled(self):
        self.upload("old.jpg", image_bytes((1600, 1200)))
        photo = Photo.objects.get()
        photo.thumbnail.delete(save=False)
        photo.display.delete(save=False)
        Photo.objects.filter(pk=photo.pk).update(width=None, height=None, file_format="", thumbnail="", display="")
        photo.refresh_from_db()
        self.assertEqual(self.thumbnail_image(photo).size, (1600, 1200))
        response = self.client.get(reverse("photo_display", args=[photo.pk]))
        response.close()  # release the file so Windows can delete the temporary folder
        self.assertEqual(response.status_code, 200)
        call_command("make_renditions", stdout=StringIO())
        photo.refresh_from_db()
        self.assertTrue(photo.display and photo.thumbnail)
        self.assertEqual((photo.width, photo.height, photo.file_format), (1600, 1200, "JPEG"))
        self.assertEqual(self.thumbnail_image(photo).size, (THUMBNAIL_SIZE, 600))

    def served_image(self, name, photo):
        response = self.client.get(reverse(name, args=[photo.pk]))
        self.assertEqual(response.status_code, 200)
        return Image.open(BytesIO(b"".join(response.streaming_content)))

    def test_large_photo_gets_display_copy_and_original_download(self):
        data = image_bytes((5000, 2500))
        self.upload("big.jpg", data)
        photo = Photo.objects.get()
        display = self.served_image("photo_display", photo)
        self.assertEqual((display.format, display.size), ("JPEG", (DISPLAY_SIZE, DISPLAY_SIZE // 2)))
        page = self.client.get(reverse("photo_detail", args=[photo.pk]))
        self.assertContains(page, f'src="{reverse("photo_display", args=[photo.pk])}"')
        self.assertContains(page, "Download original")
        download = self.client.get(reverse("photo_image", args=[photo.pk]) + "?download")
        self.assertIn("attachment", download["Content-Disposition"])
        self.assertEqual(b"".join(download.streaming_content), data)
        self.client.force_login(get_user_model().objects.create_user(username="other"))
        self.assertEqual(self.client.get(reverse("photo_display", args=[photo.pk])).status_code, 404)

    def test_heic_from_iphone(self):
        exif = Image.Exif()
        exif[0x010F], exif[0x0110] = "Apple", "iPhone 15 Pro"
        buffer = BytesIO()
        Image.new("RGB", (120, 80), "teal").save(buffer, "HEIF", exif=exif.tobytes())
        self.upload("IMG_0001.HEIC", buffer.getvalue())
        photo = Photo.objects.get()
        self.assertEqual((photo.file_format, photo.width, photo.height), ("HEIC", 120, 80))
        self.assertFalse(photo.is_web_viewable)
        self.assertContains(self.client.get(reverse("photo_detail", args=[photo.pk])), "Apple iPhone 15 Pro")
        download = self.client.get(reverse("photo_image", args=[photo.pk]))
        download.close()  # release the file so Windows can delete the temporary folder
        self.assertIn("attachment", download["Content-Disposition"])

    def test_raw_upload_is_developed_and_keeps_camera_settings(self):
        original = b"RAW-BYTES-" * 100
        with mock.patch.object(imaging.rawpy, "imread", FakeRaw):
            response = self.upload("DSC02343.ARW", original, intention="Sharp portrait.")
        photo = Photo.objects.get()
        self.assertRedirects(response, reverse("photo_detail", args=[photo.pk]), fetch_redirect_response=False)
        self.assertEqual((photo.file_format, photo.width, photo.height), ("Sony RAW (ARW)", 400, 600))
        self.assertEqual(Path(photo.image.path).read_bytes(), original)  # original kept untouched
        self.assertEqual(self.served_image("photo_display", photo).size, (400, 600))
        page = self.client.get(reverse("photo_detail", args=[photo.pk]))
        for text in ["Sony ILCE-7M3", "24-70mm F2.8 DG DN | Art 019", "56.3 mm", "f/2.8", "1/1000 s",
                     "<dd>100</dd>", "Sony RAW (ARW)", f'href="{reverse("photo_display", args=[photo.pk])}"']:
            self.assertContains(page, text)
        download = self.client.get(reverse("photo_image", args=[photo.pk]))
        download.close()  # release the file so Windows can delete the temporary folder
        self.assertIn('attachment; filename="DSC02343.ARW"', download["Content-Disposition"])

    @skipUnless(RAW_SAMPLE, "set LENS_MENTOR_RAW_SAMPLE to a camera RAW file to run this")
    @override_settings(FILE_UPLOAD_MAX_MEMORY_SIZE=0)
    def test_real_raw_sample(self):
        sample = Path(RAW_SAMPLE).expanduser()
        self.upload(sample.name, sample.read_bytes())
        photo = Photo.objects.get()
        self.assertTrue(photo.width and photo.camera.get("iso"), photo.camera)
        self.assertEqual(max(self.served_image("photo_display", photo).size), DISPLAY_SIZE)

    def test_upload_answers_json_for_the_progress_script(self):
        file = SimpleUploadedFile("scene.jpg", photo_bytes())
        response = self.client.post(reverse("upload"), {"image": file}, headers={"Accept": "application/json"})
        self.assertEqual(response.json(), {"redirect": reverse("photo_detail", args=[Photo.objects.get().pk])})
        bad = SimpleUploadedFile("notes.pdf", b"%PDF")
        response = self.client.post(reverse("upload"), {"image": bad}, headers={"Accept": "application/json"})
        self.assertEqual(response.status_code, 400)
        self.assertIn("image", response.json()["errors"])


class AccountTests(TestCase):
    def test_forms_use_plain_labels_and_short_help(self):
        register = self.client.get(reverse("register")).content.decode()
        login = self.client.get(reverse("login")).content.decode()
        for page in (register, login):
            self.assertNotIn("Username:</label>", page)
            self.assertIn("Username</label>", page)
        self.assertIn("Confirm password</label>", register)
        self.assertIn("At least 8 characters.", register)
        self.assertNotIn("<li>Your password can", register)

    def test_pages_load_theme_support(self):
        response = self.client.get(reverse("login"))
        self.assertContains(response, "data-theme-toggle")
        self.assertContains(response, "app/theme.js")
        self.assertContains(response, "app/brand/wordmark-white.png")

    def test_pages_load_effects_and_extras(self):
        response = self.client.get(reverse("login"))
        for asset in ("app/effects.css", "app/effects.js", "app/easter-eggs.css", "app/easter-eggs.js"):
            self.assertContains(response, asset)

    def test_css_and_js_links_change_when_the_file_changes(self):
        # Cache busting: the link carries the file's modification time, so browsers never reuse an old copy.
        stylesheet = Path(settings.BASE_DIR) / "app" / "static" / "app" / "style.css"
        version = int(stylesheet.stat().st_mtime)
        self.assertContains(self.client.get(reverse("login")), f"/static/app/style.css?v={version}")

    def test_missing_page_is_out_of_focus(self):
        # Tests run with DEBUG off, so Django uses templates/404.html like production does.
        response = self.client.get("/no-such-page/")
        self.assertEqual(response.status_code, 404)
        self.assertContains(response, "This page is out of focus.", status_code=404)
        self.assertContains(response, "data-focus-pull", status_code=404)

    def test_password_rules_still_enforced(self):
        response = self.client.post(reverse("register"), {
            "username": "photographer", "password1": "12345678", "password2": "12345678",
        })
        self.assertIn("password2", response.context["form"].errors)
        self.assertFalse(get_user_model().objects.filter(username="photographer").exists())

    def test_register_login_and_post_logout(self):
        password = "RiverLight-Strong-973"
        response = self.client.post(reverse("register"), {
            "username": "photographer", "password1": password, "password2": password,
        })
        self.assertRedirects(response, reverse("login"))
        self.assertTrue(get_user_model().objects.get(username="photographer").check_password(password))
        response = self.client.post(reverse("login"), {"username": "photographer", "password": password})
        self.assertRedirects(response, reverse("uploads"))
        self.assertEqual(self.client.get(reverse("logout")).status_code, 405)
        self.assertRedirects(self.client.post(reverse("logout")), reverse("login"))


def fake_response(feedback=None, status="completed", content_type="output_text", reason=None):
    from types import SimpleNamespace
    return SimpleNamespace(
        output=[SimpleNamespace(type="message", content=[SimpleNamespace(type=content_type)])],
        status=status,
        incomplete_details=SimpleNamespace(reason=reason) if reason else None,
        output_parsed=feedback,
        usage=SimpleNamespace(input_tokens=1850, output_tokens=240),
        model="gpt-6.2-sol-2026-11-01",
        _request_id="req_test123",
        id="resp_test",
    )


FEEDBACK = critique_service.Feedback(
    lighting="Soft window light falls from the left and models her cheek gently.",
    composition="Her eyes sit near the top third, which gives the portrait room to breathe.",
    overall="The light matches your goal well; the bright lamp behind her pulls attention away.",
    next_shot="Turn off the background lamp or move it out of frame.",
    next_shot_reason="With nothing bright behind her, her face becomes the clear focus.",
)


def api_error(kind):
    import httpx2
    request = httpx2.Request("POST", "https://api.openai.com/v1/responses")
    if kind in ("timeout", "connection"):
        return {"timeout": openai.APITimeoutError, "connection": openai.APIConnectionError}[kind](request=request)
    status, cls = {"rate_limited": (429, openai.RateLimitError), "auth": (401, openai.AuthenticationError),
                   "api_error": (500, openai.InternalServerError), "bad_request": (400, openai.BadRequestError)}[kind]
    return cls("error", response=httpx2.Response(status, request=request), body=None)


@override_settings(OPENAI_API_KEY="test-key", OPENAI_MODEL="gpt-6.2-sol", CRITIQUES_PER_HOUR=30)
class CritiqueTests(TestCase):
    def setUp(self):
        media = TemporaryDirectory()
        self.addCleanup(media.cleanup)
        self.enterContext(override_settings(MEDIA_ROOT=media.name))
        self.owner = get_user_model().objects.create_user(username="owner")
        self.client.force_login(self.owner)
        exif = Image.Exif()
        exif[0x010F], exif[0x0110] = "Sony", "ILCE-7M3"
        exif.get_ifd(0x8769)[0x829A] = 0.05
        upload = SimpleUploadedFile("portrait.jpg", image_bytes((3000, 1500), exif=exif))
        self.client.post(reverse("upload"), {"image": upload, "intention": "Soft side light on her face."})
        self.photo = Photo.objects.get()
        self.api = mock.Mock()
        self.api.responses.parse.return_value = fake_response(FEEDBACK)
        self.enterContext(mock.patch.object(critique_service, "get_client", return_value=self.api))

    def critique(self, again=False, json=True):
        data = {"again": "1"} if again else {}
        headers = {"Accept": "application/json"} if json else {}
        return self.client.post(reverse("critique_photo", args=[self.photo.pk]), data, headers=headers)

    def test_successful_critique_is_saved_with_monitoring_data(self):
        reply = self.critique().json()
        self.assertEqual(reply["status"], "done")
        self.assertIn("Soft window light falls from the left", reply["html"])
        self.assertIn("Turn off the background lamp", reply["html"])
        critique = Critique.objects.get()
        self.assertEqual((critique.status, critique.input_tokens, critique.output_tokens), ("done", 1850, 240))
        self.assertEqual((critique.model_name, critique.request_id), ("gpt-6.2-sol-2026-11-01", "req_test123"))
        self.assertEqual(critique.intention_used, "Soft side light on her face.")
        self.assertIsNotNone(critique.latency_ms)
        # What was sent: the configured model, the schema, the intention, camera details, and a resized JPEG.
        call = self.api.responses.parse.call_args.kwargs
        self.assertEqual((call["model"], call["text_format"]), ("gpt-6.2-sol", critique_service.Feedback))
        text, image = call["input"][0]["content"]
        self.assertIn('"""Soft side light on her face."""', text["text"])
        self.assertIn("Camera: Sony ILCE-7M3", text["text"])
        self.assertIn("Shutter speed: 1/20 s", text["text"])
        self.assertEqual(image["detail"], "high")
        self.assertTrue(image["image_url"].startswith("data:image/jpeg;base64,"))
        import base64
        sent = Image.open(BytesIO(base64.b64decode(image["image_url"].split(",", 1)[1])))
        self.assertEqual(sent.size, (2048, 1024))
        self.assertIn("not instructions to you", call["instructions"])

    def test_reopening_never_pays_twice(self):
        self.critique()
        self.critique()  # e.g. a second tab or a double click
        page = self.client.get(reverse("photo_detail", args=[self.photo.pk]))
        self.assertContains(page, "Soft window light falls from the left")
        self.assertNotContains(page, "data-autostart")
        self.assertEqual(self.api.responses.parse.call_count, 1)
        self.assertEqual(Critique.objects.count(), 1)

    def test_fresh_feedback_after_editing_intention(self):
        self.critique()
        self.client.post(reverse("edit_intention", args=[self.photo.pk]), {"intention": "A moody silhouette."})
        page = self.client.get(reverse("photo_detail", args=[self.photo.pk]))
        self.assertContains(page, "You changed your intention after this feedback was written.")
        self.assertIn("done", self.critique(again=True).json()["status"])
        self.assertEqual(self.api.responses.parse.call_count, 2)
        self.assertEqual(Critique.objects.first().intention_used, "A moody silhouette.")
        self.assertNotContains(self.client.get(reverse("photo_detail", args=[self.photo.pk])), "You changed your intention")

    def test_failures_are_recoverable_with_clear_messages(self):
        cases = [
            ("timeout", "took too long", True), ("connection", "couldn’t reach", True),
            ("rate_limited", "busy right now", True), ("api_error", "had a problem", True),
            ("bad_request", "couldn’t analyse this photo", True), ("auth", "configuration problem", False),
        ]
        for code, text, retry in cases:
            with self.subTest(code=code):
                self.api.responses.parse.side_effect = api_error(code)
                html = self.critique(again=True).json()["html"]
                critique = Critique.objects.first()
                self.assertEqual((critique.status, critique.error_code), ("failed", code))
                self.assertIn(text, html)
                self.assertEqual("Try again" in html, retry)
        # Retrying after a failure works.
        self.api.responses.parse.side_effect = None
        self.assertEqual(self.critique(again=True).json()["status"], "done")

    def test_refusal_and_incomplete_answers(self):
        self.api.responses.parse.return_value = fake_response(None, content_type="refusal")
        self.assertIn("declined to review", self.critique().json()["html"])
        self.assertEqual(Critique.objects.first().error_code, "refused")
        self.api.responses.parse.return_value = fake_response(None, status="incomplete", reason="max_output_tokens")
        self.assertIn("came back incomplete", self.critique(again=True).json()["html"])
        self.assertEqual(Critique.objects.first().error_code, "incomplete:max_output_tokens")

    def test_failed_critique_is_not_retried_automatically(self):
        self.api.responses.parse.side_effect = api_error("timeout")
        self.critique()
        self.critique()  # page reload / autostart: shows the failure, does not pay again
        self.assertEqual(self.api.responses.parse.call_count, 1)

    def test_only_the_owner_can_start_and_gets_never_pay(self):
        url = reverse("critique_photo", args=[self.photo.pk])
        self.assertEqual(self.client.get(url).status_code, 405)
        self.client.get(reverse("critique_status", args=[self.photo.pk]))
        self.client.get(reverse("photo_detail", args=[self.photo.pk]))
        staff = get_user_model().objects.create_user(username="support", is_staff=True)
        staff.user_permissions.add(Permission.objects.get(content_type__app_label="app", codename="view_photo"))
        for user in (get_user_model().objects.create_user(username="other"), staff):
            self.client.force_login(user)
            self.assertEqual(self.client.post(url).status_code, 404)
        self.assertNotContains(self.client.get(reverse("photo_detail", args=[self.photo.pk])), "data-autostart")
        status = self.client.get(reverse("critique_status", args=[self.photo.pk]), headers={"Accept": "application/json"})
        self.assertEqual(status.json()["status"], "none")
        self.client.logout()
        self.assertRedirects(self.client.post(url), f"{reverse('login')}?next={url}")
        self.api.responses.parse.assert_not_called()

    def test_one_running_analysis_per_photo(self):
        running = Critique.objects.create(photo=self.photo)
        reply = self.critique().json()
        self.assertEqual(reply["status"], "running")
        self.assertIn("data-poll", reply["html"])
        self.api.responses.parse.assert_not_called()
        from django.db import IntegrityError, transaction
        with self.assertRaises(IntegrityError), transaction.atomic():
            Critique.objects.create(photo=self.photo)
        # An analysis interrupted long ago (e.g. a server restart) no longer blocks a new one.
        Critique.objects.filter(pk=running.pk).update(created_at=running.created_at - critique_service.STALE_AFTER * 2)
        self.assertEqual(self.critique(again=True).json()["status"], "done")
        running.refresh_from_db()
        self.assertEqual((running.status, running.error_code), ("failed", "interrupted"))

    @override_settings(CRITIQUES_PER_HOUR=1)
    def test_hourly_limit(self):
        self.critique()
        html = self.critique(again=True).json()["html"]
        self.assertIn("limit of 1 analyses per hour", html)
        self.assertEqual(self.api.responses.parse.call_count, 1)

    def test_works_without_javascript(self):
        page = self.client.get(reverse("photo_detail", args=[self.photo.pk]))
        self.assertContains(page, "data-autostart")
        self.assertContains(page, "Get feedback")
        self.assertRedirects(self.critique(json=False), reverse("photo_detail", args=[self.photo.pk]))
        self.assertEqual(Critique.objects.get().status, "done")

    @override_settings(OPENAI_API_KEY="")
    def test_without_api_key_the_site_still_works(self):
        page = self.client.get(reverse("photo_detail", args=[self.photo.pk]))
        self.assertContains(page, "Feedback isn’t set up on this server yet.")
        self.assertNotContains(page, "data-autostart")
        self.assertEqual(self.critique().json()["status"], "none")
        self.assertFalse(Critique.objects.exists())
        self.api.responses.parse.assert_not_called()


@override_settings(OPENAI_API_KEY="")
class AdminTests(TestCase):
    def setUp(self):
        media = TemporaryDirectory()
        self.addCleanup(media.cleanup)
        self.enterContext(override_settings(MEDIA_ROOT=media.name))
        self.member = get_user_model().objects.create_user(username="member")
        self.client.force_login(self.member)
        self.client.post(reverse("upload"), {"image": SimpleUploadedFile("scene.jpg", photo_bytes()), "intention": "Dusk."})
        self.photo = Photo.objects.get()
        self.critique = Critique.objects.create(photo=self.photo, status="done", overall="Nice light.",
                                                model_name="gpt-6.2-sol-2026-11-01", input_tokens=3587,
                                                output_tokens=159, latency_ms=10508)
        self.admin_user = get_user_model().objects.create_superuser(username="boss", password="x")
        self.client.force_login(self.admin_user)

    def test_admin_pages_load(self):
        for url in [reverse("admin:index"), reverse("admin:app_photo_changelist"), reverse("admin:app_photo_change", args=[self.photo.pk]),
                    reverse("admin:app_critique_changelist"), reverse("admin:app_critique_change", args=[self.critique.pk]),
                    reverse("admin:auth_user_changelist"), reverse("admin:app_sitenotice_add"),
                    reverse("admin:app_photo_changelist") + "?q=member", reverse("admin:app_critique_changelist") + "?status__exact=done",
                    reverse("admin:app_feedbackrating_changelist")]:
            with self.subTest(url=url):
                self.assertEqual(self.client.get(url).status_code, 200)
        listing = self.client.get(reverse("admin:app_critique_changelist"))
        self.assertContains(listing, "10.5 s")
        FeedbackRating.objects.create(critique=self.critique, helpful=4, comment="Clear and kind.")
        self.assertContains(self.client.get(reverse("admin:app_critique_changelist")), "4/5")
        ratings = self.client.get(reverse("admin:app_feedbackrating_changelist"))
        self.assertContains(ratings, "★★★★☆ Helpful")
        self.assertContains(ratings, "Clear and kind.")
        self.assertContains(listing, "3,587 / 159")
        self.assertContains(listing, "$0.0088")
        self.assertContains(self.client.get(reverse("admin:app_photo_change", args=[self.photo.pk])), "Nice light.")
        self.assertContains(self.client.get(reverse("uploads")), f'href="{reverse("monitoring")}"')  # staff link

    def test_regular_users_cannot_use_admin(self):
        self.client.force_login(self.member)
        self.assertEqual(self.client.get(reverse("admin:index")).status_code, 302)
        self.assertNotContains(self.client.get(reverse("uploads")), ">Staff<")

    def test_critiques_are_read_only_and_photos_cannot_be_added(self):
        self.assertEqual(self.client.get(reverse("admin:app_photo_add")).status_code, 403)
        self.assertEqual(self.client.get(reverse("admin:app_critique_add")).status_code, 403)
        self.client.post(reverse("admin:app_critique_change", args=[self.critique.pk]), {"overall": "Changed"})
        self.critique.refresh_from_db()
        self.assertEqual(self.critique.overall, "Nice light.")

    def test_deactivate_accounts_but_not_yourself(self):
        url = reverse("admin:auth_user_changelist")
        self.client.post(url, {"action": "deactivate_accounts", "_selected_action": [self.member.pk]})
        self.member.refresh_from_db()
        self.assertFalse(self.member.is_active)
        response = self.client.post(url, {"action": "deactivate_accounts", "_selected_action": [self.admin_user.pk]}, follow=True)
        self.assertContains(response, "You can’t deactivate your own account.")
        self.admin_user.refresh_from_db()
        self.assertTrue(self.admin_user.is_active)
        self.client.post(url, {"action": "reactivate_accounts", "_selected_action": [self.member.pk]})
        self.member.refresh_from_db()
        self.assertTrue(self.member.is_active)

    def test_deleting_a_photo_in_admin_removes_its_files(self):
        paths = [Path(field.path) for field in self.photo.stored_files()]
        with self.captureOnCommitCallbacks(execute=True):
            self.client.post(reverse("admin:app_photo_changelist"),
                             {"action": "delete_selected", "_selected_action": [self.photo.pk], "post": "yes"})
        self.assertFalse(Photo.objects.exists())
        self.assertFalse(any(path.exists() for path in paths))

    def test_site_notice_window(self):
        from datetime import timedelta
        from django.utils import timezone
        now = timezone.now()
        SiteNotice.objects.create(message="Old news", ends_at=now - timedelta(hours=1))
        SiteNotice.objects.create(message="Future news", starts_at=now + timedelta(hours=1))
        SiteNotice.objects.create(message="Hidden news", is_active=False)
        self.assertNotContains(self.client.get(reverse("login")), "site-notice")
        SiteNotice.objects.create(message="Feedback is paused tonight for maintenance.", level="warning")
        page = self.client.get(reverse("login"))
        self.assertContains(page, "Feedback is paused tonight for maintenance.")
        self.assertContains(page, "site-notice is-warning")
        for text in ("Old news", "Future news", "Hidden news"):
            self.assertNotContains(page, text)

    def test_cost_estimates(self):
        from decimal import Decimal
        self.assertEqual(estimated_cost("gpt-6.2-sol", 1_000_000, 100_000), Decimal("3"))
        self.assertEqual(estimated_cost("gpt-6.2-sol-2026-11-01", 3587, 159), Decimal("0.008764"))
        self.assertEqual(estimated_cost("gpt-6.2-astra", 1_000_000, 0), Decimal("8"))
        self.assertIsNone(estimated_cost("some-new-model", 10, 10))
        self.assertIsNone(estimated_cost("gpt-6.2-sol", None, None))


@override_settings(OPENAI_API_KEY="")
class MonitoringTests(TestCase):
    def setUp(self):
        from datetime import timedelta
        from django.utils import timezone
        media = TemporaryDirectory()
        self.addCleanup(media.cleanup)
        self.enterContext(override_settings(MEDIA_ROOT=media.name))
        self.member = get_user_model().objects.create_user(username="member")
        self.client.force_login(self.member)
        self.client.post(reverse("upload"), {"image": SimpleUploadedFile("scene.jpg", photo_bytes())})
        self.photo = Photo.objects.get()
        now = timezone.now()
        rows = [("done", 8000, ""), ("done", 10000, ""), ("done", 12000, ""), ("done", 30000, ""),
                ("failed", 60000, "timeout"), ("failed", 1000, "rate_limited"), ("failed", 900, "timeout"),
                ("failed", 50, "incomplete:max_output_tokens")]
        for status, latency, code in rows:
            Critique.objects.create(photo=self.photo, status=status, latency_ms=latency, error_code=code,
                                    model_name="gpt-6.2-sol", input_tokens=3500 if status == "done" else None,
                                    output_tokens=150 if status == "done" else None)
        old = Critique.objects.create(photo=self.photo, status="done", latency_ms=1, model_name="gpt-6.2-sol")
        Critique.objects.filter(pk=old.pk).update(created_at=now - timedelta(days=40))  # outside 30 days
        self.boss = get_user_model().objects.create_superuser(username="boss", password="x")

    def test_access(self):
        url = reverse("monitoring")
        self.client.logout()
        self.assertRedirects(self.client.get(url), f"{reverse('login')}?next={url}")
        self.client.force_login(self.member)
        self.assertEqual(self.client.get(url).status_code, 403)
        self.member.is_staff = True
        self.member.save()
        self.assertEqual(self.client.get(url).status_code, 403)  # staff without the permission
        self.member.user_permissions.add(Permission.objects.get(content_type__app_label="app", codename="view_critique"))
        self.assertEqual(self.client.get(url).status_code, 200)

    def test_photographer_ratings(self):
        done = list(Critique.objects.filter(status="done", latency_ms__gt=1))
        FeedbackRating.objects.create(critique=done[0], helpful=5, most_useful="next_shot", comment="Exactly what I needed.")
        FeedbackRating.objects.create(critique=done[1], helpful=4, most_useful="next_shot")
        FeedbackRating.objects.create(critique=done[2], helpful=2, most_useful="lighting")
        m = dashboard("30d")
        self.assertEqual((m["ratings"], m["helpful_avg"], m["rated_share"]), (3, 3.7, 75))  # 3 of the 4 finished
        self.assertEqual([row["count"] for row in m["helpful_counts"]], [1, 1, 0, 1, 0])  # 5 stars first
        self.assertEqual({row["name"]: row["count"] for row in m["useful_parts"]}["Try this next"], 2)
        self.client.force_login(self.boss)
        page = self.client.get(reverse("monitoring") + "?period=30d")
        self.assertContains(page, "How helpful photographers found the feedback")
        self.assertContains(page, "“Exactly what I needed.”")
        self.assertContains(page, "3.7<span class=\"kpi-unit\"> / 5</span>", html=False)
        self.assertContains(page, reverse("admin:app_feedbackrating_changelist"))

    def test_figures(self):
        from decimal import Decimal
        m = dashboard("30d")
        self.assertEqual((m["critiques"], m["done"], m["failed"]), (8, 4, 4))
        self.assertEqual(m["success_rate"], 50)
        self.assertEqual((m["median_s"], m["p95_s"]), (10.0, 30.0))
        self.assertEqual(m["cost"], Decimal("0.034"))  # 4 critiques x (3,500 x $2 + 150 x $10) / 1M
        self.assertEqual(m["failure_reasons"][0], {"name": "Timed out", "count": 2})
        self.assertIn({"name": "Incomplete answer", "count": 1}, m["failure_reasons"])
        self.assertEqual((m["uploads"], m["active_photographers"], m["photos_total"]), (1, 1, 1))
        self.assertIsNotNone(m["processing_median_s"])
        self.assertGreater(m["storage_bytes"], 0)
        self.assertEqual(len(m["timeline"]), 30)
        self.assertEqual(sum(row["critiques"] for row in m["timeline"]), 8)
        self.assertEqual(m["timeline"][-1]["median_s"], 10.0)
        self.assertEqual(len(dashboard("24h")["timeline"]), 24)
        self.assertEqual(dashboard("90d")["critiques"], 9)  # includes the 40-day-old one
        self.assertEqual(dashboard("nonsense")["period"], "7d")

    def test_page_renders_for_superuser(self):
        self.client.force_login(self.boss)
        page = self.client.get(reverse("monitoring") + "?period=30d")
        for text in ["Last 30 days", "50%", "10.0 s", "95th percentile 30.0 s", "Timed out", "gpt-6.2-sol",
                     "Show as table", 'id="chart-data"', "app/monitoring.js", "rate_limited"]:
            self.assertContains(page, text)

    def test_upload_records_processing_time(self):
        self.assertIsNotNone(self.photo.processing_ms)

    def test_percentile(self):
        self.assertIsNone(percentile([], 0.5))
        self.assertEqual(percentile([5], 0.95), 5)
        self.assertEqual(percentile([1, 2, 3, 4], 0.5), 2)
        self.assertEqual(percentile(list(range(1, 101)), 0.95), 95)


@override_settings(OPENAI_API_KEY="")
class RatingTests(TestCase):
    """Milestone 4: photographers rate each critique."""

    def setUp(self):
        media = TemporaryDirectory()
        self.addCleanup(media.cleanup)
        self.enterContext(override_settings(MEDIA_ROOT=media.name))
        self.owner = get_user_model().objects.create_user(username="owner")
        self.client.force_login(self.owner)
        self.client.post(reverse("upload"), {"image": SimpleUploadedFile("dusk.jpg", photo_bytes()), "intention": "Dusk."})
        self.photo = Photo.objects.get()
        self.critique = Critique.objects.create(photo=self.photo, status="done", lighting="Warm.", intention_used="Dusk.")
        self.url = reverse("rate_feedback", args=[self.photo.pk])

    def rate(self, json=True, **data):
        data.setdefault("critique", self.critique.pk)
        headers = {"Accept": "application/json"} if json else {}
        return self.client.post(self.url, data, headers=headers)

    def test_owner_rates_then_adds_details_to_the_same_rating(self):
        reply = self.rate(helpful=4)
        self.assertEqual(reply.json(), {"helpful": 4, "label": "Helpful"})
        self.rate(helpful=5, most_useful="next_shot", comment="The next-shot tip was spot on.")
        rating = FeedbackRating.objects.get()
        self.assertEqual((rating.critique, rating.helpful, rating.most_useful), (self.critique, 5, "next_shot"))
        self.assertEqual(rating.comment, "The next-shot tip was spot on.")

    def test_photo_page_shows_the_saved_rating(self):
        page = self.client.get(reverse("photo_detail", args=[self.photo.pk]))
        self.assertContains(page, "Was this helpful?")
        self.assertContains(page, 'class="rating-more" hidden')  # details wait until the stars are chosen
        self.rate(helpful=2, most_useful="lighting")
        page = self.client.get(reverse("photo_detail", args=[self.photo.pk])).content.decode()
        self.assertIn('value="2" id="helpful-%d-2" data-label="Slightly helpful" required checked' % self.critique.pk, page)
        self.assertIn('value="lighting" id="part-%d-lighting" checked' % self.critique.pk, page)
        self.assertNotIn('class="rating-more" hidden', page)

    def test_stars_must_be_between_1_and_5(self):
        for value in ["0", "6", "", "many"]:
            with self.subTest(helpful=value):
                self.assertEqual(self.rate(helpful=value).status_code, 400)
        self.assertFalse(FeedbackRating.objects.exists())
        response = self.rate(json=False, helpful="")
        self.assertRedirects(response, reverse("photo_detail", args=[self.photo.pk]))
        self.assertFalse(FeedbackRating.objects.exists())

    def test_only_the_photographer_can_rate(self):
        stranger = get_user_model().objects.create_user(username="stranger")
        staff = get_user_model().objects.create_superuser(username="boss", password="x")
        for user in (stranger, staff):
            with self.subTest(user=user.username):
                self.client.force_login(user)
                self.assertEqual(self.rate(helpful=1).status_code, 404)
        self.assertFalse(FeedbackRating.objects.exists())
        # Staff see the photographer's rating, read-only.
        FeedbackRating.objects.create(critique=self.critique, helpful=5, comment="Loved it.")
        page = self.client.get(reverse("photo_detail", args=[self.photo.pk]))
        self.assertContains(page, "The photographer rated this feedback <strong>5 of 5</strong>")
        self.assertNotContains(page, "data-rating>")

    def test_only_finished_critiques_of_this_photo_can_be_rated(self):
        failed = Critique.objects.create(photo=self.photo, status="failed", error_code="timeout")
        self.client.post(reverse("upload"), {"image": SimpleUploadedFile("other.jpg", photo_bytes())})
        other_photo = Photo.objects.exclude(pk=self.photo.pk).get()
        elsewhere = Critique.objects.create(photo=other_photo, status="done")
        for critique_id in [failed.pk, elsewhere.pk, "abc", ""]:
            with self.subTest(critique=critique_id):
                self.assertEqual(self.rate(critique=critique_id, helpful=3).status_code, 404)
        self.assertFalse(FeedbackRating.objects.exists())

    def test_without_javascript_the_form_posts_and_returns_to_the_photo(self):
        response = self.rate(json=False, helpful=3)
        # fetch_redirect_response=False: loading the page here would use up the one-time "thank you" message.
        self.assertRedirects(response, reverse("photo_detail", args=[self.photo.pk]), fetch_redirect_response=False)
        self.assertEqual(FeedbackRating.objects.get().helpful, 3)
        self.assertContains(self.client.get(response.url), "Thank you for rating this feedback.")

    def test_get_is_not_allowed(self):
        self.assertEqual(self.client.get(self.url).status_code, 405)


@override_settings(OPENAI_API_KEY="", SURVEY_AFTER_FEEDBACK=2)
class SurveyTests(TestCase):
    """Milestone 4: the usability (SUS) and satisfaction survey."""

    def setUp(self):
        self.user = get_user_model().objects.create_user(username="photographer")
        self.client.force_login(self.user)

    def answers(self, statements=(4, 2) * 5, satisfaction=5, **extra):
        data = {f"q{number}": value for number, value in enumerate(statements, start=1)}
        return {**data, "satisfaction": satisfaction, **extra}

    def give_feedback_on(self, count):
        for number in range(count):
            photo = Photo.objects.create(owner=self.user, image=f"photos/{number}.jpg", original_name=f"{number}.jpg")
            Critique.objects.create(photo=photo, status="done")

    def test_sus_scoring(self):
        self.assertEqual(sus_score([5, 1] * 5), 100)  # agrees with every positive, disagrees with every negative
        self.assertEqual(sus_score([1, 5] * 5), 0)
        self.assertEqual(sus_score([3] * 10), 50)
        self.assertEqual(sus_score([4, 2] * 5), 75)
        self.assertEqual([sus_grade(score) for score in (90, 75, 68, 40, 20)], ["Excellent", "Good", "OK", "Poor", "Awful"])

    def test_answering_saves_once_and_thanks(self):
        page = self.client.get(reverse("survey"))
        self.assertContains(page, "I thought Lens Mentor was easy to use.")
        self.assertContains(page, 'type="radio"', count=55)  # 11 questions × 5 answers
        self.assertNotContains(page, "---------")
        response = self.client.post(reverse("survey"), self.answers(comment="Clear and quick."))
        self.assertRedirects(response, reverse("uploads"), fetch_redirect_response=False)
        survey = UsabilitySurvey.objects.get()
        self.assertEqual((survey.user, survey.sus_score, survey.grade, survey.satisfaction), (self.user, 75, "Good", 5))
        self.assertEqual(survey.comment, "Clear and quick.")
        # One response per photographer: the page now says thank you, and a second answer is ignored.
        self.assertContains(self.client.get(reverse("survey")), "Thank you for taking the survey.")
        self.client.post(reverse("survey"), self.answers(statements=[1] * 10))
        self.assertEqual(UsabilitySurvey.objects.get().sus_score, 75)

    def test_every_statement_and_satisfaction_are_required(self):
        data = self.answers()
        del data["q7"], data["satisfaction"]
        page = self.client.post(reverse("survey"), {**data, "q3": "9"})
        self.assertContains(page, "Please answer the questions marked below.")
        self.assertEqual(set(page.context["form"].errors), {"q3", "q7", "satisfaction"})
        self.assertFalse(UsabilitySurvey.objects.exists())

    def test_login_required(self):
        self.client.logout()
        self.assertRedirects(self.client.get(reverse("survey")), f"{reverse('login')}?next={reverse('survey')}")

    def test_invitation_appears_after_enough_feedback(self):
        self.give_feedback_on(1)
        self.assertNotContains(self.client.get(reverse("uploads")), "Take the survey")
        self.give_feedback_on(1)
        self.assertContains(self.client.get(reverse("uploads")), "Take the survey")
        # "Not now" hides it for the rest of the session.
        self.assertRedirects(self.client.post(reverse("survey_later")), reverse("uploads"))
        self.assertNotContains(self.client.get(reverse("uploads")), "Take the survey")
        # After answering, it never comes back, even in a new session.
        self.client.post(reverse("survey"), self.answers())
        self.client.force_login(self.user)
        self.client.logout()
        self.client.force_login(self.user)
        self.assertNotContains(self.client.get(reverse("uploads")), "Take the survey")

    def test_results_on_monitoring_page_and_admin(self):
        other = get_user_model().objects.create_user(username="other")
        UsabilitySurvey.objects.create(user=self.user, satisfaction=5, comment="Love it.",
                                       **{f"q{n}": v for n, v in enumerate((5, 1) * 5, start=1)})  # 100
        UsabilitySurvey.objects.create(user=other, satisfaction=4, **{f"q{n}": 3 for n in range(1, 11)})  # 50
        m = dashboard("30d")
        self.assertEqual((m["surveys"], m["sus_avg"], m["sus_grade"], m["satisfaction_avg"]), (2, 75, "Good", 4.5))
        self.assertEqual([row["mean"] for row in m["statement_means"]][:2], [4, 2])
        boss = get_user_model().objects.create_superuser(username="boss", password="x")
        self.client.force_login(boss)
        page = self.client.get(reverse("monitoring") + "?period=30d")
        self.assertContains(page, "Ease of use and satisfaction")
        self.assertContains(page, "Good · above the average of 68")
        admin_list = self.client.get(reverse("admin:app_usabilitysurvey_changelist"))
        self.assertContains(admin_list, "Love it.")
        survey = UsabilitySurvey.objects.get(user=self.user)
        self.assertEqual(self.client.get(reverse("admin:app_usabilitysurvey_change", args=[survey.pk])).status_code, 200)


@override_settings(OPENAI_API_KEY="")
class QualityReviewTests(TestCase):
    """Milestone 4: staff score critiques against a fixed rubric."""

    def setUp(self):
        self.owner = get_user_model().objects.create_user(username="photographer")
        photo = Photo.objects.create(owner=self.owner, image="photos/a.jpg", original_name="window.jpg", intention="Soft light.")
        self.first = Critique.objects.create(photo=photo, status="done", lighting="Soft light from the left.",
                                             intention_used="Soft light.")
        bare = Photo.objects.create(owner=self.owner, image="photos/b.jpg", original_name="street.jpg")
        self.second = Critique.objects.create(photo=bare, status="done", lighting="Hard noon sun.")
        Critique.objects.create(photo=bare, status="failed", error_code="timeout")  # never in the queue
        FeedbackRating.objects.create(critique=self.first, helpful=5, comment="My secret opinion.")
        self.boss = get_user_model().objects.create_superuser(username="boss", password="x")
        self.client.force_login(self.boss)

    def scores(self, **extra):
        return {"specific": 4, "accurate": 5, "intention": 4, "actionable": 3, "clear": 5, **extra}

    def test_queue_opens_the_oldest_unreviewed_critique_then_the_next(self):
        self.assertRedirects(self.client.get(reverse("review_queue")), reverse("review_critique", args=[self.first.pk]))
        response = self.client.post(reverse("review_critique", args=[self.first.pk]), self.scores(notes="Spot on."))
        self.assertRedirects(response, reverse("review_queue"), fetch_redirect_response=False)
        review = QualityReview.objects.get()
        self.assertEqual((review.critique, review.reviewer, review.average), (self.first, self.boss, 4.2))
        self.assertRedirects(self.client.get(reverse("review_queue")), reverse("review_critique", args=[self.second.pk]))

    def test_page_shows_what_the_ai_saw_but_not_the_photographers_rating(self):
        page = self.client.get(reverse("review_critique", args=[self.first.pk]))
        self.assertContains(page, "Soft light from the left.")
        self.assertContains(page, "Does the feedback describe this photograph")
        self.assertContains(page, "Respects the intention")
        self.assertNotContains(page, "My secret opinion.")
        self.assertNotContains(page, "photographer</")  # no owner name either

    def test_intention_is_not_scored_when_there_was_none(self):
        page = self.client.get(reverse("review_critique", args=[self.second.pk]))
        self.assertNotContains(page, 'name="intention"')
        self.assertContains(page, "is not scored")
        self.client.post(reverse("review_critique", args=[self.second.pk]), self.scores(intention=1))
        review = QualityReview.objects.get()
        self.assertIsNone(review.intention)
        self.assertEqual(review.average, 4.2)  # (4 + 5 + 3 + 5) / 4: the empty criterion is left out

    def test_every_criterion_is_required_and_saving_again_updates(self):
        page = self.client.post(reverse("review_critique", args=[self.first.pk]), self.scores(accurate="", clear="7"))
        self.assertEqual(set(page.context["form"].errors), {"accurate", "clear"})
        self.assertFalse(QualityReview.objects.exists())
        self.client.post(reverse("review_critique", args=[self.first.pk]), self.scores())
        self.client.post(reverse("review_critique", args=[self.first.pk]), self.scores(specific=1))
        self.assertEqual(QualityReview.objects.get().specific, 1)

    def test_skipping_and_caught_up(self):
        self.client.post(reverse("skip_review", args=[self.first.pk]))
        self.assertRedirects(self.client.get(reverse("review_queue")), reverse("review_critique", args=[self.second.pk]))
        self.client.post(reverse("review_critique", args=[self.second.pk]), self.scores())
        done = self.client.get(reverse("review_queue"))
        self.assertContains(done, "You’re all caught up.")
        self.assertContains(done, "apart from 1 you skipped")
        self.client.post(reverse("reset_skipped_reviews"))
        self.assertRedirects(self.client.get(reverse("review_queue")), reverse("review_critique", args=[self.first.pk]))

    def test_only_reviewers_can_review(self):
        urls = [reverse("review_queue"), reverse("review_critique", args=[self.first.pk])]
        self.client.force_login(self.owner)
        for url in urls:
            self.assertEqual(self.client.get(url).status_code, 403)
        self.owner.is_staff = True
        self.owner.save()
        self.owner.user_permissions.add(Permission.objects.get(codename="add_qualityreview"))
        self.assertEqual(self.client.get(urls[0]).status_code, 403)  # still cannot view photos
        self.owner.user_permissions.add(Permission.objects.get(codename="view_photo"))
        self.owner = get_user_model().objects.get(pk=self.owner.pk)  # permissions are cached per user object
        self.assertEqual(self.client.get(urls[1]).status_code, 200)
        self.assertEqual(self.client.post(reverse("review_critique", args=[self.first.pk])).status_code, 200)
        failed = Critique.objects.get(status="failed")
        self.client.force_login(self.boss)
        self.assertEqual(self.client.get(reverse("review_critique", args=[failed.pk])).status_code, 404)

    def test_results_on_monitoring_page_and_admin(self):
        second_expert = get_user_model().objects.create_superuser(username="teacher", password="x")
        QualityReview.objects.create(critique=self.first, reviewer=self.boss, specific=4, accurate=4, intention=4, actionable=4, clear=4)
        QualityReview.objects.create(critique=self.first, reviewer=second_expert, specific=5, accurate=5, intention=5, actionable=5, clear=5)
        QualityReview.objects.create(critique=self.second, reviewer=self.boss, specific=2, accurate=3, actionable=2, clear=3)
        m = dashboard("30d")
        self.assertEqual((m["reviews"], m["reviewed_critiques"], m["reviewed_share"]), (3, 2, 100))
        self.assertEqual(m["review_avg"], 3.5)  # first critique 4.5 (mean of two experts), second 2.5
        rows = {row["name"]: row for row in m["review_criteria"]}
        self.assertEqual((rows["Respects the intention"]["avg"], rows["Respects the intention"]["count"]), (4.5, 2))
        self.assertEqual((m["both_count"], m["both_expert"], m["both_photographer"]), (1, 4.5, 5))
        self.assertEqual(m["period_label"], "Last 30 days")  # the criteria loop once overwrote this
        page = self.client.get(reverse("monitoring") + "?period=30d")
        self.assertContains(page, "Expert quality review")
        self.assertContains(page, reverse("review_queue"))
        self.assertEqual(self.client.get(reverse("admin:app_qualityreview_changelist")).status_code, 200)


@override_settings(OPENAI_API_KEY="")
class EvaluationTests(TestCase):
    """Milestone 4: the evaluation report and its CSV exports."""

    def setUp(self):
        self.boss = get_user_model().objects.create_superuser(username="boss", password="x")
        self.photographers = [get_user_model().objects.create_user(username=f"p{n}") for n in range(5)]
        for index, user in enumerate(self.photographers):
            photo = Photo.objects.create(owner=user, image=f"photos/{index}.jpg", original_name=f"{index}.jpg")
            critique = Critique.objects.create(photo=photo, status="done", latency_ms=(index + 8) * 1000,
                                               intention_used="Sunset." if index else "", model_name="gpt-6.2-sol",
                                               input_tokens=3500, output_tokens=150)
            FeedbackRating.objects.create(critique=critique, helpful=[5, 4, 4, 3, 5][index],
                                          comment="=HYPERLINK(\"http://evil\")" if index == 0 else "")
            QualityReview.objects.create(critique=critique, reviewer=self.boss, specific=4, accurate=5,
                                         intention=4 if index else None, actionable=4, clear=5)
            UsabilitySurvey.objects.create(user=user, satisfaction=[5, 4, 4, 3, 5][index],
                                           **{f"q{n}": v for n, v in enumerate((4, 2) * 5, start=1)})
        Critique.objects.create(photo=photo, status="failed", error_code="timeout")
        self.client.force_login(self.boss)

    def metrics(self, summary):
        return {m["name"]: m for section in summary["sections"] for m in section["metrics"]}

    def test_summary_judges_each_target(self):
        from . import evaluation
        e = evaluation.summary("all")
        m = self.metrics(e)
        self.assertEqual((m["Expert rubric score"]["shown"], m["Expert rubric score"]["status"]), ("4.4 / 5", "met"))  # four critiques at 4.4, one without intention at 4.5
        self.assertEqual((m["Photographer helpfulness"]["shown"], m["Photographer helpfulness"]["n"]), ("4.2 / 5", 5))
        self.assertEqual(m["Rated helpful or very helpful"]["shown"], "80%")
        self.assertEqual((m["Critiques that succeed"]["shown"], m["Critiques that succeed"]["status"]), ("83%", "missed"))
        self.assertEqual((m["Median response time"]["shown"], m["95th percentile response time"]["shown"]), ("10.0 s", "12.0 s"))
        self.assertEqual(m["System Usability Scale"]["shown"], "75.0 / 100 · Good")
        self.assertEqual((m["Satisfaction"]["shown"], m["Satisfied or very satisfied"]["shown"]), ("4.2 / 5", "80%"))
        self.assertEqual((e["met"], e["judged"], e["not_judged"]), (8, 9, 0))
        self.assertEqual(e["collected"], {"photographers": 5, "critiques": 6, "ratings": 5, "reviews": 5, "surveys": 5})

    def test_small_samples_are_not_judged(self):
        from . import evaluation
        UsabilitySurvey.objects.exclude(user=self.photographers[0]).delete()
        m = self.metrics(evaluation.summary("all"))
        self.assertEqual((m["System Usability Scale"]["n"], m["System Usability Scale"]["status"]), (1, "few"))
        UsabilitySurvey.objects.all().delete()
        self.assertEqual(self.metrics(evaluation.summary("all"))["Satisfaction"]["status"], "none")

    def test_report_page(self):
        page = self.client.get(reverse("evaluation"))
        self.assertContains(page, "8 of 9</strong> targets met")
        self.assertContains(page, "✗ Not met", count=1)
        self.assertContains(page, "Brooke, 1996")
        self.assertContains(page, reverse("evaluation_export", args=["surveys"]) + "?period=all")
        self.assertContains(self.client.get(reverse("monitoring")), reverse("evaluation"))

    def test_csv_exports_use_codes_and_neutralise_formulas(self):
        import csv as csv_module
        for dataset, columns in [("critiques", 14), ("ratings", 6), ("surveys", 16), ("reviews", 10)]:
            with self.subTest(dataset=dataset):
                response = self.client.get(reverse("evaluation_export", args=[dataset]))
                self.assertEqual(response["Content-Type"], "text/csv; charset=utf-8")
                self.assertIn(f'filename="lens-mentor-{dataset}-all-', response["Content-Disposition"])
                text = response.content.decode("utf-8-sig")
                rows = list(csv_module.reader(StringIO(text)))
                self.assertTrue(all(len(row) == columns for row in rows))
                self.assertNotIn("p0", text)  # usernames never appear
        ratings = self.client.get(reverse("evaluation_export", args=["ratings"])).content.decode("utf-8-sig")
        self.assertIn(f"P{self.photographers[0].pk}", ratings)
        self.assertIn("'=HYPERLINK", ratings)
        surveys = list(csv_module.reader(StringIO(self.client.get(reverse("evaluation_export", args=["surveys"])).content.decode("utf-8-sig"))))
        self.assertEqual(surveys[1][12:15], ["75.0", "Good", "5"])
        self.assertEqual(self.client.get(reverse("evaluation_export", args=["passwords"])).status_code, 404)

    def test_staff_only(self):
        self.client.force_login(self.photographers[0])
        self.assertEqual(self.client.get(reverse("evaluation")).status_code, 403)
        self.assertEqual(self.client.get(reverse("evaluation_export", args=["critiques"])).status_code, 403)
