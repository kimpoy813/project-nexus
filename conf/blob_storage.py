"""A Django storage backend for Vercel Blob with no extra dependency.

Vercel Blob is an object store behind the ``BLOB_READ_WRITE_TOKEN`` that the
Vercel dashboard creates.  The official client is the JavaScript package
``@vercel/blob``; its HTTP API is a small REST surface, so this module speaks to
it directly with :mod:`urllib`.  That keeps the deployment free of an extra
Python dependency (and of boto3, which the previous S3 backend needed).

Endpoints used (API version 13):

* ``PUT  https://vercel.com/api/blob?pathname=<name>``   upload, returns ``pathname``/``url``
* ``GET  https://vercel.com/api/blob?url=<url>``          metadata, 404 when missing
* ``POST https://vercel.com/api/blob/delete``             ``{"urls": [...]}``

Public blobs are served from
``https://<store-id>.public.blob.vercel-storage.com/<pathname>``, which becomes
``MEDIA_URL`` for the deployment.
"""

from __future__ import annotations

import json
import mimetypes
import time
from io import BytesIO
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlencode
from urllib.request import Request, urlopen

from django.core.files.base import File
from django.core.files.storage import Storage
from django.utils.deconstruct import deconstructible

#: Vercel's Blob REST API.  Overridable for tests and for self-hosted mirrors.
DEFAULT_API_URL = "https://vercel.com/api/blob"

#: Bumped by Vercel; 13 is the version the current JavaScript client sends.
DEFAULT_API_VERSION = "13"

#: Prefix of a read-write token; client tokens can read but never upload.
READ_WRITE_TOKEN_PREFIX = "vercel_blob_rw_"
CLIENT_TOKEN_PREFIX = "vercel_blob_client_"

#: Hostname pattern of a public blob URL.
PUBLIC_URL_TEMPLATE = "https://{store_id}.public.blob.vercel-storage.com"

#: Blobs are immutable and content-addressed by their random suffix, so a long
#: cache lifetime is safe and keeps Neon and the function warm-cache free.
DEFAULT_CACHE_CONTROL_MAX_AGE = 86_400

DEFAULT_TIMEOUT_SECONDS = 30


class VercelBlobError(OSError):
    """Raised for any Blob API or network failure.

    Subclassing :class:`OSError` matters: ``UploadStorageErrorMiddleware`` and
    the upload views already catch ``OSError`` for storage outages, so blob
    failures get the same user-facing handling as the old S3 backend without
    another branch.
    """

    def __init__(self, message, *, status=None, code=""):
        super().__init__(message)
        self.status = status
        self.code = code


class VercelBlobNotFound(VercelBlobError):
    """The requested blob does not exist."""


def token_store_id(token):
    """Return the store id encoded in a Vercel Blob token.

    A read-write token looks like ``vercel_blob_rw_<store-id>_<secret>``; the
    store id is what public URLs are built from.
    """
    parts = (token or "").split("_")
    if len(parts) < 4:
        return ""
    return parts[3]


def public_base_url(token, override=""):
    """Return the public URL prefix for the store behind ``token``."""
    override = (override or "").strip().rstrip("/")
    if override:
        return override
    store_id = token_store_id(token)
    return PUBLIC_URL_TEMPLATE.format(store_id=store_id) if store_id else ""


def guess_content_type(name):
    content_type, _encoding = mimetypes.guess_type(name or "")
    return content_type or "application/octet-stream"


class BlobApiClient:
    """Minimal client for the Vercel Blob REST API.

    ``opener`` mirrors :func:`urllib.request.urlopen` so tests can inject a
    fake transport instead of patching global state.
    """

    def __init__(
        self,
        token,
        *,
        api_url=DEFAULT_API_URL,
        api_version=DEFAULT_API_VERSION,
        timeout=DEFAULT_TIMEOUT_SECONDS,
        opener=urlopen,
        sleep=time.sleep,
    ):
        token = (token or "").strip()
        if not token:
            raise VercelBlobError(
                "BLOB_READ_WRITE_TOKEN is not set. Create a Blob store in the Vercel "
                "dashboard (Storage -> Blob) and connect it to this project."
            )
        self.token = token
        self.api_url = (api_url or DEFAULT_API_URL).rstrip("/")
        self.api_version = str(api_version or DEFAULT_API_VERSION)
        self.timeout = timeout
        self._opener = opener
        self._sleep = sleep
        self.store_id = token_store_id(token)

    # ---------------------------------------------------------------- requests

    def _headers(self, extra=None):
        headers = {
            "authorization": f"Bearer {self.token}",
            "x-api-version": self.api_version,
            "x-vercel-blob-store-id": self.store_id,
            "user-agent": "project-nexus/1.0 (+django)",
        }
        headers.update(extra or {})
        return headers

    def _request(self, path, *, method="GET", body=None, headers=None, expect=()):
        url = f"{self.api_url}{path}"
        request = Request(
            url,
            data=body,
            method=method,
            headers=self._headers(headers),
        )
        last_error = None
        for attempt in range(2):
            try:
                with self._opener(request, timeout=self.timeout) as response:
                    payload = response.read()
                    status = getattr(response, "status", 200)
                return status, payload
            except HTTPError as exc:
                payload = _read_error_body(exc)
                if exc.code in expect:
                    return exc.code, payload
                if exc.code < 500 and exc.code != 429:
                    raise _api_error(exc.code, payload, method, path) from exc
                last_error = _api_error(exc.code, payload, method, path)
            except URLError as exc:
                last_error = VercelBlobError(
                    f"Could not reach the Vercel Blob API at {self.api_url}: {exc.reason}"
                )
            if attempt == 0:
                self._sleep(0.25)
        raise last_error

    def put(
        self,
        pathname,
        body,
        *,
        content_type=None,
        add_random_suffix=False,
        cache_control_max_age=DEFAULT_CACHE_CONTROL_MAX_AGE,
        access="public",
    ):
        """Upload ``body`` and return the Blob API's JSON response."""
        params = urlencode({"pathname": pathname})
        headers = {
            "content-type": "application/octet-stream",
            "x-content-type": content_type or guess_content_type(pathname),
            "x-add-random-suffix": "1" if add_random_suffix else "0",
            "x-vercel-blob-access": access,
        }
        if cache_control_max_age is not None:
            headers["x-cache-control-max-age"] = str(int(cache_control_max_age))
        _status, payload = self._request(
            f"?{params}", method="PUT", body=body, headers=headers
        )
        try:
            return json.loads(payload.decode("utf-8") or "{}")
        except ValueError as exc:
            raise VercelBlobError(
                "The Vercel Blob API returned a response that was not JSON."
            ) from exc

    def delete(self, urls):
        """Delete one blob (or a list of blobs)."""
        urls = [urls] if isinstance(urls, str) else list(urls)
        if not urls:
            return
        _status, _payload = self._request(
            "/delete",
            method="POST",
            body=json.dumps({"urls": urls}).encode("utf-8"),
            headers={"content-type": "application/json"},
        )

    def head(self, url):
        """Return blob metadata, or ``None`` when the blob does not exist."""
        params = urlencode({"url": url})
        status, payload = self._request(f"?{params}", expect=(404,))
        if status == 404:
            return None
        try:
            return json.loads(payload.decode("utf-8") or "{}")
        except ValueError:
            return {}

    def download(self, url):
        """Return the bytes of a public blob."""
        request = Request(url, headers={"user-agent": "project-nexus/1.0 (+django)"})
        try:
            with self._opener(request, timeout=self.timeout) as response:
                return response.read()
        except HTTPError as exc:
            if exc.code == 404:
                raise VercelBlobNotFound(f"No blob exists at {url}") from exc
            raise _api_error(exc.code, _read_error_body(exc), "GET", url) from exc
        except URLError as exc:
            raise VercelBlobError(f"Could not download {url}: {exc.reason}") from exc


def _read_error_body(exc):
    try:
        return exc.read() or b""
    except Exception:  # provider failures are surfaced to the caller - the body is diagnostic only
        return b""


def _api_error(status, payload, method, path):
    message = ""
    code = ""
    try:
        data = json.loads(payload.decode("utf-8") or "{}")
        message = str(data.get("error", {}).get("message") or data.get("message") or "")
        code = str(data.get("error", {}).get("code") or data.get("code") or "")
    except (ValueError, AttributeError, UnicodeDecodeError):
        message = payload.decode("utf-8", "replace")[:200]

    detail = f"{method} {path} failed with HTTP {status}"
    label = f" ({code})" if code else ""
    # The advice itself lives in accounts.storage_diagnostics.storage_failure_hint
    # so an error never carries two versions of the same suggestion.
    return VercelBlobError(
        f"{detail}{label}: {message or 'no error body'}", status=status, code=code
    )


@deconstructible
class VercelBlobStorage(Storage):
    """Store uploaded files in Vercel Blob and serve them from its CDN."""

    def __init__(
        self,
        token="",
        *,
        base_url="",
        api_url=DEFAULT_API_URL,
        add_random_suffix=True,
        cache_control_max_age=DEFAULT_CACHE_CONTROL_MAX_AGE,
        timeout=DEFAULT_TIMEOUT_SECONDS,
        client=None,
    ):
        self.token = token
        self.base_url = (base_url or public_base_url(token)).rstrip("/")
        self.add_random_suffix = add_random_suffix
        self.cache_control_max_age = cache_control_max_age
        self._client = client or BlobApiClient(
            token, api_url=api_url, timeout=timeout
        )

    # ------------------------------------------------------------- internals

    @property
    def client(self):
        return self._client

    def _url(self, name):
        return f"{self.base_url}/{quote(str(name).lstrip('/'))}"

    def _normalize(self, name):
        name = str(name).replace("\\", "/").lstrip("/")
        if "//" in name:
            raise VercelBlobError("Blob pathnames cannot contain '//'.")
        return name

    # ------------------------------------------------------- Storage contract

    def _save(self, name, content):
        name = self._normalize(name)
        content.seek(0)
        body = content.read()
        result = self._client.put(
            name,
            body,
            content_type=getattr(content, "content_type", "") or guess_content_type(name),
            add_random_suffix=self.add_random_suffix,
            cache_control_max_age=self.cache_control_max_age,
        )
        pathname = result.get("pathname") or name
        return self._normalize(pathname)

    def _open(self, name, mode="rb"):
        try:
            body = self._client.download(self.url(name))
        except VercelBlobNotFound as exc:
            # Django's Storage contract is FileNotFoundError; the upload views
            # already treat OSError as a storage failure.
            raise FileNotFoundError(f"No blob exists at {name}") from exc
        return File(BytesIO(body), name=name)

    def delete(self, name):
        try:
            self._client.delete(self.url(name))
        except VercelBlobNotFound:
            return

    def exists(self, name):
        return bool(self._client.head(self.url(name)))

    def url(self, name):
        return self._url(name)

    def size(self, name):
        metadata = self._client.head(self.url(name))
        if metadata is None:
            raise VercelBlobNotFound(f"No blob exists at {name}")
        return int(metadata.get("size") or 0)

    def get_modified_time(self, name):
        from datetime import datetime, timezone

        metadata = self._client.head(self.url(name))
        uploaded = (metadata or {}).get("uploadedAt")
        if not uploaded:
            raise VercelBlobNotFound(f"No blob exists at {name}")
        if isinstance(uploaded, (int, float)):
            return datetime.fromtimestamp(uploaded / 1000, tz=timezone.utc)
        return datetime.fromisoformat(str(uploaded).replace("Z", "+00:00"))

    def get_available_name(self, name, max_length=None):
        """Validate the requested name; the store's random suffix adds uniqueness."""
        name = self._normalize(name)
        if max_length and len(name) > max_length:
            import os

            stem, extension = os.path.splitext(name)
            name = stem[: max_length - len(extension)] + extension
        return name

    def listdir(self, path):
        raise NotImplementedError(
            "Vercel Blob has no directory listing in this backend; run "
            "`python manage.py check_file_storage` to verify the store instead."
        )

    # Django 5.1 removed get_accessed_time from the public contract, but
    # FieldFile.size still uses ``storage.size``; nothing else is required.
