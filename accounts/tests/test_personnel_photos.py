"""Personnel photographs: cropped on the way in, shown on the way out.

An admin picks a picture in two places — the Personnel builder and the inline
editor nested inside a PERSONNEL page section. Both have to offer the crop, both
have to survive a browser that cannot perform it, and the public home page has to
show the resulting photo rather than the text a failed image leaves behind.
"""

import re
from io import BytesIO

from django.core.files.base import ContentFile
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import SimpleTestCase, TestCase
from django.urls import reverse
from PIL import Image

from accounts.image_processing import (
    MAX_EDGE,
    NOT_AN_IMAGE_MESSAGE,
    TOO_LARGE_MESSAGE,
    prepare_portrait,
)
from accounts.models import Profile
from details.models import Personnel

from . import factories


def photo_bytes(size=(2400, 1800), fmt="JPEG", color=(20, 90, 40)):
    buffer = BytesIO()
    Image.new("RGB", size, color).save(buffer, format=fmt)
    return buffer.getvalue()


def uploaded_photo(name="ana-cruz.jpg", size=(2400, 1800)):
    return SimpleUploadedFile(name, photo_bytes(size), content_type="image/jpeg")


def stored_image(field_file):
    """The ``(size, format)`` of whatever a stored photo actually contains."""
    field_file.open("rb")
    try:
        with Image.open(BytesIO(field_file.read())) as image:
            return image.size, image.format
    finally:
        field_file.close()


def photo_tag(response):
    """The ``<input type="file" name="photo">`` tag a page renders."""
    match = re.search(r'<input[^>]*name="photo"[^>]*>', response.content.decode())
    return match.group(0) if match else ""


class PreparePortraitTests(SimpleTestCase):
    """The guarantee that holds whether or not the browser cropper ran."""

    def test_a_camera_frame_comes_back_as_a_small_jpeg(self):
        prepared, error = prepare_portrait(uploaded_photo(size=(4000, 3000)))

        self.assertEqual(error, "")
        self.assertEqual(prepared.name, "ana-cruz.jpg")
        self.assertEqual(Image.open(BytesIO(prepared.read())).size, (MAX_EDGE, 600))
        self.assertLess(prepared.size, 60_000)

    def test_the_extension_follows_the_bytes_not_the_filename(self):
        prepared, _ = prepare_portrait(
            SimpleUploadedFile("logo.PNG", photo_bytes((200, 120), "PNG"), "image/png")
        )

        self.assertEqual(prepared.name, "logo.jpg")
        self.assertEqual(Image.open(BytesIO(prepared.read())).format, "JPEG")

    def test_a_sideways_phone_photo_is_stored_the_right_way_up(self):
        image = Image.new("RGB", (200, 100), (10, 10, 10))
        exif = image.getexif()
        exif[0x0112] = 6  # rotate 90° clockwise to display
        buffer = BytesIO()
        image.save(buffer, format="JPEG", exif=exif)

        prepared, _ = prepare_portrait(
            SimpleUploadedFile("sideways.jpg", buffer.getvalue(), "image/jpeg")
        )

        self.assertEqual(Image.open(BytesIO(prepared.read())).size, (100, 200))

    def test_transparency_is_flattened_onto_white_not_black(self):
        buffer = BytesIO()
        Image.new("RGBA", (80, 80), (0, 0, 0, 0)).save(buffer, format="PNG")

        prepared, _ = prepare_portrait(
            SimpleUploadedFile("cut-out.png", buffer.getvalue(), "image/png")
        )

        with Image.open(BytesIO(prepared.read())) as stored:
            self.assertEqual(stored.convert("RGB").getpixel((5, 5)), (255, 255, 255))

    def test_a_small_photo_is_not_upscaled(self):
        prepared, _ = prepare_portrait(uploaded_photo(size=(160, 160)))

        self.assertEqual(Image.open(BytesIO(prepared.read())).size, (160, 160))

    def test_a_file_that_is_not_an_image_is_rejected_with_words_the_admin_can_use(self):
        prepared, error = prepare_portrait(
            SimpleUploadedFile("roster.jpg", b"name,position\nAna,Director", "image/jpeg")
        )

        self.assertIsNone(prepared)
        self.assertEqual(error, NOT_AN_IMAGE_MESSAGE)

    def test_no_file_at_all_is_not_an_error_the_view_has_to_report(self):
        self.assertEqual(prepare_portrait(None), (None, ""))

    def test_an_image_bomb_is_refused_with_its_own_message(self):
        from unittest.mock import patch

        from PIL import Image as PillowImage

        with patch.object(
            PillowImage, "open",
            side_effect=PillowImage.DecompressionBombError("image is decompression bomb"),
        ):
            prepared, error = prepare_portrait(uploaded_photo())

        self.assertIsNone(prepared)
        self.assertEqual(error, TOO_LARGE_MESSAGE)


class CropperWiringTests(TestCase):
    """Both photo fields carry the cropper, and its assets arrive with them."""

    @classmethod
    def setUpTestData(cls):
        cls.admin, cls.client_admin = factories.admin("crop_admin")

    def test_the_personnel_builder_offers_the_crop(self):
        response = self.client_admin.get(reverse("personnel_create"))

        self.assertContains(response, "data-nx-crop")
        self.assertContains(response, 'data-nx-crop-shape="circle"')
        self.assertContains(response, "js/nexus-image-cropper.js")
        self.assertContains(response, "css/nexus-cropper.css")
        # A new person has no photo yet, so the field is the one thing required.
        self.assertContains(response, 'name="photo" id="personnel-photo" accept="image/*"')

    def test_the_personnel_editor_offers_the_crop_and_shows_the_stored_photo(self):
        person = Personnel.objects.create(name="Ana Cruz", position="Director")
        person.photo.save("ana.jpg", ContentFile(photo_bytes((300, 300))), save=True)

        response = self.client_admin.get(reverse("personnel_edit", args=[person.id]))

        self.assertContains(response, "data-nx-crop")
        self.assertContains(response, "Current photo")
        self.assertContains(response, person.photo.url)
        # Replacing a photo is optional, so the browser must not demand a file.
        self.assertNotIn("required", photo_tag(response))

    def test_the_builder_demands_a_photo_because_a_new_person_has_none(self):
        response = self.client_admin.get(reverse("personnel_create"))

        self.assertIn("required", photo_tag(response))

    def test_the_inline_section_editor_offers_the_crop_on_both_its_forms(self):
        from details.models import PageSection

        person = Personnel.objects.create(name="Ben Reyes", position="Staff", photo="")
        section = PageSection.objects.get(page__slug="home", layout=PageSection.Layout.PERSONNEL)

        response = self.client_admin.get(reverse("page_content_edit", args=["home"]))
        content = response.content.decode()

        self.assertIn("js/nexus-image-cropper.js", content)
        # One field in the "Add Person" form, one per existing person's editor.
        self.assertIn(f'id="personnel-photo-new-{section.id}"', content)
        self.assertIn(f'id="personnel-photo-{person.id}-{section.id}"', content)
        self.assertEqual(content.count("data-nx-crop-field"), 2)

    def test_the_public_home_page_does_not_load_the_admin_cropper(self):
        response = self.client.get(reverse("details_page"))

        self.assertNotContains(response, "nexus-image-cropper.js")


class PersonnelPhotoUploadTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.admin, cls.client_admin = factories.admin("photo_admin")

    def _payload(self, upload, **extra):
        payload = {
            "name": "Carla Lim",
            "position": "Coordinator",
            "email": "carla@example.com",
            "photo": upload,
        }
        payload.update(extra)
        return payload

    def test_the_builder_stores_the_normalized_photo(self):
        response = self.client_admin.post(
            reverse("personnel_create"), self._payload(uploaded_photo(size=(3000, 2000))), follow=True
        )

        self.assertContains(response, "added successfully")
        person = Personnel.objects.get(name="Carla Lim")
        self.assertTrue(person.photo.name.endswith(".jpg"))
        size, fmt = stored_image(person.photo)
        self.assertEqual(fmt, "JPEG")
        self.assertEqual(max(size), MAX_EDGE)

    def test_the_builder_rejects_a_file_that_is_not_a_photo(self):
        response = self.client_admin.post(
            reverse("personnel_create"),
            self._payload(SimpleUploadedFile("scan.jpg", b"not a photo", "image/jpeg")),
            follow=True,
        )

        self.assertContains(response, NOT_AN_IMAGE_MESSAGE)
        self.assertFalse(Personnel.objects.filter(name="Carla Lim").exists())

    def test_a_rejected_replacement_leaves_the_stored_photo_alone(self):
        person = Personnel.objects.create(name="Dan Ocampo", position="Staff")
        person.photo.save("dan.jpg", ContentFile(photo_bytes((200, 200))), save=True)
        stored_before = person.photo.name

        response = self.client_admin.post(
            reverse("personnel_edit", args=[person.id]),
            self._payload(SimpleUploadedFile("broken.jpg", b"nope", "image/jpeg"), name="Dan Ocampo"),
            follow=True,
        )

        self.assertContains(response, NOT_AN_IMAGE_MESSAGE)
        person.refresh_from_db()
        self.assertEqual(person.photo.name, stored_before)

    def test_the_inline_editor_stores_a_cropped_upload_too(self):
        self.client_admin.post(
            reverse("home_inline_personnel_create"),
            self._payload(uploaded_photo(size=(1600, 1200))),
            follow=True,
        )

        person = Personnel.objects.get(name="Carla Lim")
        self.assertEqual(stored_image(person.photo)[1], "JPEG")

    def test_the_inline_editor_reports_a_file_that_is_not_a_photo(self):
        response = self.client_admin.post(
            reverse("home_inline_personnel_create"),
            self._payload(SimpleUploadedFile("x.jpg", b"nope", "image/jpeg")),
            follow=True,
        )

        self.assertContains(response, NOT_AN_IMAGE_MESSAGE)
        self.assertFalse(Personnel.objects.exists())


class HomePagePhotoRenderingTests(TestCase):
    """The card shows a face, and never a name printed where the face belongs."""

    def section(self):
        """The home page's Extension Personnel section, and nothing after it."""
        response = self.client.get(reverse("details_page"))
        self.assertEqual(response.status_code, 200)
        html = response.content.decode()
        start = html.index('id="personnel"')
        return html[start:html.index("</section>", start)]

    def test_a_stored_photo_is_rendered_as_an_image_with_no_alt_text_to_leak(self):
        person = Personnel.objects.create(name="Maria Santos", position="Director")
        person.photo.save("maria.jpg", ContentFile(photo_bytes((400, 400))), save=True)

        html = self.section()

        self.assertIn(f'<img src="{person.photo.url}" alt=""', html)
        self.assertIn('class="nx-photo', html)
        self.assertIn("nx-photo__fallback", html)
        self.assertIn("onerror=", html)
        # The name is the card's heading, so it appears once, not as alt text.
        self.assertEqual(html.count("Maria Santos"), 1)

    def test_a_person_without_a_photo_shows_the_avatar_not_a_broken_image(self):
        Personnel.objects.all().delete()
        Personnel.objects.create(name="Jose Rizal", position="Staff", photo="")

        html = self.section()

        self.assertIn('data-state="missing"', html)
        self.assertNotIn("<img", html)
        self.assertIn("J", html)  # the initial in the fallback avatar
