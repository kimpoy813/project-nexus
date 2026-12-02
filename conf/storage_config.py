"""Validation and normalization for the uploaded-file storage settings.

Uploaded media does not belong on a Vercel function's filesystem: the sandbox is
read-only apart from ``/tmp`` and is discarded after the request.  Production
therefore stores files in **Vercel Blob** (the platform's own object store) or,
optionally, in any **S3-compatible** bucket.

Vercel connects a Blob store to a project in one of two ways, and both are
supported here:

* **OIDC** (what the dashboard does today): Vercel sets ``BLOB_STORE_ID`` and
  signs each request with a short-lived identity token, so no long-lived secret
  exists in the project's environment variables.
* **Read-write token** (older connections): ``BLOB_READ_WRITE_TOKEN`` holds a
  ``vercel_blob_rw_<store>_<secret>`` credential.

Most "the file could not be uploaded" reports come from a handful of setting
problems:

* ``BLOB_READ_WRITE_TOKEN`` copied with a trailing newline, or a *client* token
  pasted where a read-write token is required, so the upload is rejected,
* an S3 endpoint copied with a bucket name or the documentation placeholder
  still in it,
* API keys (JWTs) pasted where S3 access keys belong,
* a public base URL that does not match the store, so files upload but every
  link 404s.

Every value is stripped and checked here *before* a backend is selected, so a
half-configured store blocks uploads with an actionable message instead of
silently accepting files that disappear.  The module deliberately has no Django
imports: it is reused by ``manage.py check_file_storage`` and unit-tested
directly.
"""

from dataclasses import dataclass
from urllib.parse import urlparse

#: Providers this project supports.
PROVIDER_LOCAL = "local"
PROVIDER_VERCEL = "vercel"
PROVIDER_S3 = "s3"

#: Vercel Blob token formats (see https://vercel.com/docs/vercel-blob).
READ_WRITE_TOKEN_PREFIX = "vercel_blob_rw_"
CLIENT_TOKEN_PREFIX = "vercel_blob_client_"

#: Environment variables that configure Vercel Blob.  Either one is enough:
#: the token carries the credential, the store id relies on Vercel's OIDC.
BLOB_TOKEN_ENV = "BLOB_READ_WRITE_TOKEN"
BLOB_STORE_ID_ENV = "BLOB_STORE_ID"

#: How the Blob API is authenticated.
AUTH_READ_WRITE_TOKEN = "token"
AUTH_OIDC = "oidc"

#: Prefix Vercel puts on the store id it injects; the API wants it without.
BLOB_STORE_ID_PREFIX = "store_"

#: Hostname suffix of a Vercel Blob store. The access mode sits in front of it:
#: a store created private serves its files from ``<store>.private.blob...``,
#: and that host only answers a request signed with the store credential.
BLOB_HOST_SUFFIX = ".blob.vercel-storage.com"

#: Environment variable holding the store's access mode, and its two values.
BLOB_ACCESS_ENV = "BLOB_ACCESS"
ACCESS_PUBLIC = "public"
ACCESS_PRIVATE = "private"

#: Credentials that satisfy the Vercel provider, in either form.
REQUIRED_VERCEL_ENV = (BLOB_TOKEN_ENV, BLOB_STORE_ID_ENV)
REQUIRED_S3_ENV = (
    "S3_BUCKET",
    "S3_ACCESS_KEY_ID",
    "S3_SECRET_ACCESS_KEY",
)

#: Default region for S3-compatible providers that do not report one.
DEFAULT_S3_REGION = "us-east-1"

#: Fragments that only ever appear in documentation placeholders.
PLACEHOLDER_FRAGMENTS = (
    "project_ref",
    "your-project",
    "your-store",
    "your-bucket",
    "your-access-key",
    "your-secret-key",
    "your-domain",
    "changeme",
    "example.com",
)

#: Values that mean "the region was not copied from the dashboard".
PLACEHOLDER_REGIONS = ("project_region", "your-region", "region")

#: Names an operator may put in MEDIA_STORAGE_BACKEND.
PROVIDER_ALIASES = {
    "": "auto",
    "auto": "auto",
    "vercel": PROVIDER_VERCEL,
    "blob": PROVIDER_VERCEL,
    "vercel-blob": PROVIDER_VERCEL,
    "vercel_blob": PROVIDER_VERCEL,
    "s3": PROVIDER_S3,
    "aws": PROVIDER_S3,
    "r2": PROVIDER_S3,
    "cloudflare": PROVIDER_S3,
    "minio": PROVIDER_S3,
    "supabase": PROVIDER_S3,
    "local": PROVIDER_LOCAL,
    "filesystem": PROVIDER_LOCAL,
    "fs": PROVIDER_LOCAL,
}


@dataclass(frozen=True)
class StorageConfig:
    """Normalized media-storage settings plus validation results."""

    provider: str = PROVIDER_LOCAL
    requested_provider: str = ""
    missing_env_vars: tuple = ()
    errors: tuple = ()
    warnings: tuple = ()

    # Vercel Blob
    blob_token: str = ""
    blob_store_id: str = ""
    blob_public_url: str = ""
    blob_auth: str = ""
    blob_access: str = ACCESS_PUBLIC

    # S3-compatible
    bucket: str = ""
    endpoint_url: str = ""
    region_name: str = DEFAULT_S3_REGION
    access_key: str = ""
    secret_key: str = ""
    public_url: str = ""
    addressing_style: str = "virtual"

    @property
    def is_usable(self):
        """True when the remote backend can be selected safely."""
        return not self.errors

    @property
    def is_remote(self):
        return self.provider in (PROVIDER_VERCEL, PROVIDER_S3)

    @property
    def blob_uses_oidc(self):
        """True when the store is authenticated by Vercel's OIDC token."""
        return self.provider == PROVIDER_VERCEL and self.blob_auth == AUTH_OIDC

    @property
    def is_publicly_readable(self):
        """True when a browser can fetch a stored file straight from its URL.

        A private Blob store serves its hostname only to a signed request, so
        the links this configuration produces are not readable by a visitor and
        the application has to stream the bytes itself.
        """
        return not (self.provider == PROVIDER_VERCEL and self.blob_access == ACCESS_PRIVATE)

    @property
    def public_base_url(self):
        """URL prefix the generated file links are built from."""
        if self.provider == PROVIDER_VERCEL:
            return self.blob_public_url
        return self.public_url

    @property
    def custom_domain(self):
        """Host + path form django-storages expects for ``custom_domain``."""
        if not self.public_url:
            return ""
        parsed = urlparse(self.public_url)
        return f"{parsed.netloc}{parsed.path}".rstrip("/")

    @property
    def public_url_scheme(self):
        if not self.public_url:
            return "https:"
        return f"{urlparse(self.public_url).scheme}:"


def build_storage_config(env):
    """Validate the environment and return the normalized storage settings.

    ``env`` is any mapping, normally ``os.environ``.  The provider is chosen in
    this order: ``MEDIA_STORAGE_BACKEND`` when it names one, then Vercel Blob
    (``BLOB_READ_WRITE_TOKEN`` or ``BLOB_STORE_ID``), then S3 (``S3_BUCKET``),
    then local disk.
    """
    warnings = []
    requested = _provider_key(env, warnings)

    if requested == PROVIDER_VERCEL or (requested == "auto" and _blob_configured(env)):
        return _build_vercel(env, requested=requested, warnings=warnings)
    if requested == PROVIDER_S3 or (requested == "auto" and _clean(env.get("S3_BUCKET"))):
        return _build_s3(env, requested=requested, warnings=warnings)
    if requested == PROVIDER_LOCAL:
        return _build_local(env, requested=requested, warnings=warnings)

    # Automatic selection found no remote configuration. Report why, because a
    # deployment that silently writes to /tmp loses every upload.
    if _blob_configured(env):
        return _build_vercel(env, requested=requested, warnings=warnings)
    if _clean(env.get("S3_BUCKET")):
        return _build_s3(env, requested=requested, warnings=warnings)
    return _build_local(env, requested=requested, warnings=warnings)


def _blob_configured(env):
    """True when either way of connecting a Blob store is present."""
    return bool(_clean(env.get(BLOB_TOKEN_ENV)) or _clean(env.get(BLOB_STORE_ID_ENV)))


def _provider_key(env, warnings):
    """Return the requested provider, warning instead of crashing on a typo."""
    raw = _clean(env.get("MEDIA_STORAGE_BACKEND")).lower()
    if raw in PROVIDER_ALIASES:
        return PROVIDER_ALIASES[raw]
    warnings.append(
        f"MEDIA_STORAGE_BACKEND='{raw}' is not a known provider, so the backend was chosen "
        "automatically. Use 'vercel' (Vercel Blob), 's3' (any S3-compatible bucket) or 'local'."
    )
    return "auto"


def _build_vercel(env, *, requested, warnings):
    """Validate a Vercel Blob store connected with a token or with OIDC."""
    token = _clean(env.get(BLOB_TOKEN_ENV))
    store_id = _store_id(token) or _store_id_env(env)

    if not token and not store_id:
        return _missing_blob_credentials(requested=requested, warnings=warnings)

    errors = _blob_token_errors(token) if token else _blob_store_id_errors(store_id)
    if token and _clean(env.get(BLOB_STORE_ID_ENV)):
        warnings.append(
            "BLOB_STORE_ID and BLOB_READ_WRITE_TOKEN are both set; the read-write token is "
            "used. Revoke the token in the Blob dashboard once the OIDC connection is trusted."
        )

    access, access_errors = _validate_blob_access(_clean(env.get(BLOB_ACCESS_ENV)))
    errors.extend(access_errors)

    public_url, public_errors, public_warnings = _validate_blob_public_url(
        _clean(env.get("BLOB_PUBLIC_BASE_URL")), store_id=store_id, access=access
    )
    errors.extend(public_errors)
    warnings.extend(public_warnings)

    if _clean(env.get("USE_SUPABASE_STORAGE")).lower() in {"1", "true", "yes", "on"}:
        warnings.append(
            "USE_SUPABASE_STORAGE is still set, but Supabase storage settings are no longer "
            "read. Remove the variable once the Vercel Blob store is connected."
        )

    return StorageConfig(
        provider=PROVIDER_VERCEL,
        requested_provider=requested,
        blob_token=token,
        blob_store_id=store_id,
        blob_public_url=public_url,
        blob_auth=AUTH_READ_WRITE_TOKEN if token else AUTH_OIDC,
        blob_access=access,
        errors=tuple(errors),
        warnings=tuple(warnings),
    )


def _missing_blob_credentials(*, requested, warnings):
    """Report a Vercel provider that has no store connected at all."""
    return StorageConfig(
        provider=PROVIDER_VERCEL,
        requested_provider=requested,
        missing_env_vars=tuple(REQUIRED_VERCEL_ENV),
        errors=(
            "Vercel Blob is the media backend but neither BLOB_STORE_ID nor "
            "BLOB_READ_WRITE_TOKEN is set. In the Vercel dashboard open Storage -> Blob, "
            "connect a store to this project (Production and Preview), then redeploy so "
            "Vercel injects the store variables.",
        ),
        warnings=tuple(warnings),
    )


def _blob_store_id_errors(store_id):
    """Return the problems with a standalone ``BLOB_STORE_ID`` value."""
    if _is_placeholder(store_id):
        return [
            "BLOB_STORE_ID still contains a documentation placeholder. Copy the id from "
            "Vercel -> Storage -> Blob, or reconnect the store to the project."
        ]
    return []


def _blob_token_errors(token):
    """Return the problems with a ``BLOB_READ_WRITE_TOKEN`` value."""
    if _is_placeholder(token):
        return [
            "BLOB_READ_WRITE_TOKEN still contains a documentation placeholder. Copy the real "
            "token from Vercel -> Storage -> Blob -> .env.local."
        ]
    if token.startswith(CLIENT_TOKEN_PREFIX):
        return [
            "BLOB_READ_WRITE_TOKEN is a client token, which can only read blobs. Use the "
            "read-write token (vercel_blob_rw_...) so uploads and deletes are allowed."
        ]
    if not token.startswith(READ_WRITE_TOKEN_PREFIX):
        return [
            "BLOB_READ_WRITE_TOKEN does not look like a Vercel Blob token. Expected a value "
            "starting with 'vercel_blob_rw_'."
        ]
    if not _store_id(token):
        return [
            "BLOB_READ_WRITE_TOKEN is missing its store id (the value between 'vercel_blob_rw_' "
            "and the secret). Copy the whole token again."
        ]
    return []


def _build_s3(env, *, requested, warnings):
    bucket = _clean(env.get("S3_BUCKET") or env.get("AWS_STORAGE_BUCKET_NAME"))
    access_key = _clean(env.get("S3_ACCESS_KEY_ID") or env.get("AWS_ACCESS_KEY_ID"))
    secret_key = _clean(env.get("S3_SECRET_ACCESS_KEY") or env.get("AWS_SECRET_ACCESS_KEY"))
    endpoint = _clean(env.get("S3_ENDPOINT_URL") or env.get("AWS_S3_ENDPOINT_URL"))
    region = _clean(env.get("S3_REGION_NAME") or env.get("AWS_S3_REGION_NAME")).lower()
    public_url = _clean(env.get("S3_PUBLIC_URL")).rstrip("/")
    addressing_style = _clean(env.get("S3_ADDRESSING_STYLE")).lower() or "virtual"

    errors = []
    values = {
        "S3_BUCKET": bucket,
        "S3_ACCESS_KEY_ID": access_key,
        "S3_SECRET_ACCESS_KEY": secret_key,
    }
    missing = [name for name in REQUIRED_S3_ENV if not values.get(name)]
    if not bucket and not access_key:
        # Nothing was configured at all; fall back to local storage and explain.
        return StorageConfig(
            provider=PROVIDER_LOCAL,
            requested_provider=requested,
            missing_env_vars=tuple(REQUIRED_S3_ENV),
            warnings=tuple(
                warnings
                + [
                    "S3 storage was requested but S3_BUCKET and S3_ACCESS_KEY_ID are empty, so "
                    "uploads go to the local filesystem instead."
                ]
            ),
        )
    if missing:
        errors.append(
            f"S3 storage is enabled but is missing: {', '.join(missing)}. Set these deployment "
            "environment variables and redeploy before uploading files."
        )
        return StorageConfig(
            provider=PROVIDER_S3,
            requested_provider=requested,
            missing_env_vars=tuple(missing),
            errors=tuple(errors),
            warnings=tuple(warnings),
        )

    bucket_error = _validate_bucket(bucket)
    if bucket_error:
        errors.append(bucket_error)

    endpoint, endpoint_errors = _validate_endpoint(endpoint)
    errors.extend(endpoint_errors)

    if not region:
        region = DEFAULT_S3_REGION
        warnings.append(
            "S3_REGION_NAME is not set, so the client signs with "
            f"{DEFAULT_S3_REGION}. Most S3-compatible providers require the region they were "
            "created in; copy it from the provider's dashboard if uploads fail with "
            "'Invalid Region' or 'SignatureDoesNotMatch'."
        )
    elif region in PLACEHOLDER_REGIONS:
        errors.append(
            f"S3_REGION_NAME is still the placeholder value '{region}'. Copy the bucket's real "
            "region."
        )

    errors.extend(_validate_credentials(access_key, secret_key, bucket))

    if addressing_style not in ("path", "virtual"):
        errors.append(
            f"S3_ADDRESSING_STYLE='{addressing_style}' is not supported. Use 'path' (most "
            "S3-compatible providers) or 'virtual' (AWS S3)."
        )
        addressing_style = "path"
    elif endpoint and addressing_style == "virtual":
        warnings.append(
            "S3_ENDPOINT_URL is set together with S3_ADDRESSING_STYLE=virtual. Provider "
            "endpoints usually require 'path' addressing; switch it if uploads fail with a "
            "DNS or 404 error."
        )

    public_url, public_errors, public_warnings = _validate_s3_public_url(public_url, bucket=bucket)
    errors.extend(public_errors)
    warnings.extend(public_warnings)

    return StorageConfig(
        provider=PROVIDER_S3,
        requested_provider=requested,
        bucket=bucket,
        endpoint_url=endpoint,
        region_name=region,
        access_key=access_key,
        secret_key=secret_key,
        public_url=public_url,
        addressing_style=addressing_style,
        errors=tuple(errors),
        warnings=tuple(warnings),
    )


def _build_local(env, *, requested, warnings):
    warnings = list(warnings)
    if _is_serverless(env):
        warnings.append(
            "Uploads are stored on the local filesystem, which is read-only apart from /tmp on "
            "Vercel and is discarded after the request. Connect a Blob store (BLOB_STORE_ID or "
            "BLOB_READ_WRITE_TOKEN) or set the S3_* variables before uploading real files."
        )
    return StorageConfig(
        provider=PROVIDER_LOCAL, requested_provider=requested, warnings=tuple(warnings)
    )


def _clean(value):
    value = (value or "").strip()
    if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
        value = value[1:-1].strip()
    return value


def _is_placeholder(value):
    lowered = value.lower()
    return any(fragment in lowered for fragment in PLACEHOLDER_FRAGMENTS)


def _is_serverless(env):
    return bool((env.get("VERCEL") or "").strip()) or (
        (env.get("SERVERLESS") or "").strip().lower() in {"1", "true", "yes", "on"}
    )


def _store_id(token):
    """Return the store id encoded in a ``vercel_blob_rw_<store>_<secret>`` token."""
    parts = token.split("_")
    return parts[3] if len(parts) >= 4 else ""


def _store_id_env(env):
    """Return the normalized ``BLOB_STORE_ID``, the credential OIDC uploads use.

    Vercel injects the id as ``store_<id>``; the Blob API and the public URL
    both use it without the prefix.
    """
    value = _clean(env.get(BLOB_STORE_ID_ENV))
    if value.startswith(BLOB_STORE_ID_PREFIX):
        value = value[len(BLOB_STORE_ID_PREFIX) :]
    return value


def _validate_blob_access(value):
    """Return ``(access, errors)`` for ``BLOB_ACCESS``.

    The mode is a property of the store, fixed when it was created, so a value
    that is neither ``public`` nor ``private`` is a typo that would send writes
    to the wrong hostname. It is reported rather than guessed at.
    """
    if not value:
        return ACCESS_PUBLIC, []
    if value.lower() in (ACCESS_PUBLIC, ACCESS_PRIVATE):
        return value.lower(), []
    return ACCESS_PUBLIC, [
        f"BLOB_ACCESS ('{value}') must be 'public' or 'private' - the access mode the Blob "
        "store was created with. 'public' was assumed."
    ]


def _validate_blob_public_url(value, *, store_id, access=ACCESS_PUBLIC):
    """Return ``(public_url, errors, warnings)`` for a Vercel Blob store."""
    default = f"https://{store_id}.{access}{BLOB_HOST_SUFFIX}" if store_id else ""

    if not store_id:
        return "", [], []

    if not value:
        return default, [], []

    parsed = urlparse(value)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        return default, [
            "BLOB_PUBLIC_BASE_URL is not a valid URL "
            f"('{value}'). It must look like {default}."
        ], []

    clean_value = f"{parsed.scheme}://{parsed.netloc}{parsed.path}".rstrip("/")
    warnings = []
    if parsed.scheme != "https":
        warnings.append(
            "BLOB_PUBLIC_BASE_URL does not use https. Vercel Blob is served over HTTPS only."
        )
    if not (parsed.hostname or "").endswith(BLOB_HOST_SUFFIX):
        warnings.append(
            "BLOB_PUBLIC_BASE_URL does not point at a *.blob.vercel-storage.com host. "
            "That is only correct when the store is served through a custom domain."
        )
    return clean_value, [], warnings


def _validate_bucket(bucket):
    if any(char.isspace() for char in bucket) or "://" in bucket or "/" in bucket:
        return (
            f"S3_BUCKET ('{bucket}') is not a bucket name. Use the plain bucket name only, "
            "e.g. nexus-media."
        )
    if _is_placeholder(bucket):
        return (
            f"S3_BUCKET ('{bucket}') still contains a placeholder. Use the exact bucket name "
            "from the provider's dashboard."
        )
    return ""


def _validate_endpoint(endpoint):
    """Return ``(normalized_endpoint, errors)``."""
    if not endpoint:
        return "", []

    if _is_placeholder(endpoint):
        return endpoint, [
            "S3_ENDPOINT_URL still contains a documentation placeholder "
            f"('{endpoint}'). Replace it with the endpoint shown by the provider."
        ]

    parsed = urlparse(endpoint)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        return endpoint, [
            "S3_ENDPOINT_URL is not a valid URL "
            f"('{endpoint}'). It must start with https:// and contain only the API host and "
            "path, e.g. https://s3.us-east-1.amazonaws.com."
        ]
    if parsed.query or "#" in endpoint:
        return endpoint, [
            "S3_ENDPOINT_URL must not contain a query string or fragment. Put credentials in "
            "S3_ACCESS_KEY_ID / S3_SECRET_ACCESS_KEY instead."
        ]

    path = parsed.path.rstrip("/")
    segments = [segment for segment in path.split("/") if segment]
    if len(segments) > 1:
        return endpoint, [
            "S3_ENDPOINT_URL contains more than one path segment "
            f"('{path}'). Do not append the bucket name to the endpoint; put the bucket in "
            "S3_BUCKET instead."
        ]
    return f"{parsed.scheme}://{parsed.netloc}{path}".rstrip("/"), []


def _validate_credentials(access_key, secret_key, bucket):
    errors = []
    if _looks_like_jwt(access_key) or _looks_like_jwt(secret_key):
        errors.append(
            "S3_ACCESS_KEY_ID/S3_SECRET_ACCESS_KEY contain a JSON Web Token (an API key from a "
            "dashboard), which is not valid for the S3 protocol. Create an S3 access key pair "
            "with the provider."
        )
    elif access_key == secret_key:
        errors.append(
            "S3_ACCESS_KEY_ID and S3_SECRET_ACCESS_KEY are identical. Paste the access key id "
            "and the secret key from the same pair."
        )
    elif bucket and access_key == bucket:
        errors.append(
            "S3_ACCESS_KEY_ID is set to the bucket name. Use the bucket's access key id instead."
        )
    return errors


def _validate_s3_public_url(public_url, *, bucket):
    """Return ``(public_url, errors, warnings)`` for the file-link base URL."""
    if not public_url:
        return "", [], [
            "S3_PUBLIC_URL is not set, so MEDIA_URL stays /media/ and generated file links will "
            "not resolve. Set it to the bucket's public base URL (or a CDN domain) to serve "
            "downloads."
        ]

    parsed = urlparse(public_url)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        return public_url, [
            "S3_PUBLIC_URL is not a valid URL "
            f"('{public_url}'). It must look like https://cdn.example.org/<bucket>."
        ], []

    clean_value = f"{parsed.scheme}://{parsed.netloc}{parsed.path}".rstrip("/")
    url_bucket = parsed.path.rstrip("/").rsplit("/", 1)[-1]
    if url_bucket and url_bucket != bucket:
        return clean_value, [
            "S3_PUBLIC_URL points at bucket "
            f"'{url_bucket}' but S3_BUCKET is '{bucket}'. Uploads would be saved to one bucket "
            "while every download link points at another; make the two values match."
        ], []
    return clean_value, [], []


def _looks_like_jwt(value):
    return value.startswith("eyJ") and value.count(".") == 2
