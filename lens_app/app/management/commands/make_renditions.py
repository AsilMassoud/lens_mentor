from django.core.management.base import BaseCommand

from app.imaging import ImageRejected
from app.models import Photo


class Command(BaseCommand):
    help = "Create the display copy, thumbnail, and stored details for photos that are missing them."

    def add_arguments(self, parser):
        parser.add_argument("--all", action="store_true", help="Rebuild every photo, not only incomplete ones.")

    def handle(self, *args, **options):
        photos = Photo.objects.all() if options["all"] else Photo.objects.filter(display="")
        made = failed = 0
        for photo in photos.iterator():
            try:
                photo.make_renditions()
            except (ImageRejected, OSError) as error:
                failed += 1
                self.stderr.write(f"Photo {photo.pk} ({photo.original_name}): {error}")
            else:
                made += 1
        self.stdout.write(self.style.SUCCESS(f"Processed {made} photo(s)."))
        if failed:
            self.stdout.write(self.style.WARNING(f"{failed} photo(s) failed and keep their previous files."))
