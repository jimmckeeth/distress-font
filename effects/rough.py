"""Rough edges, like TT2020 Style D. Uses SciPy."""
import numpy as np
from PIL import Image

from .shared import scipy_problem

SETTINGS = {
    "spread": (35, "roughness, in pixels at 625 pixels per em", 0, 60),
    "blur": (3.5, "smoothing, in pixels at 625 pixels per em", 0, 40),
}
INK_LIMITS = (0.6, 1.5)


def prepare():
    return scipy_problem("rough")


def soften(path, size, seed, settings, strength):
    """Scatter the pixels twice, then blur."""
    from scipy import ndimage
    rng = np.random.default_rng(seed)
    with Image.open(path) as image:
        ink = 1 - np.asarray(image.convert("L"), np.float32) / 255
    height, width = ink.shape
    # Pixels move up to half the spread, as in GEGL's noise-spread, which made TT2020 Style D.
    reach = (round(settings["spread"] * strength) + 1) // 2

    # Each pixel is copied from a random place nearby.
    angle = rng.uniform(-np.pi, np.pi, ink.shape)
    move_x = np.floor(np.sin(angle) * rng.integers(-reach, reach + 1, ink.shape)).astype(np.intp)
    move_y = np.floor(np.cos(angle) * rng.integers(-reach, reach + 1, ink.shape)).astype(np.intp)
    rows, columns = np.indices(ink.shape)
    origin = np.clip(rows + move_y, 0, height - 1) * width + np.clip(columns + move_x, 0, width - 1)
    # Both passes use the same moves.
    ink = ink.ravel()[origin.ravel()[origin]]

    ink = ndimage.gaussian_filter(ink, settings["blur"] * strength)
    # From an amount of ink to perceived brightness, so that half ink is 0.73 as in the other effects.
    return np.clip(1 - ink, 0, 1) ** (1 / 2.2)
