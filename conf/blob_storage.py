"""A Django storage backend for Vercel Blob with no extra dependency.

Vercel Blob is an object store that a project reaches in one of two ways:

* ``BLOB_READ_WRITE_TOKEN`` -- a long-lived ``vercel_blob_rw_<store>_<secret>``
  credential (what older dashboard connections inject),
* ``BLOB_STORE_ID`` -- what the dashboard injects today; Vercel then signs each
  request with the short-lived OIDC token it attaches to the invocation, so no
  secret is stored in the project (see :mod:`conf.oidc`).

The official client is the JavaScript package ``@vercel/blob``; its HTTP API is
a small REST surface, so this module speaks to it directly with :mod:`urllib`
using the same credentials and headers.  That keeps the deployment free of an
extra Python dependency (and of boto3, which the previous S3 backend needed).

Endpoints used (API version 13):

* ``PUT  https://vercel.com/api/blob?pathname=<name>``   upload, returns ``pathname``/``url``
* ``GET  https://vercel.com/api/blob?url=<url>``          metadata, 404 when missing
* ``POST https://vercel.com/api/blob/delete``             ``{"urls": [...]}``
* ``GET  https://<store-id>.<access>.blob.vercel-storage.com/<pathname>``  the bytes

A store's access mode is part of the hostname it serves files from -- Vercel's
own client builds ``https://<store-id>.<access>.blob.vercel-storage.com/<pathname>``
-- so a store created private answers on the ``.private.`` host and only to a
request that carries the store credential. Two consequences this module has to
respect:

* ``url()`` must build the host from the store's access mode, or every link
  points at a hostname that does not hold the file (a 404 that paints an
  ``alt`` attribute where a personnel photo should be),
* reading the bytes of a private blob needs the same bearer token that signs an
  upload, and a browser cannot send it -- so a private store is streamed through
  :mod:`conf.media_views` instead of being linked directly.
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

from conf.oidc import current_oidc_token

#: Vercel's Blob REST API.  Overridable for tests and for self-hosted mirrors.
DEFAULT_API_URL = "https://vercel.com/api/blob"

#: Bumped by Vercel; 13 is the version the current JavaScript client sends.
DEFAULT_API_VERSION = "13"

#: Prefix of a read-write token; client tokens can read but never upload.
READ_WRITE_TOKEN_PREFIX = "vercel_blob_rw_"
CLIENT_TOKEN_PREFIX = "vercel_blob_client_"

#: Prefix Vercel puts on the store id it injects; the API wants it without.
STORE_ID_PREFIX = "store_"

#: Shown when an OIDC store has no token for the current invocation.
MISSING_OIDC_TOKEN_MESSAGE = (
    "This deployment signs Vercel Blob uploads with its short-lived OIDC token, but no "
    "x-vercel-oidc-token was available for this request. Connect the Blob store to the "
    "project in Vercel (Storage -> Blob -> Connect Project, Production and Preview) and "
    "redeploy, or set BLOB_READ_WRITE_TOKEN."
)

#: Hostname pattern a store serves files from. ``{access}`` is the store's own
#: mode: ``public`` answers anyone, ``private`` only a credentialed request.
BLOB_URL_TEMPLATE = "https://{store_id}.{access}.blob.vercel-storage.com"

#: Kept for the callers and tests that name the public host explicitly.
PUBLIC_URL_TEMPLATE = BLOB_URL_TEMPLATE

#: The two access modes a Blob store can be created with. The mode is fixed at
#: creation and the API rejects a write that asks for the other one.
ACCESS_PUBLIC = "public"
ACCESS_PRIVATE = "private"
ACCESS_MODES = (ACCESS_PUBLIC, ACCESS_PRIVATE)

#: Blobs are immutable and content-addressed by their random suffix, so a long
#: cache lifetime is safe and keeps Neon and the function warm-cache free.
DEFAULT_CACHE_CONTROL_MAX_AGE = 86_400

#: Access mode assumed when ``BLOB_ACCESS`` is unset. A store is created public
#: or private, the API rejects a write that asks for the other value, and the
#: mode also decides which hostname serves the file back.
DEFAULT_BLOB_ACCESS = ACCESS_PUBLIC

DEFAULT_TIMEOUT_SECONDS = 30

#: Identifies this backend to the Blob API and to the host that serves the bytes.
USER_AGENT = "project-nexus/1.0 (+django)"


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


def normalize_store_id(store_id):
    """Return a Blob store id without the ``store_`` prefix Vercel injects."""
    store_id = (store_id or "").strip()
    if store_id.startswith(STORE_ID_PREFIX):
        return store_id[len(STORE_ID_PREFIX) :]
    return store_id


def normalize_access(access):
    """Return a known access mode, treating anything else as ``public``.

    ``public`` is the safe default: it is what the store hosts that were created
    before the mode was a setting, and a wrong guess here is visible (a 404 on
    the site) rather than silent.
    """
    return ACCESS_PRIVATE if (access or "").strip().lower() == ACCESS_PRIVATE else ACCESS_PUBLIC


def blob_base_url(store_id, access=ACCESS_PUBLIC):
    """URL prefix a store serves files from, for its access mode."""
    store_id = normalize_store_id(store_id)
    if not store_id:
        return ""
    return BLOB_URL_TEMPLATE.format(store_id=store_id, access=normalize_access(access))


def public_base_url(token="", override="", *, store_id="", access=ACCESS_PUBLIC):
    """Return the URL prefix files of a Blob store are served from.

    The store is identified by ``store_id`` (OIDC connections) or by the id
    encoded in ``token`` (read-write token connections). The access mode picks
    the hostname, because a private store is not served from the ``.public.``
    host at all.
    """
    override = (override or "").strip().rstrip("/")
    if override:
        return override
    return blob_base_url(normalize_store_id(store_id) or token_store_id(token), access)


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
        token="",
        *,
        store_id="",
        oidc_token=None,
        api_url=DEFAULT_API_URL,
        api_version=DEFAULT_API_VERSION,
        timeout=DEFAULT_TIMEOUT_SECONDS,
        opener=urlopen,
        sleep=time.sleep,
    ):
        token = (token or "").strip()
        store_id = normalize_store_id(store_id) or token_store_id(token)
        if not token and store_id and oidc_token is None:
            oidc_token = current_oidc_token
        if not token and not (store_id and oidc_token):
            raise VercelBlobError(
                "Vercel Blob is not configured. Connect a store to the project in the Vercel "
                "dashboard (Storage -> Blob), which sets BLOB_STORE_ID, or set "
                "BLOB_READ_WRITE_TOKEN."
            )
        self.token = token
        self.store_id = store_id
        self.oidc_token = oidc_token
        self.api_url = (api_url or DEFAULT_API_URL).rstrip("/")
        self.api_version = str(api_version or DEFAULT_API_VERSION)
        self.timeout = timeout
        self._opener = opener
        self._sleep = sleep

    # ---------------------------------------------------------------- requests

    @property
    def uses_oidc(self):
        """True when requests are signed with the deployment's OIDC token."""
        return not self.token

    def _bearer_token(self):
        """Return the credential for the next request.

        An OIDC token lives for one invocation, so it is resolved per request
        rather than captured when the client is built.
        """
        if self.token:
            return self.token
        provider = self.oidc_token
        value = provider() if callable(provider) else provider
        value = (value or "").strip()
        if not value:
            raise VercelBlobError(MISSING_OIDC_TOKEN_MESSAGE)
        return value

    def _headers(self, extra=None):
        headers = {
            "authorization": f"Bearer {self._bearer_token()}",
            "x-api-version": self.api_version,
            "x-vercel-blob-store-id": self.store_id,
            "user-agent": USER_AGENT,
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

    def download(self, url, access=ACCESS_PUBLIC):
        """Return the bytes of a blob, signing the read when the store needs it.

        A private store serves its host only to a request carrying the store
        credential, which is the same bearer token that signs an upload: an
        OIDC identity token or the read-write token. Vercel's own client sends
        it for public blobs too, so the header is added whenever a credential
        can be resolved, and only its absence is fatal for a private read.
        """
        request = Request(url, headers=self._download_headers(access))
        try:
            with self._opener(request, timeout=self.timeout) as response:
                return response.read()
        except HTTPError as exc:
            if exc.code == 404:
                raise VercelBlobNotFound(f"No blob exists at {url}") from exc
            if exc.code in (401, 403):
                raise VercelBlobError(
                    f"Reading {url} was refused (HTTP {exc.code}). The store serves this host "
                    "only to a signed request, so the deployment's Blob credential is missing "
                    "or does not cover it.",
                    status=exc.code,
                ) from exc
            raise _api_error(exc.code, _read_error_body(exc), "GET", url) from exc
        except URLError as exc:
            raise VercelBlobError(f"Could not download {url}: {exc.reason}") from exc

    def _download_headers(self, access):
        """Headers for a blob read: the agent plus the credential when there is one."""
        headers = {"user-agent": USER_AGENT}
        try:
            token = self._bearer_token()
        except VercelBlobError:
            if normalize_access(access) == ACCESS_PRIVATE:
                raise
            # A public blob is readable anonymously, so a deployment with no
            # OIDC token for this invocation still gets its bytes.
            token = ""
        if token:
            headers["authorization"] = f"Bearer {token}"
        return headers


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
        store_id="",
        base_url="",
        api_url=DEFAULT_API_URL,
        add_random_suffix=True,
        cache_control_max_age=DEFAULT_CACHE_CONTROL_MAX_AGE,
        timeout=DEFAULT_TIMEOUT_SECONDS,
        client=None,
        oidc_token=None,
        access=DEFAULT_BLOB_ACCESS,
    ):
        # A Blob store has an access mode of its own (public or private) and
        # the API rejects a write that asks for the other one. The mode also
        # picks the hostname the store serves files from, and a private host
        # only answers a signed request, so reads need it as well.
        self.access = normalize_access(access)
        self.token = token
        self.store_id = normalize_store_id(store_id) or token_store_id(token)
        self.base_url = (
            base_url or public_base_url(token, store_id=self.store_id, access=self.access)
        ).rstrip("/")
        self.add_random_suffix = add_random_suffix
        self.cache_control_max_age = cache_control_max_age
        self._client = client or BlobApiClient(
            token,
            store_id=self.store_id,
            oidc_token=oidc_token,
            api_url=api_url,
            timeout=timeout,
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
            access=self.access,
        )
        pathname = result.get("pathname") or name
        return self._normalize(pathname)

    def _open(self, name, mode="rb"):
        try:
            body = self._client.download(self._url(name), self.access)
        except VercelBlobNotFound as exc:
            # Django's Storage contract is FileNotFoundError; the upload views
            # already treat OSError as a storage failure.
            raise FileNotFoundError(f"No blob exists at {name}") from exc
        return File(BytesIO(body), name=name)

    def delete(self, name):
        try:
            self._client.delete(self._url(name))
        except VercelBlobNotFound:
            return

    def exists(self, name):
        return bool(self._client.head(self._url(name)))

    def url(self, name):
        """The address a browser can load this file from.

        A public store answers anyone at its own host, so the link points there.
        A private store only answers a request signed with the store credential,
        and a visitor's browser cannot sign one — an ``<img src>`` pointed at the
        private host is a 401, which is how the home page came to show initials
        where the personnel photos were. So when the store is private and the
        application is the one serving media (``MEDIA_SERVED_BY_APP``, which
        ``conf/settings.py`` sets for exactly this configuration), the link is
        the ``MEDIA_URL`` path that ``conf/media_views.py`` answers by signing
        the read itself.

        Callers inside this class talk to the Blob API rather than to a browser
        and use :meth:`_url`, which is the store's own address in either mode.
        """
        if self.access == ACCESS_PRIVATE and self._media_served_by_app():
            from django.conf import settings

            prefix = str(settings.MEDIA_URL or "/media/").rstrip("/")
            return f"{prefix}/{quote(str(name).lstrip('/'))}"
        return self._url(name)

    @staticmethod
    def _media_served_by_app():
        """Whether this application answers ``MEDIA_URL`` requests itself."""
        from django.conf import settings

        return bool(getattr(settings, "MEDIA_SERVED_BY_APP", False))

    def size(self, name):
        metadata = self._client.head(self._url(name))
        if metadata is None:
            raise VercelBlobNotFound(f"No blob exists at {name}")
        return int(metadata.get("size") or 0)

    def get_modified_time(self, name):
        from datetime import datetime, timezone

        metadata = self._client.head(self._url(name))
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
