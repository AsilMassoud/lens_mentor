"""Turn the camera settings stored on a Photo (see imaging.py) into rows for the photo page."""
from datetime import datetime


def _number(value):
    return f"{value:g}"


def shutter_text(seconds):
    if seconds >= 1:
        return f"{_number(round(seconds, 1))} s"
    return f"1/{round(1 / seconds)} s"


def camera_rows(camera):
    """Return (label, value) pairs for the settings that exist, in a photographer's reading order."""
    rows = []
    make, model = camera.get("make", ""), camera.get("model", "")
    # Many cameras repeat the brand in the model ("Canon" + "Canon EOS R6").
    name = model if make and model.lower().startswith(make.lower()) else f"{make} {model}".strip()
    if name:
        rows.append(("Camera", name))
    if lens := camera.get("lens"):
        rows.append(("Lens", lens))
    if focal := camera.get("focal_length"):
        text = f"{_number(focal)} mm"
        equivalent = camera.get("focal_length_35mm")
        if equivalent and round(equivalent) != round(focal):
            text += f" ({_number(equivalent)} mm equivalent)"
        rows.append(("Focal length", text))
    if aperture := camera.get("aperture"):
        rows.append(("Aperture", f"f/{_number(aperture)}"))
    if shutter := camera.get("shutter"):
        rows.append(("Shutter speed", shutter_text(shutter)))
    if iso := camera.get("iso"):
        rows.append(("ISO", _number(iso)))
    if taken := camera.get("taken_at"):
        try:
            moment = datetime.fromisoformat(taken)
            # "%-d" (day without a leading zero) only works on macOS and Linux, so build the day by hand.
            rows.append(("Taken", f"{moment.day} {moment.strftime('%B %Y, %H:%M')}"))
        except ValueError:
            pass
    return rows
