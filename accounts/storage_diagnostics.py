"""Translate file-storage exceptions into short, admin-readable reasons.

Both the Template Library views and ``manage.py check_file_storage`` need to
tell an administrator *why* an upload failed. "Check the storage settings" is
only useful once the provider's own error is known, because a rejected token
(401), an unknown store (404) and a rate limit (429) need different fixes.

Two providers are supported:

* **Vercel Blob** — errors are :class:`conf.blob_storage.VercelBlobError`
  instances carrying an HTTP ``status`` and the API's ``code``.
* **S3-compatible** — botocore raises ``ClientError``/``BotoCoreError`` with an
  error code and HTTP status.

botocore is imported lazily so the module works on deployments that only use
Vercel Blob.
"""

#: Advice keyed by a lowercase fragment of the provider error. The first match
#: wins, so specific fragments are listed before generic ones.
_FAILURE_HINTS = (
    (
        "invalid region",
        "S3_REGION_NAME does not match the bucket's region. Copy the region from the "
        "provider's dashboard and redeploy.",
    ),
    (
        "signaturedoesnotmatch",
        "The S3 access keys or the region do not match the bucket. Regenerate the key pair, "
        "paste both values again, and confirm S3_REGION_NAME.",
    ),
    (
        "invalidaccesskeyid",
        "S3_ACCESS_KEY_ID is not an access key of this bucket. Create or rotate the pair in "
        "the provider's dashboard.",
    ),
    (
        "oidc",
        "The deployment's short-lived identity token was missing or rejected. In Vercel open "
        "Storage -> Blob -> your store -> Connect Project, tick Production and Preview, then "
        "redeploy. Or set BLOB_READ_WRITE_TOKEN.",
    ),
    (
        "invalid token",
        "BLOB_READ_WRITE_TOKEN is not accepted by Vercel Blob. Copy it again from Vercel -> "
        "Storage -> Blob -> .env.local (a client token cannot upload).",
    ),
    (
        "token was rejected",
        "BLOB_READ_WRITE_TOKEN is invalid or belongs to another project. Copy the read-write "
        "token from Vercel -> Storage -> Blob and redeploy.",
    ),
    (
        "accessdenied",
        "The storage credentials were rejected. Confirm the S3 key pair (or the Blob token) "
        "belongs to this bucket and that the bucket exists.",
    ),
    (
        "nosuchbucket",
        "S3_BUCKET does not exist for this endpoint. Check the bucket name and that "
        "S3_ENDPOINT_URL points at the provider's API host.",
    ),
    (
        "store",
        "The Vercel Blob store was not found for this token. Create or reconnect the Blob "
        "store in the Vercel dashboard and redeploy.",
    ),
    (
        "too large",
        "The file is larger than the storage provider allows. Reduce it below MAX_UPLOAD_BYTES "
        "(4 MB by default, the Vercel request limit).",
    ),
    (
        "rate limit",
        "The storage provider is rate limiting uploads. Retry in a moment.",
    ),
    (
        "invalid endpoint",
        "S3_ENDPOINT_URL is malformed. It must contain only the API host and path, e.g. "
        "https://s3.us-east-1.amazonaws.com.",
    ),
    (
        "invalidendpoint",
        "S3_ENDPOINT_URL is malformed. It must contain only the API host and path, e.g. "
        "https://s3.us-east-1.amazonaws.com.",
    ),
    (
        "no address associated",
        "The storage host could not be resolved. Check S3_ENDPOINT_URL (or the Blob token) "
        "for a typo.",
    ),
    (
        "could not reach",
        "The storage endpoint could not be reached. Check the configured URL and that outbound "
        "HTTPS is allowed from the deployment.",
    ),
    (
        "timed out",
        "The storage endpoint did not respond in time. Retry; if it persists, check the "
        "provider's status page.",
    ),
)

#: HTTP-status advice for responses without a usable error body.
_STATUS_HINTS = {
    400: "The storage provider rejected the request as malformed. Re-run "
    "`python manage.py check_file_storage` to see which setting is wrong.",
    401: "The storage credentials were not accepted. Reconnect the Blob store to the project "
    "(Vercel -> Storage -> Blob -> Connect Project), re-copy BLOB_READ_WRITE_TOKEN, or check "
    "the S3 key pair, then redeploy.",
    403: "The storage provider rejected the credentials or the signature. Confirm the S3 key "
    "pair and S3_REGION_NAME, or re-copy the Blob token.",
    404: "The bucket or Blob store was not found. Check S3_BUCKET / S3_ENDPOINT_URL, or "
    "reconnect the Blob store.",
    413: "The file exceeds the provider's upload limit. Reduce it below MAX_UPLOAD_BYTES.",
    429: "The storage provider is rate limiting requests. Retry in a moment.",
    500: "The storage provider returned a server error. Retry in a few minutes.",
    503: "The storage provider is temporarily unavailable. Retry in a few minutes.",
}

_DEFAULT_HINT = (
    "Re-run `python manage.py check_file_storage` to see which part of the storage setup fails."
)


def describe_storage_exception(exc):
    """Return a one-line description such as ``SignatureDoesNotMatch (HTTP 403)``."""
    if exc is None:
        return ""

    status = _http_status(exc)
    code = _error_code(exc)
    detail = _shorten(_error_message(exc))

    if code:
        label = f"{code} (HTTP {status})" if status else code
    elif status:
        label = f"HTTP {status}"
    else:
        label = exc.__class__.__name__

    return f"{label}: {detail}" if detail else label


def storage_failure_hint(exc):
    """Return actionable advice for the given storage exception."""
    if exc is None:
        return _DEFAULT_HINT

    haystack = describe_storage_exception(exc).lower()
    for fragment, hint in _FAILURE_HINTS:
        if fragment in haystack:
            return hint

    status = _http_status(exc)
    if status in _STATUS_HINTS:
        return _STATUS_HINTS[status]

    return _DEFAULT_HINT


def _http_status(exc):
    """Best-effort HTTP status for a botocore or Blob API error."""
    status = getattr(exc, "status", None)
    if isinstance(status, int):
        return status
    response = getattr(exc, "response", None)
    if isinstance(response, dict):
        metadata = response.get("ResponseMetadata") or {}
        status = metadata.get("HTTPStatusCode")
        if isinstance(status, int):
            return status
    return None


def _error_code(exc):
    response = getattr(exc, "response", None)
    if isinstance(response, dict):
        error = response.get("Error") or {}
        return str(error.get("Code") or "")
    return str(getattr(exc, "code", "") or "")


def _error_message(exc):
    response = getattr(exc, "response", None)
    if isinstance(response, dict):
        error = response.get("Error") or {}
        message = error.get("Message")
        if message:
            return message
    return str(exc)


def _shorten(text, limit=200):
    text = " ".join(str(text or "").split())
    if len(text) <= limit:
        return text
    return text[: limit - 1].rstrip() + "…"
