"""Tests for the Vercel Blob storage backend (``conf.blob_storage``).

The backend talks to Vercel's REST API through an injectable opener, so the
whole upload/download/delete contract — including the request headers Vercel
requires and the error translation the upload views rely on — is exercised
without network access.
"""

import json
from io import BytesIO
from urllib.error import HTTPError

from django.core.files.base import ContentFile
from django.test import SimpleTestCase, override_settings

from conf.blob_storage import (
    ACCESS_PRIVATE,
    ACCESS_PUBLIC,
    BlobApiClient,
    VercelBlobError,
    VercelBlobNotFound,
    VercelBlobStorage,
    MISSING_OIDC_TOKEN_MESSAGE,
    blob_base_url,
    normalize_access,
    normalize_store_id,
    public_base_url,
    token_store_id,
)
from conf.oidc import OidcTokenMiddleware, current_oidc_token

TOKEN = "vercel_blob_rw_store1234567890_secretvalue"
PUBLIC_BASE = "https://store1234567890.public.blob.vercel-storage.com"
PRIVATE_BASE = "https://store1234567890.private.blob.vercel-storage.com"


class FakeResponse:
    def __init__(self, status=200, body=b"{}"):
        self.status = status
        self._body = body

    def read(self):
        return self._body

    def __enter__(self):
        return self

    def __exit__(self, *exc_info):
        return False


class FakeOpener:
    """Records requests and replays queued responses."""

    def __init__(self, *responses):
        self.responses = list(responses)
        self.requests = []

    def __call__(self, request, timeout=None):
        self.requests.append((request, timeout))
        response = self.responses.pop(0)
        if isinstance(response, Exception):
            raise response
        return response


def http_error(status, message="failed"):
    body = json.dumps({"error": {"code": "bad_request", "message": message}}).encode()
    return HTTPError(
        url="https://vercel.com/api/blob",
        code=status,
        msg=message,
        hdrs=None,
        fp=BytesIO(body),
    )


class TokenParsingTests(SimpleTestCase):
    def test_the_store_id_is_read_from_the_token(self):
        self.assertEqual(token_store_id(TOKEN), "store1234567890")

    def test_a_short_token_has_no_store_id(self):
        self.assertEqual(token_store_id("vercel_blob_rw"), "")

    def test_the_public_url_is_derived_from_the_store(self):
        self.assertEqual(public_base_url(TOKEN), PUBLIC_BASE)

    def test_an_override_wins_and_loses_its_trailing_slash(self):
        self.assertEqual(
            public_base_url(TOKEN, "https://cdn.example.org/blobs/"),
            "https://cdn.example.org/blobs",
        )


class BlobApiClientTests(SimpleTestCase):
    def build_client(self, *responses):
        opener = FakeOpener(*responses)
        return BlobApiClient(TOKEN, opener=opener), opener

    def test_upload_sends_the_headers_vercel_requires(self):
        client, opener = self.build_client(FakeResponse(200, b'{"pathname": "docs/a.pdf"}'))

        result = client.put(
            "docs/a.pdf",
            b"%PDF-1.4",
            content_type="application/pdf",
            add_random_suffix=True,
            cache_control_max_age=3600,
        )

        request, _timeout = opener.requests[0]
        self.assertEqual(result["pathname"], "docs/a.pdf")
        self.assertEqual(request.get_method(), "PUT")
        self.assertIn("pathname=docs%2Fa.pdf", request.full_url)
        self.assertEqual(request.get_header("Authorization"), f"Bearer {TOKEN}")
        self.assertEqual(request.get_header("X-api-version"), "13")
        self.assertEqual(request.get_header("X-vercel-blob-store-id"), "store1234567890")
        self.assertEqual(request.get_header("X-content-type"), "application/pdf")
        self.assertEqual(request.get_header("X-add-random-suffix"), "1")
        self.assertEqual(request.get_header("X-cache-control-max-age"), "3600")
        self.assertEqual(request.get_header("X-vercel-blob-access"), "public")

    def test_a_server_error_is_retried_once(self):
        sleeps = []
        opener = FakeOpener(http_error(503, "unavailable"), FakeResponse(200, b'{"pathname": "a"}'))
        client = BlobApiClient(TOKEN, opener=opener, sleep=sleeps.append)

        client.put("a", b"x")

        self.assertEqual(len(opener.requests), 2)
        self.assertEqual(sleeps, [0.25])

    def test_a_client_error_is_not_retried_and_carries_the_status(self):
        client, opener = self.build_client(http_error(403, "forbidden"))

        with self.assertRaises(VercelBlobError) as caught:
            client.put("a", b"x")

        self.assertEqual(caught.exception.status, 403)
        self.assertIn("HTTP 403", str(caught.exception))
        self.assertEqual(len(opener.requests), 1)

    def test_a_missing_blob_head_returns_none(self):
        client, _opener = self.build_client(http_error(404, "not found"))

        self.assertIsNone(client.head(f"{PUBLIC_BASE}/docs/a.pdf"))

    def test_delete_posts_the_urls_as_json(self):
        client, opener = self.build_client(FakeResponse(200, b"{}"))

        client.delete(f"{PUBLIC_BASE}/docs/a.pdf")

        request, _timeout = opener.requests[0]
        self.assertEqual(request.get_method(), "POST")
        self.assertTrue(request.full_url.endswith("/delete"))
        self.assertEqual(json.loads(request.data), {"urls": [f"{PUBLIC_BASE}/docs/a.pdf"]})

    def test_a_missing_token_fails_fast(self):
        with self.assertRaises(VercelBlobError):
            BlobApiClient("  ")


class VercelBlobStorageTests(SimpleTestCase):
    def storage(self, *responses, **options):
        opener = FakeOpener(*responses)
        client = BlobApiClient(TOKEN, opener=opener)
        return VercelBlobStorage(token=TOKEN, client=client, **options), opener

    def test_saving_returns_the_pathname_vercel_assigned(self):
        storage, opener = self.storage(
            FakeResponse(200, b'{"pathname": "office_templates/plan-abc123.docx"}')
        )

        name = storage.save("office_templates/plan.docx", ContentFile(b"docx bytes"))

        self.assertEqual(name, "office_templates/plan-abc123.docx")
        self.assertIsNotNone(opener.requests)

    def test_saving_sends_the_file_bytes_and_guessed_content_type(self):
        storage, opener = self.storage(FakeResponse(200, b'{"pathname": "a.png"}'))

        storage.save("a.png", ContentFile(b"\x89PNG"))

        request, _timeout = opener.requests[0]
        self.assertEqual(request.data, b"\x89PNG")
        self.assertEqual(request.get_header("X-content-type"), "image/png")

    def test_url_points_at_the_public_store(self):
        storage, _opener = self.storage()

        self.assertEqual(storage.url("docs/a b.pdf"), f"{PUBLIC_BASE}/docs/a%20b.pdf")

    def test_exists_asks_the_api_about_the_public_url(self):
        storage, opener = self.storage(FakeResponse(200, b'{"url": "x", "size": 3}'))

        self.assertTrue(storage.exists("docs/a.pdf"))
        request, _timeout = opener.requests[0]
        self.assertIn("url=https", request.full_url)

    def test_exists_is_false_for_a_missing_blob(self):
        storage, _opener = self.storage(http_error(404))

        self.assertFalse(storage.exists("docs/missing.pdf"))

    def test_open_downloads_the_public_url(self):
        storage, opener = self.storage(FakeResponse(200, b"file contents"))

        with storage.open("docs/a.txt") as handle:
            self.assertEqual(handle.read(), b"file contents")

        request, _timeout = opener.requests[0]
        self.assertEqual(request.full_url, f"{PUBLIC_BASE}/docs/a.txt")

    def test_open_raises_file_not_found_for_a_missing_blob(self):
        storage, _opener = self.storage(http_error(404))

        with self.assertRaises(FileNotFoundError):
            storage.open("docs/missing.txt")

    def test_size_comes_from_the_metadata_endpoint(self):
        storage, _opener = self.storage(FakeResponse(200, b'{"size": 2048}'))

        self.assertEqual(storage.size("docs/a.pdf"), 2048)

    def test_size_of_a_missing_blob_raises(self):
        storage, _opener = self.storage(http_error(404))

        with self.assertRaises(VercelBlobNotFound):
            storage.size("docs/missing.pdf")

    def test_delete_removes_the_blob(self):
        storage, opener = self.storage(FakeResponse(200, b"{}"))

        storage.delete("docs/a.pdf")

        request, _timeout = opener.requests[0]
        self.assertTrue(request.full_url.endswith("/delete"))

    def test_names_with_a_double_slash_are_rejected(self):
        storage, _opener = self.storage()

        with self.assertRaises(VercelBlobError):
            storage.get_available_name("docs//a.pdf")

    def test_a_long_name_is_trimmed_to_max_length(self):
        storage, _opener = self.storage()

        name = storage.get_available_name("x" * 40 + ".docx", max_length=20)

        self.assertEqual(len(name), 20)
        self.assertTrue(name.endswith(".docx"))

    def test_listing_is_not_supported_and_says_so(self):
        storage, _opener = self.storage()

        with self.assertRaises(NotImplementedError) as caught:
            storage.listdir("docs")

        self.assertIn("check_file_storage", str(caught.exception))


class StoreIdTests(SimpleTestCase):
    def test_the_injected_prefix_is_dropped_for_the_api(self):
        self.assertEqual(normalize_store_id("store_abc123"), "abc123")

    def test_a_bare_store_id_is_left_alone(self):
        self.assertEqual(normalize_store_id(" abc123 "), "abc123")

    def test_the_public_url_is_derived_from_the_store_id(self):
        self.assertEqual(
            public_base_url(store_id="store_abc123"),
            "https://abc123.public.blob.vercel-storage.com",
        )


class OidcClientTests(SimpleTestCase):
    """A store connected through OIDC has no long-lived credential to read."""

    def build_client(self, oidc_token, *responses):
        opener = FakeOpener(*responses)
        client = BlobApiClient(
            store_id="store_abc123", oidc_token=oidc_token, opener=opener
        )
        return client, opener

    def test_uploads_are_signed_with_the_identity_token(self):
        client, opener = self.build_client("oidc-jwt-value", FakeResponse(200, b"{}"))

        client.put("docs/a.pdf", b"%PDF-1.4")

        request, _timeout = opener.requests[0]
        self.assertEqual(request.get_header("Authorization"), "Bearer oidc-jwt-value")
        self.assertEqual(request.get_header("X-vercel-blob-store-id"), "abc123")
        self.assertTrue(client.uses_oidc)

    def test_uploads_default_to_public_access(self):
        client, opener = self.build_client("oidc-jwt-value", FakeResponse(200, b"{}"))

        client.put("docs/a.pdf", b"%PDF-1.4")

        request, _timeout = opener.requests[0]
        self.assertEqual(request.get_header("X-vercel-blob-access"), "public")

    def test_a_private_store_is_told_the_upload_is_private(self):
        """Regression: the API answers 400 "Cannot use public access on a
        private store", which is how the six office templates failed to
        arrive the first time."""
        opener = FakeOpener(FakeResponse(200, b"{}"))
        client = BlobApiClient(store_id="store_abc123", oidc_token="jwt", opener=opener)

        client.put("docs/a.pdf", b"%PDF-1.4", access="private")

        request, _timeout = opener.requests[0]
        self.assertEqual(request.get_header("X-vercel-blob-access"), "private")

    def test_the_token_is_resolved_for_every_request(self):
        tokens = iter(["first-token", "second-token"])
        client, opener = self.build_client(
            lambda: next(tokens, ""),
            FakeResponse(200, b"{}"),
            FakeResponse(200, b"{}"),
        )

        client.put("docs/a.pdf", b"one")
        client.put("docs/b.pdf", b"two")

        first, second = (request for request, _timeout in opener.requests)
        self.assertEqual(first.get_header("Authorization"), "Bearer first-token")
        self.assertEqual(second.get_header("Authorization"), "Bearer second-token")

    def test_a_missing_identity_token_explains_how_to_connect_the_store(self):
        client, opener = self.build_client(lambda: "")

        with self.assertRaises(VercelBlobError) as caught:
            client.put("docs/a.pdf", b"x")

        self.assertEqual(str(caught.exception), MISSING_OIDC_TOKEN_MESSAGE)
        self.assertIn("Connect Project", str(caught.exception))
        self.assertEqual(opener.requests, [])

    def test_no_credential_at_all_fails_fast(self):
        with self.assertRaises(VercelBlobError):
            BlobApiClient()

    def test_an_oidc_store_derives_its_public_url(self):
        storage = VercelBlobStorage(
            store_id="store_abc123",
            oidc_token="oidc-jwt-value",
            client=BlobApiClient(store_id="store_abc123", oidc_token="oidc-jwt-value"),
        )

        self.assertEqual(
            storage.url("docs/a.pdf"),
            "https://abc123.public.blob.vercel-storage.com/docs/a.pdf",
        )


class OidcTokenMiddlewareTests(SimpleTestCase):
    def test_the_request_header_becomes_the_current_token(self):
        seen = {}

        def get_response(request):
            seen["token"] = current_oidc_token({"VERCEL_OIDC_TOKEN": "env-token"})
            return "response"

        request = type(
            "Req", (), {"META": {"HTTP_X_VERCEL_OIDC_TOKEN": "header-token"}}
        )()

        self.assertEqual(OidcTokenMiddleware(get_response)(request), "response")
        self.assertEqual(seen["token"], "header-token")
        # The header token must not leak into the next request.
        self.assertEqual(current_oidc_token({}), "")

    def test_the_environment_variable_is_the_fallback(self):
        self.assertEqual(
            current_oidc_token({"VERCEL_OIDC_TOKEN": " env-token "}), "env-token"
        )

    def test_nothing_configured_returns_an_empty_token(self):
        self.assertEqual(current_oidc_token({}), "")


class PrivateStoreTests(SimpleTestCase):
    """A store created private is served from another host, to signed reads only.

    Regression: with ``BLOB_ACCESS=private`` the backend kept building
    ``.public.`` URLs, so every uploaded photo 404d and the browser painted the
    ``alt`` text over the personnel cards on the home page — the site showed
    names where faces belonged. Vercel's own client puts the access mode in the
    hostname (``constructBlobUrl``), which is what this pins down.
    """

    def storage(self, *responses, **options):
        options.setdefault("access", ACCESS_PRIVATE)
        opener = FakeOpener(*responses)
        client = BlobApiClient(TOKEN, opener=opener)
        return VercelBlobStorage(token=TOKEN, client=client, **options), opener

    def test_the_url_uses_the_private_host(self):
        """Nothing streams the bytes here, so the store's own host is the only
        address to hand out — inventing a ``/media/`` link would be a dead one."""
        storage, _opener = self.storage()

        with override_settings(MEDIA_SERVED_BY_APP=False):
            link = storage.url("personnel/ana.jpg")

        self.assertEqual(link, f"{PRIVATE_BASE}/personnel/ana.jpg")

    def test_a_browser_link_points_at_the_app_that_signs_the_read(self):
        """The configuration the live site actually runs: ``BLOB_ACCESS=private``
        with the application streaming media. A private host answers only a
        signed request, so an ``<img src>`` pointed at it is a 401 and the browser
        paints the fallback initial where a face belongs."""
        storage, _opener = self.storage()

        with override_settings(MEDIA_SERVED_BY_APP=True, MEDIA_URL="/media/"):
            link = storage.url("personnel/ana-cruz-4f2a9c.jpg")

        self.assertEqual(link, "/media/personnel/ana-cruz-4f2a9c.jpg")

    def test_the_streamed_link_quotes_a_name_that_needs_it(self):
        storage, _opener = self.storage()

        with override_settings(MEDIA_SERVED_BY_APP=True, MEDIA_URL="/media/"):
            link = storage.url("personnel/a b.jpg")

        self.assertEqual(link, "/media/personnel/a%20b.jpg")

    def test_a_public_store_never_routes_through_the_app(self):
        """A public host answers anyone, so streaming it would only spend a
        function invocation on a request the store was about to serve anyway."""
        storage, _opener = self.storage(access=ACCESS_PUBLIC)

        with override_settings(MEDIA_SERVED_BY_APP=True, MEDIA_URL="/media/"):
            link = storage.url("personnel/ana.jpg")

        self.assertEqual(link, f"{PUBLIC_BASE}/personnel/ana.jpg")

    def test_the_api_still_uses_the_private_host_while_browsers_get_the_streamed_link(self):
        """Reading, deleting and measuring a blob are conversations with the
        store, not with a browser: they must keep using the private host, or
        every one of them would ask ``/media/`` for bytes it does not have."""
        storage, opener = self.storage(FakeResponse(200, b"jpeg bytes"))

        with override_settings(MEDIA_SERVED_BY_APP=True, MEDIA_URL="/media/"):
            self.assertEqual(storage.url("personnel/ana.jpg"), "/media/personnel/ana.jpg")
            with storage.open("personnel/ana.jpg") as handle:
                self.assertEqual(handle.read(), b"jpeg bytes")

        request, _timeout = opener.requests[0]
        self.assertEqual(request.full_url, f"{PRIVATE_BASE}/personnel/ana.jpg")
        self.assertEqual(request.get_header("Authorization"), f"Bearer {TOKEN}")

    def test_a_public_store_keeps_the_public_host(self):
        storage, _opener = self.storage(access=ACCESS_PUBLIC)

        self.assertEqual(storage.url("personnel/ana.jpg"), f"{PUBLIC_BASE}/personnel/ana.jpg")

    def test_an_unnamed_access_mode_is_treated_as_public(self):
        self.assertEqual(normalize_access("PRIVATE"), ACCESS_PRIVATE)
        self.assertEqual(normalize_access("shared"), ACCESS_PUBLIC)
        self.assertEqual(normalize_access(""), ACCESS_PUBLIC)

    def test_the_base_url_follows_the_access_mode(self):
        self.assertEqual(
            public_base_url(TOKEN, access=ACCESS_PRIVATE), PRIVATE_BASE
        )
        self.assertEqual(
            blob_base_url("store_abc123", ACCESS_PRIVATE),
            "https://abc123.private.blob.vercel-storage.com",
        )

    def test_open_signs_the_read_of_a_private_blob(self):
        storage, opener = self.storage(FakeResponse(200, b"jpeg bytes"))

        with storage.open("personnel/ana.jpg") as handle:
            self.assertEqual(handle.read(), b"jpeg bytes")

        request, _timeout = opener.requests[0]
        self.assertEqual(request.full_url, f"{PRIVATE_BASE}/personnel/ana.jpg")
        self.assertEqual(request.get_header("Authorization"), f"Bearer {TOKEN}")

    def test_a_refused_private_read_names_the_credential(self):
        storage, _opener = self.storage(http_error(403, "access denied"))

        with self.assertRaises(VercelBlobError) as caught:
            storage.open("personnel/ana.jpg")

        self.assertIn("refused", str(caught.exception))

    def test_a_public_read_without_a_credential_still_works(self):
        """A missing OIDC token must not cost access to a publicly readable blob."""
        opener = FakeOpener(FakeResponse(200, b"public bytes"))
        client = BlobApiClient(store_id="store_abc123", oidc_token=lambda: "", opener=opener)

        body = client.download(f"{PUBLIC_BASE}/personnel/ana.jpg")

        self.assertEqual(body, b"public bytes")
        request, _timeout = opener.requests[0]
        self.assertIsNone(request.get_header("Authorization"))

    def test_a_private_read_without_a_credential_explains_how_to_connect_the_store(self):
        opener = FakeOpener()
        client = BlobApiClient(store_id="store_abc123", oidc_token=lambda: "", opener=opener)

        with self.assertRaises(VercelBlobError) as caught:
            client.download(f"{PRIVATE_BASE}/personnel/ana.jpg", ACCESS_PRIVATE)

        self.assertEqual(str(caught.exception), MISSING_OIDC_TOKEN_MESSAGE)
        self.assertEqual(opener.requests, [])
