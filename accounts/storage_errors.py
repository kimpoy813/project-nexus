"""Exception types that mean "the configured file storage failed".

The remote backends report failures through different exception trees:

* Vercel Blob (``conf.blob_storage``) raises ``VercelBlobError``, an ``OSError``;
* any S3-compatible backend raises botocore's ``ClientError``/``BotoCoreError``.

boto3 is optional in this project (Vercel deployments never install it), so the
botocore classes are looked up lazily and simply omitted when boto3 is absent.
Views import :data:`STORAGE_ERRORS` instead of importing botocore directly,
which is what previously made every module that touched storage unusable
without boto3.
"""

from django.core.exceptions import SuspiciousFileOperation

#: Local filesystem problems and Django's own path validation.
BASE_STORAGE_ERRORS = (OSError, SuspiciousFileOperation)


def _botocore_errors():
    try:
        from botocore.exceptions import BotoCoreError
        from botocore.exceptions import ClientError
    except ImportError:
        return ()
    return (BotoCoreError, ClientError)


#: Every exception type an upload view should treat as a storage failure.
STORAGE_ERRORS = BASE_STORAGE_ERRORS + _botocore_errors()
