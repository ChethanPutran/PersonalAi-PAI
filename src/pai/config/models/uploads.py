"""``uploads:`` settings (pai.documents.uploads): how much a user may keep in uploaded files (ISS-0444).

The per-file cap (25 MB) is fixed in code because the upload route's body limit is set when the app is built; these
two bound what one account can do to the server's disk and to its event loop. Changing them needs a restart.
"""

from pydantic import BaseModel, Field

MIB = 1024 * 1024


class UploadsConfig(BaseModel):
    """Per-user limits on files uploaded to the backend (documents)."""

    # All of one user's uploaded files together (bytes). An upload or edit that would go past it is refused with 409.
    max_bytes_per_user: int = Field(default=1024 * MIB, ge=MIB)
    # Uploads of one user being written at the same time; one more is refused with 429 until one finishes.
    max_concurrent_per_user: int = Field(default=2, ge=1, le=16)
