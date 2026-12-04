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
from django.urls import clear_url_caches, reverse

import conf.urls
from conf.media_views import CACHE_CONTROL, serve_uploaded_file, stored_name
from details.models import Personnel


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


class EmittedLinkTests(TestCase):
    """The other half of streaming: the link the markup hands the browser.

    Answering ``/media/`` fixes nothing on its own — a page that still points an
    ``<img>`` at the private host shows the fallback initial where a face
    belongs, which is what the live home page did. ``Personnel.photo.url`` comes
    from the storage backend, and the backend returned its own hostname whatever
    the store's access mode. These render the real page under the configuration
    production runs (``BLOB_ACCESS=private``, the application streaming) and read
    the ``src`` it produced.
    """

    #: Production's storage configuration. No file is ever written or fetched
    #: through it here: a ``FileField`` handed a name links it without touching
    #: the store, and ``url()`` is pure string building.
    PRIVATE_STORAGES = {
        "default": {
            "BACKEND": "conf.blob_storage.VercelBlobStorage",
            "OPTIONS": {
                "token": "vercel_blob_rw_store1234567890_secretvalue",
                "store_id": "store_izVIuzwe8eZ1hCox",
                "access": "private",
            },
        },
        "staticfiles": {
            "BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"
        },
    }

    def setUp(self):
        self.person = Personnel.objects.create(
            name="Jocelyn S. Absolor",
            position="Vice President for Research, Development, and Extension",
            photo="personnel/jocelyn-4f2a9c.jpg",
        )

    def personnel_section(self):
        """The rendered section a visitor is sent, and nothing else."""
        with override_settings(
            STORAGES=self.PRIVATE_STORAGES,
            MEDIA_URL="/media/",
            MEDIA_SERVED_BY_APP=True,
        ):
            response = self.client.get(reverse("details_page"))

        self.assertEqual(response.status_code, 200)
        html = response.content.decode()
        start = html.index('id="personnel"')
        return html[start:html.index("</section>", start)]

    def test_the_grid_links_a_photo_at_the_route_that_streams_it(self):
        html = self.personnel_section()

        self.assertIn('<img src="/media/personnel/jocelyn-4f2a9c.jpg"', html)
        self.assertNotIn("private.blob.vercel-storage.com", html)

    def test_the_chart_links_a_photo_the_same_way(self):
        Personnel.objects.create(
            name="Rose Marie C. Detran",
            position="Director for Extension",
            photo="personnel/rose-9g7jx.jpg",
            supervisor=self.person,
        )

        html = self.personnel_section()

        self.assertIn('class="nx-org"', html, "one reporting line makes it a chart")
        self.assertIn('<img src="/media/personnel/jocelyn-4f2a9c.jpg"', html)
        self.assertIn('<img src="/media/personnel/rose-9g7jx.jpg"', html)
        self.assertNotIn("blob.vercel-storage.com", html)

    def test_a_public_store_still_links_at_the_store_itself(self):
        """Streaming is for a store that refuses browsers; a public one answers
        them directly and the CDN edge is a better place for the bytes."""
        # No store_id here: the host is derived from the token, so the expected
        # link below is the one the backend builds rather than a spelling of it.
        public_base = "https://store1234567890.public.blob.vercel-storage.com"
        storages = {
            "default": {
                "BACKEND": "conf.blob_storage.VercelBlobStorage",
                "OPTIONS": {
                    "token": "vercel_blob_rw_store1234567890_secretvalue",
                    "access": "public",
                },
            },
            "staticfiles": self.PRIVATE_STORAGES["staticfiles"],
        }

        with override_settings(
            STORAGES=storages,
            MEDIA_URL=f"{public_base}/",
            MEDIA_SERVED_BY_APP=False,
        ):
            response = self.client.get(reverse("details_page"))

        html = response.content.decode()
        self.assertIn(f'src="{public_base}/personnel/jocelyn-4f2a9c.jpg"', html)
        self.assertNotIn('src="/media/', html)
