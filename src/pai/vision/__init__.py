"""Image input for a vision model (see README.md). Server side only; the device never talks to a model."""

from pai.vision.images import sniff_image_type

__all__ = ["sniff_image_type"]
