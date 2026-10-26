import tempfile
from io import BytesIO

from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.core.files.storage import default_storage
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings
from PIL import Image as PilImage

from accounts.models import UserProfile
from categories.models import Category
from listings.models import Listing, ListingImage
from Micu_market.images import validate_uploaded_image

User = get_user_model()

GPS_IFD = 0x8825
ORIENTATION = 0x0112


def _jpeg_with_exif(size=(120, 80), orientation=None):
    image = PilImage.new("RGB", size, (200, 30, 30))
    exif = PilImage.Exif()
    exif[0x010F] = "SpyCam"  # Make
    exif[0x0131] = "secret-software"  # Software
    exif.get_ifd(GPS_IFD)[2] = (44.0, 26.0, 10.0)  # GPSLatitude
    if orientation:
        exif[ORIENTATION] = orientation
    buffer = BytesIO()
    image.save(buffer, format="JPEG", exif=exif.tobytes())
    return buffer.getvalue()


def _image_bytes(fmt, size=(50, 50), mode="RGB"):
    buffer = BytesIO()
    PilImage.new(mode, size).save(buffer, format=fmt)
    return buffer.getvalue()


class ValidateUploadedImageTests(TestCase):
    def test_accepts_matching_jpeg(self):
        upload = SimpleUploadedFile("ok.jpg", _image_bytes("JPEG"), content_type="image/jpeg")
        self.assertIs(validate_uploaded_image(upload), upload)

    def test_rejects_disallowed_real_format_renamed_to_jpg(self):
        for fmt in ("BMP", "GIF", "TIFF"):
            upload = SimpleUploadedFile("renamed.jpg", _image_bytes(fmt), content_type="image/jpeg")
            with self.subTest(fmt=fmt), self.assertRaises(ValidationError):
                validate_uploaded_image(upload)

    def test_rejects_extension_format_mismatch(self):
        upload = SimpleUploadedFile("photo.png", _image_bytes("JPEG"), content_type="image/png")
        with self.assertRaises(ValidationError):
            validate_uploaded_image(upload)

    def test_rejects_non_image(self):
        upload = SimpleUploadedFile("shell.jpg", b"<?php system($_GET['c']); ?>", content_type="image/jpeg")
        with self.assertRaises(ValidationError):
            validate_uploaded_image(upload)

    @override_settings(PILLOW_MAX_IMAGE_PIXELS=100)
    def test_rejects_too_many_pixels(self):
        upload = SimpleUploadedFile("big.png", _image_bytes("PNG", size=(20, 20)), content_type="image/png")
        with self.assertRaises(ValidationError):
            validate_uploaded_image(upload)


class ImageSanitisationTests(TestCase):
    def setUp(self):
        self._media = tempfile.TemporaryDirectory()
        self._override = override_settings(MEDIA_ROOT=self._media.name)
        self._override.enable()
        self.user = User.objects.create_user(username="img", email="img@example.com", password="x-Pass-123!")
        category = Category.objects.create(name="Img", slug="img", is_active=True)
        self.listing = Listing.objects.create(
            title="Imagini", description="d", price=10, owner=self.user, category=category, city="Iasi"
        )

    def tearDown(self):
        self._override.disable()
        self._media.cleanup()

    def _stored(self, field_file):
        with default_storage.open(field_file.name, "rb") as fh:
            image = PilImage.open(fh)
            image.load()
            return image

    def test_small_listing_image_is_reencoded_without_exif(self):
        upload = SimpleUploadedFile("small.jpg", _jpeg_with_exif(), content_type="image/jpeg")
        listing_image = ListingImage.objects.create(listing=self.listing, image=upload)

        stored = self._stored(listing_image.image)
        self.assertEqual(stored.format, "JPEG")
        self.assertEqual(len(stored.getexif()), 0)
        self.assertNotIn("exif", stored.info)

    def test_exif_orientation_is_applied_before_stripping(self):
        # Orientation 6 = rotate 90° clockwise to display correctly.
        upload = SimpleUploadedFile("rot.jpg", _jpeg_with_exif(size=(120, 80), orientation=6))
        listing_image = ListingImage.objects.create(listing=self.listing, image=upload)

        stored = self._stored(listing_image.image)
        self.assertEqual(stored.size, (80, 120))

    def test_resave_does_not_reencode_again(self):
        upload = SimpleUploadedFile("once.jpg", _jpeg_with_exif(), content_type="image/jpeg")
        listing_image = ListingImage.objects.create(listing=self.listing, image=upload)
        with default_storage.open(listing_image.image.name, "rb") as fh:
            before = fh.read()

        listing_image.alt_text = "changed"
        listing_image.save()

        with default_storage.open(listing_image.image.name, "rb") as fh:
            self.assertEqual(fh.read(), before)

    def test_deleting_listing_removes_image_files(self):
        upload = SimpleUploadedFile("gone.jpg", _jpeg_with_exif(), content_type="image/jpeg")
        listing_image = ListingImage.objects.create(listing=self.listing, image=upload)
        name = listing_image.image.name
        self.assertTrue(default_storage.exists(name))

        with self.captureOnCommitCallbacks(execute=True):
            self.listing.delete()

        self.assertFalse(default_storage.exists(name))

    def test_replacing_avatar_removes_previous_file(self):
        profile, _ = UserProfile.objects.get_or_create(user=self.user)
        profile.avatar = SimpleUploadedFile("a1.jpg", _jpeg_with_exif(), content_type="image/jpeg")
        profile.save()
        first_name = profile.avatar.name
        self.assertTrue(default_storage.exists(first_name))
        self.assertEqual(len(self._stored(profile.avatar).getexif()), 0)

        with self.captureOnCommitCallbacks(execute=True):
            profile.avatar = SimpleUploadedFile("a2.jpg", _jpeg_with_exif(), content_type="image/jpeg")
            profile.save()

        self.assertNotEqual(profile.avatar.name, first_name)
        self.assertFalse(default_storage.exists(first_name))
        self.assertTrue(default_storage.exists(profile.avatar.name))

    def test_statistics_save_keeps_avatar(self):
        profile, _ = UserProfile.objects.get_or_create(user=self.user)
        profile.avatar = SimpleUploadedFile("keep.jpg", _jpeg_with_exif(), content_type="image/jpeg")
        profile.save()
        name = profile.avatar.name

        with self.captureOnCommitCallbacks(execute=True):
            profile.update_statistics()

        self.assertTrue(default_storage.exists(name))
