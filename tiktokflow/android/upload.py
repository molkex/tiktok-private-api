"""Backward-compat shim — moved to ``tiktokflow.api.upload``."""
from ..api.upload import *  # noqa: F401,F403

from ..api.upload import (  # noqa: F401
    _UPLOAD_ID_KEYS,
    _UPLOAD_URL_KEYS,
    _build_text,
    _chunking,
    _extract,
)
