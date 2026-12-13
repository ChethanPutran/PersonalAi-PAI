"""File transfer on this device (see ``pai.transfer`` on the backend).

The backend sends ``transfer.upload`` (send one of MY files) or ``transfer.download`` (receive one). This device
applies its OWN rules: the Files plugin's folders (or the safe defaults), a size cap, a checksum on both ends, and
it never overwrites an existing file or makes a received file executable.
"""

from .handler import TransferHandler

__all__ = ["TransferHandler"]
