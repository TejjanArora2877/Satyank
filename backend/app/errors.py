import uuid
import logging

logger = logging.getLogger(__name__)


class UserFacingError(ValueError):
    """
    An error whose message is written for the teacher and is safe to show as-is
    (validation problems such as an empty file or an unsafe ZIP archive).
    Subclasses ValueError so existing `except ValueError` handling keeps working.
    """


def public_error_message(exc: BaseException, summary: str) -> str:
    """
    Message for an API response or a stored status field.

    A UserFacingError is shown unchanged. Any other exception may contain internal
    details (file paths, library internals), so the client gets `summary` plus a short
    reference id, and the full exception is logged under the same id.
    """
    if isinstance(exc, UserFacingError):
        return str(exc)
    ref = uuid.uuid4().hex[:8]
    logger.error(f"[error-ref {ref}] {summary}: {exc!r}", exc_info=exc)
    return f"{summary} (reference {ref}; details are in the server log)."
