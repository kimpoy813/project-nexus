"""The route that streams uploaded files a browser cannot fetch itself.

A private Vercel Blob store refuses an anonymous request, so ``MEDIA_URL`` stays
``/media/`` in that configuration and this view signs the read on the way out
(see ``conf/media_views.py``). The URL is the only untrusted input, so most of
what is worth pinning down here is that it cannot be used to reach anything
outside the media prefix.
"""

import importlib

from django.core.files.base import ContentFile
from django.core.files.storage import default_storage
from django.http import Http404, HttpResponseNotAllowed
from django.test import RequestFactory, SimpleTestCase, TestCase, override_settings
from django.urls import clear_url_caches

import conf.urls
from conf.media_views import CACHE_CONTROL, serve_uploaded_file, stored_name


class StoredNameTests(SimpleTestCase):
    def test_a_media_path_is_passed_through(self):
        self.assertEqual(
            stored_name("personnel/ana-cruz-4f2a9c.jpg"), "personnel/ana-cruz-4f2a9c.jpg"
        )

    def test_nothing_can_reach_outside_the_media_prefix(self):
        for candidate in (
            "../.env",
            "../../conf/settings.py",
            "personnel/../../conf/settings.py",
            "/etc/passwd",
            "personnel//ana.jpg",
            "personnel/./ana.jpg",
            "",
            "   ",
        ):
            with self.subTest(candidate=candidate):
                self.assertEqual(stored_name(candidate), "")

    def test_windows_separators_cannot_smuggle_a_traversal(self):
        self.assertEqual(stored_name("..\\..\\conf\\settings.py"), "")


class ServeUploadedFileTests(TestCase):
    def get(self, name):
        return serve_uploaded_file(RequestFactory().get(f"/media/{name}"), name)

    def test_a_stored_file_is_sent_inline_with_its_own_content_type(self):
        name = default_storage.save(
            "personnel/served-ben.jpg", ContentFile(b"\xff\xd8jpeg-bytes")
        )

        response = self.get(name)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response["Content-Type"], "image/jpeg")
        self.assertEqual(response["X-Content-Type-Options"], "nosniff")
        self.assertEqual(response["Cache-Control"], CACHE_CONTROL)
        self.assertEqual(b"".join(response.streaming_content), b"\xff\xd8jpeg-bytes")

    def test_an_unknown_extension_is_still_sent_as_a_download(self):
        name = default_storage.save("personnel/odd-file", ContentFile(b"bytes"))

        response = self.get(name)

        self.assertEqual(response["Content-Type"], "application/octet-stream")

    def test_a_file_that_is_not_stored_is_a_404(self):
        with self.assertRaises(Http404):
            self.get("personnel/never-uploaded-9d1f.jpg")

    def test_a_path_that_tries_to_escape_is_a_404_without_touching_storage(self):
        with self.assertRaises(Http404):
            self.get("../../conf/settings.py")

    def test_a_post_is_not_allowed(self):
        request = RequestFactory().post("/media/personnel/ana.jpg")

        response = serve_uploaded_file(request, "personnel/ana.jpg")

        self.assertIsInstance(response, HttpResponseNotAllowed)


class MediaRouteTests(SimpleTestCase):
    """The route exists exactly when the store cannot be linked at directly."""

    def patterns(self, served_by_app):
        with override_settings(MEDIA_SERVED_BY_APP=served_by_app):
            importlib.reload(conf.urls)
            collected = [str(pattern.pattern) for pattern in conf.urls.urlpatterns]
        importlib.reload(conf.urls)
        clear_url_caches()
        return collected

    def test_a_private_store_registers_the_media_route(self):
        self.assertIn("media/<path:name>", self.patterns(True))

    def test_a_store_that_answers_browsers_does_not(self):
        self.assertNotIn("media/<path:name>", self.patterns(False))
