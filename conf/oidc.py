"""The short-lived Vercel OIDC identity token, read per request.

A Vercel Blob store connected to a project through the dashboard no longer
hands the deployment a long-lived ``BLOB_READ_WRITE_TOKEN``.  It sets
``BLOB_STORE_ID`` instead and Vercel attaches a short-lived OIDC token to every
function invocation in the ``x-vercel-oidc-token`` request header -- the same
credential the official JavaScript client (``@vercel/blob``) signs with.

``conf/blob_storage`` has no request of its own, so this module makes the token
reachable from it.  The resolution order matches the JavaScript client:

1. the ``x-vercel-oidc-token`` header of the request being served (captured by
   :class:`OidcTokenMiddleware`),
2. ``VERCEL_OIDC_TOKEN`` (builds and local development),
3. the file named by ``VERCEL_OIDC_TOKEN_FILE``.

Nothing here imports Django, so ``manage.py check_file_storage`` and the unit
tests can use it directly.
"""

import os
from contextvars import ContextVar

#: Request header Vercel adds to every function invocation.
OIDC_TOKEN_HEADER = "x-vercel-oidc-token"

#: Environment variable Vercel sets during builds and local development.
OIDC_TOKEN_ENV = "VERCEL_OIDC_TOKEN"

#: Older deployments expose the token as a file instead of a variable.
OIDC_TOKEN_FILE_ENV = "VERCEL_OIDC_TOKEN_FILE"

#: The token of the request currently being served, set by the middleware.
_request_token = ContextVar("vercel_oidc_token", default="")


def current_oidc_token(env=None):
    """Return the OIDC token for the current request, or ``""``.

    ``env`` is any mapping, normally ``os.environ``; tests pass their own.
    """
    token = _request_token.get()
    if token:
        return token

    env = os.environ if env is None else env
    token = (env.get(OIDC_TOKEN_ENV) or "").strip()
    if token:
        return token

    path = (env.get(OIDC_TOKEN_FILE_ENV) or "").strip()
    if not path:
        return ""
    return _read_token_file(path)


def _read_token_file(path):
    """Return the token stored in ``path``, or ``""`` when it cannot be read."""
    try:
        with open(path, encoding="utf-8") as handle:
            return handle.read().strip()
    except OSError:
        return ""


class OidcTokenMiddleware:
    """Publish the request's ``x-vercel-oidc-token`` to the storage backend.

    Uploads happen deep inside Django's file-storage layer, which has no access
    to the request.  Storing the token in a context variable for the duration of
    the request keeps that interface unchanged; every other request simply
    leaves the variable empty and the endpoint variables still apply.
    """

    HEADER = OIDC_TOKEN_HEADER

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        token = (request.META.get("HTTP_X_VERCEL_OIDC_TOKEN") or "").strip()
        if not token:
            return self.get_response(request)

        reset = _request_token.set(token)
        try:
            return self.get_response(request)
        finally:
            _request_token.reset(reset)
