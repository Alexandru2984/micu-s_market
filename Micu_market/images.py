"""Image upload validation and sanitisation helpers.

Every user supplied image goes through two steps:

1. :func:`validate_uploaded_image` (form layer) – size, extension, real
   decoded format, extension/format consistency and pixel-count limits.
2. :func:`sanitize_image_upload` (model layer, only for new uploads) – the image
   is *always* decoded and re-encoded with Pillow. This applies the EXIF
   orientation and then drops every metadata block (EXIF incl. GPS position,
   camera serial numbers, XMP, ICC, comments) and anything appended to the file,
   so what we store and serve is a clean bitmap in an allowed format.
"""

import logging
import posixpath
from io import BytesIO

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.files.base import ContentFile
from django.db import transaction
from PIL import Image as PilImage
from PIL import ImageOps

logger = logging.getLogger(__name__)

ALLOWED_IMAGE_FORMATS = {"JPEG", "PNG", "WEBP"}
FORMAT_EXTENSIONS = {
    "JPEG": {"jpg", "jpeg"},
    "PNG": {"png"},
    "WEBP": {"webp"},
    "GIF": {"gif"},
}
DEFAULT_MAX_UPLOAD_BYTES = 5 * 1024 * 1024
INVALID_IMAGE_MESSAGE = "Fişierul nu este o imagine validă."


def _extension(name):
    name = name or ""
    return name.rsplit(".", 1)[-1].lower() if "." in name else ""


def validate_uploaded_image(
    uploaded_file,
    *,
    max_bytes=DEFAULT_MAX_UPLOAD_BYTES,
    allowed_formats=ALLOWED_IMAGE_FORMATS,
):
    """Validate an uploaded image. Raises ``ValidationError`` on any problem."""
    if uploaded_file.size > max_bytes:
        raise ValidationError(f"Imaginea nu poate fi mai mare de {max_bytes // (1024 * 1024)}MB.")

    allowed_extensions = set()
    for image_format in allowed_formats:
        allowed_extensions |= FORMAT_EXTENSIONS.get(image_format, set())
    ext = _extension(uploaded_file.name)
    if ext not in allowed_extensions:
        pretty = ", ".join(sorted(fmt for fmt in allowed_formats))
        raise ValidationError(f"Doar fişierele {pretty} sunt acceptate.")

    max_pixels = getattr(settings, "PILLOW_MAX_IMAGE_PIXELS", 25_000_000)
    try:
        uploaded_file.seek(0)
        with PilImage.open(uploaded_file, formats=sorted(allowed_formats)) as image:
            image_format = (image.format or "").upper()
            width, height = image.size
            if width < 1 or height < 1 or width * height > max_pixels:
                raise ValidationError("Rezoluţia imaginii este prea mare.")
            image.verify()
        uploaded_file.seek(0)
        with PilImage.open(uploaded_file, formats=sorted(allowed_formats)) as image:
            image.load()
    except ValidationError:
        raise
    except Exception as exc:
        raise ValidationError(INVALID_IMAGE_MESSAGE) from exc
    finally:
        uploaded_file.seek(0)

    if image_format not in allowed_formats:
        raise ValidationError(INVALID_IMAGE_MESSAGE)
    if ext not in FORMAT_EXTENSIONS.get(image_format, set()):
        raise ValidationError("Extensia fişierului nu corespunde conţinutului imaginii.")
    if width < 1 or height < 1 or width * height > max_pixels:
        raise ValidationError("Rezoluţia imaginii este prea mare.")
    return uploaded_file


def is_new_upload(field_file):
    """True when the FieldFile holds a freshly uploaded, not yet stored file."""
    return bool(field_file) and not getattr(field_file, "_committed", True)


def sanitize_image_upload(uploaded_file, max_size, quality=85):
    """Return a clean bitmap before a raw upload can reach public storage.

    Decoding/encoding failures reject the upload. Storage failures are left to
    Django's normal file-save path, without deleting a previous valid image.
    """
    validate_uploaded_image(uploaded_file)
    try:
        uploaded_file.seek(0)
        with PilImage.open(uploaded_file, formats=sorted(ALLOWED_IMAGE_FORMATS)) as opened:
            output_format = _normalise_output_format(opened.format)
            image = ImageOps.exif_transpose(opened)
            image.load()
        image.thumbnail(max_size, PilImage.Resampling.LANCZOS)
        image = _prepare_image_for_format(image, output_format).copy()
        image.info = {}
        output = BytesIO()
        options = {"optimize": True}
        if output_format in {"JPEG", "WEBP"}:
            options["quality"] = quality
        if output_format == "JPEG":
            options["progressive"] = True
        image.save(output, format=output_format, **options)
        basename = posixpath.basename(uploaded_file.name.replace("\\", "/"))
        return ContentFile(output.getvalue(), name=_name_for_format(basename, output_format))
    except Exception as exc:
        raise ValidationError(INVALID_IMAGE_MESSAGE) from exc
    finally:
        uploaded_file.seek(0)


def delete_stored_file(storage, name):
    """Delete a stored file once the surrounding transaction commits."""
    if not name:
        return

    def _delete():
        try:
            storage.delete(name)
        except Exception:
            logger.exception("stored_file_delete_failed", extra={"file_name": name})

    transaction.on_commit(_delete)


def _name_for_format(name, output_format):
    if _extension(name) in FORMAT_EXTENSIONS.get(output_format, set()):
        return name
    root, _ = posixpath.splitext(name)
    return f"{root}.{'jpg' if output_format == 'JPEG' else output_format.lower()}"


def _normalise_output_format(image_format):
    image_format = (image_format or "JPEG").upper()
    if image_format == "JPG":
        return "JPEG"
    if image_format in ALLOWED_IMAGE_FORMATS:
        return image_format
    return "JPEG"


def _prepare_image_for_format(image, output_format):
    if output_format == "PNG":
        if image.mode == "P" and "transparency" in image.info:
            return image.convert("RGBA")
        if image.mode not in {"RGB", "RGBA", "L", "LA", "P"}:
            return image.convert("RGBA")
        return image

    if output_format == "WEBP":
        if image.mode in {"RGB", "RGBA"}:
            return image
        has_alpha = image.mode in {"LA", "PA"} or (image.mode == "P" and "transparency" in image.info)
        return image.convert("RGBA" if has_alpha else "RGB")

    # JPEG
    if image.mode in {"RGB", "L"}:
        return image

    if image.mode in {"RGBA", "LA"} or (image.mode == "P" and "transparency" in image.info):
        rgba = image.convert("RGBA")
        background = PilImage.new("RGB", rgba.size, (255, 255, 255))
        background.paste(rgba, mask=rgba.getchannel("A"))
        return background

    return image.convert("RGB")
