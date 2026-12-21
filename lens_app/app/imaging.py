"""Open any supported photograph, check it, and prepare the files the website shows.

Supported uploads
- Ordinary images, read with Pillow: JPEG, PNG, WebP, and HEIC/HEIF (iPhone photos, via pillow-heif).
- Camera RAW files, read with LibRaw through rawpy: Sony ARW, Canon CR2/CR3, Nikon NEF, Fujifilm RAF,
  Adobe DNG, Olympus ORF, and Panasonic RW2.

For every upload we keep the original file untouched and create two JPEG copies:
- display: up to 3840 pixels on the long edge, for the photo page (browsers cannot show RAW or most HEIC files);
- thumbnail: up to 800 pixels, for the gallery.
We also read the camera settings once, so pages and the AI critique can use them without reopening the file.

Validation and processing are the same step. If a file passes, it has already been fully decoded.
"""
from dataclasses import dataclass, field
from datetime import datetime
from io import BytesIO
from pathlib import Path

import pillow_heif
import rawpy
from PIL import ExifTags, Image, ImageOps

pillow_heif.register_heif_opener()  # lets Image.open() read .heic and .heif files

MAX_UPLOAD_MIB = 200  # the largest common uncompressed RAW files are 100 to 200 MiB
MAX_UPLOAD_BYTES = MAX_UPLOAD_MIB * 1024 * 1024
MAX_MEGAPIXELS = 120  # covers 61 MP full-frame and 100 MP medium-format cameras
MAX_PIXELS = MAX_MEGAPIXELS * 1_000_000
DISPLAY_SIZE = 3840
THUMBNAIL_SIZE = 800

# Pillow warns above MAX_IMAGE_PIXELS and refuses above twice that. We check the limit ourselves first.
Image.MAX_IMAGE_PIXELS = MAX_PIXELS

# Pillow format name -> (label shown to people, accepted filename extensions)
PILLOW_FORMATS = {
    "JPEG": ("JPEG", {".jpg", ".jpeg"}),
    "PNG": ("PNG", {".png"}),
    "WEBP": ("WebP", {".webp"}),
    "HEIF": ("HEIC", {".heic", ".heif"}),
}
RAW_FORMATS = {
    ".arw": "Sony RAW (ARW)",
    ".cr2": "Canon RAW (CR2)",
    ".cr3": "Canon RAW (CR3)",
    ".nef": "Nikon RAW (NEF)",
    ".raf": "Fujifilm RAW (RAF)",
    ".dng": "Adobe DNG",
    ".orf": "Olympus RAW (ORF)",
    ".rw2": "Panasonic RAW (RW2)",
}
PILLOW_EXTENSIONS = {ext for _, extensions in PILLOW_FORMATS.values() for ext in extensions}
ACCEPTED_EXTENSIONS = sorted(PILLOW_EXTENSIONS | set(RAW_FORMATS))
# Files a browser can display directly. Everything else is shown through the display copy.
WEB_VIEWABLE_EXTENSIONS = {".jpg", ".jpeg", ".png", ".webp"}
FORMATS_SENTENCE = "JPEG, PNG, HEIC, WebP, or a camera RAW file (ARW, CR2, CR3, NEF, RAF, DNG, ORF, RW2)"


class ImageRejected(Exception):
    """The upload cannot be used. The message is written for the photographer."""


@dataclass
class ProcessedPhoto:
    format_label: str
    width: int  # after applying the camera's rotation
    height: int
    camera: dict = field(default_factory=dict)
    display: bytes = b""
    thumbnail: bytes = b""


def process(file, filename):
    """Validate an uploaded or stored photo and build its display copy, thumbnail, and camera details."""
    extension = Path(filename).suffix.lower()
    if extension in RAW_FORMATS:
        image, camera = _open_raw(file, extension)
        label = RAW_FORMATS[extension]
    elif extension in PILLOW_EXTENSIONS:
        image, camera, label = _open_with_pillow(file, extension)
    else:
        raise ImageRejected(f"Choose a {FORMATS_SENTENCE}.")
    display, thumbnail = _renditions(image)
    return ProcessedPhoto(label, image.width, image.height, camera, display, thumbnail)


def _open_with_pillow(file, extension):
    file.seek(0)
    try:
        image = Image.open(file, formats=list(PILLOW_FORMATS))
        label, extensions = PILLOW_FORMATS[image.format]
        if extension not in extensions:
            raise ImageRejected(f"This file is really a {label} image. Rename it with a matching extension.")
        if image.width * image.height > MAX_PIXELS:
            raise ImageRejected(f"Choose a photograph of {MAX_MEGAPIXELS} megapixels or less.")
        if getattr(image, "n_frames", 1) > 1 and image.format != "HEIF":
            raise ImageRejected("Choose a still photograph, not an animation.")
        exif = image.getexif()
        image.load()  # decode every pixel now, so a damaged file fails here rather than later
        image = ImageOps.exif_transpose(image)  # turn sideways phone photos upright
    except ImageRejected:
        raise
    except (OSError, ValueError, SyntaxError, Image.DecompressionBombError) as error:
        raise ImageRejected(f"We couldn’t read this file. Choose a {FORMATS_SENTENCE}.") from error
    return image, camera_from_exif(exif), label


def _open_raw(file, extension):
    path = getattr(file, "temporary_file_path", None)  # large uploads already sit in a temporary file
    file.seek(0)
    try:
        with rawpy.imread(path() if path else file) as raw:
            sizes = raw.sizes
            if sizes.raw_width * sizes.raw_height > MAX_PIXELS:
                raise ImageRejected(f"Choose a photograph of {MAX_MEGAPIXELS} megapixels or less.")
            camera = _camera_from_raw(raw)
            # Demosaic with the camera's own white balance. For very large sensors, half-size output is
            # still bigger than the display copy and is about four times faster.
            half = max(sizes.width, sizes.height) // 2 >= DISPLAY_SIZE
            pixels = raw.postprocess(use_camera_wb=True, output_bps=8, half_size=half)
    except ImageRejected:
        raise
    except (rawpy.LibRawError, OSError, ValueError, MemoryError) as error:
        raise ImageRejected(
            f"We couldn’t read this as a camera RAW file. Check that it is a real {extension.upper()[1:]} file."
        ) from error
    return Image.fromarray(pixels), camera  # LibRaw has already applied the camera's rotation


def _renditions(image):
    """Return (display JPEG bytes, thumbnail JPEG bytes)."""
    if image.mode in ("RGBA", "LA", "PA") or (image.mode == "P" and "transparency" in image.info):
        rgba = image.convert("RGBA")
        image = Image.new("RGB", rgba.size, "white")  # JPEG has no transparency, so use white, not black
        image.paste(rgba, mask=rgba.getchannel("A"))
    elif image.mode != "RGB":
        image = image.convert("RGB")
    display = image.copy()
    display.thumbnail((DISPLAY_SIZE, DISPLAY_SIZE), Image.Resampling.LANCZOS)
    thumbnail = display.copy()
    thumbnail.thumbnail((THUMBNAIL_SIZE, THUMBNAIL_SIZE), Image.Resampling.LANCZOS)
    # Saved without metadata, so copies never carry a GPS location.
    return _jpeg(display, quality=88), _jpeg(thumbnail, quality=82)


def _jpeg(image, quality):
    buffer = BytesIO()
    image.save(buffer, "JPEG", quality=quality, optimize=True, progressive=True)
    return buffer.getvalue()


# --- Camera settings -------------------------------------------------------------------------------
# Stored as plain JSON: make, model, lens, focal_length, focal_length_35mm, aperture, shutter (seconds),
# iso, taken_at. Missing values are left out. Location data is never read.

EXIF_TAGS = {
    "make": 0x010F, "model": 0x0110,
    "shutter": 0x829A, "aperture": 0x829D, "iso": 0x8827, "taken_at": 0x9003,
    "focal_length": 0x920A, "focal_length_35mm": 0xA405, "lens": 0xA434,
}


def _text(value):
    if isinstance(value, bytes):
        value = value.decode("utf-8", "ignore")
    return str(value).strip("\x00 ").strip() if value is not None else ""


def _positive(value, digits=4):
    if isinstance(value, tuple):
        value = value[0] if value else None
    try:
        number = float(value)
    except (TypeError, ValueError, ZeroDivisionError):
        return None
    return round(number, digits) if number > 0 else None


def _exif_date(text):
    try:
        return datetime.strptime(_text(text)[:19], "%Y:%m:%d %H:%M:%S").isoformat()
    except ValueError:
        return None


def _clean(camera):
    return {key: value for key, value in camera.items() if value not in (None, "")}


def camera_from_exif(exif):
    details = exif.get_ifd(ExifTags.IFD.Exif)
    tag = EXIF_TAGS
    return _clean({
        "make": _text(exif.get(tag["make"])),
        "model": _text(exif.get(tag["model"])),
        "lens": _text(details.get(tag["lens"])),
        "focal_length": _positive(details.get(tag["focal_length"]), 1),
        "focal_length_35mm": _positive(details.get(tag["focal_length_35mm"]), 0),
        "aperture": _positive(details.get(tag["aperture"]), 1),
        "shutter": _positive(details.get(tag["shutter"]), 6),
        "iso": _positive(details.get(tag["iso"]), 0),
        "taken_at": _exif_date(details.get(tag["taken_at"])),
    })


def _camera_from_raw(raw):
    other, lens = raw.other, raw.lens
    camera = {
        "lens": _text(lens.model),
        "focal_length": _positive(other.focal_length, 1),
        "aperture": _positive(other.aperture, 1),
        "shutter": _positive(other.shutter_speed, 6),
        "iso": _positive(other.iso_speed, 0),
        "taken_at": other.timestamp.isoformat() if getattr(other, "timestamp", None) else None,
    }
    # LibRaw does not expose the camera name directly, but the small preview JPEG inside the RAW file does.
    try:
        preview = raw.extract_thumb()
        if preview.format == rawpy.ThumbFormat.JPEG:
            with Image.open(BytesIO(preview.data)) as thumb:
                exif = thumb.getexif()
                camera["make"] = _text(exif.get(EXIF_TAGS["make"]))
                camera["model"] = _text(exif.get(EXIF_TAGS["model"]))
    except (rawpy.LibRawError, OSError, ValueError):
        pass
    return _clean(camera)
