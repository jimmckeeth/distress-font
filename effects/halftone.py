"""Dots that shrink where there is less ink, like a picture in a newspaper. Inspired by TT2020 Style F. Uses SciPy."""
import numpy as np
from PIL import Image

from .shared import scipy_problem, smooth_noise

SETTINGS = {
    "cell": (11.0, "distance between dots, in pixels at 625 pixels per em", 8, 60),
    "angle": (45.0, "angle of the rows of dots, in degrees", 0, 90),
    "tone": (0.9, "darkness, and so the size of the dots", 0.5, 1.5),
    "spill": (8.0, "how far the dots spread past the edge of a letter, in pixels", 0, 15),
    "fade": (0.4, "how much of the ink fades away", 0, 1),
    "fade_size": (110.0, "size of the faded areas, in pixels", 20, 300),
}
INK_LIMITS = (0.35, 1.6)


def prepare():
    return scipy_problem("halftone")


def soften(path, size, seed, settings, strength):
    """Fade and blur the glyph, then compare it with a pattern of hills, so that the threshold gives dots."""
    from scipy import ndimage
    rng = np.random.default_rng(seed)
    with Image.open(path) as image:
        ink = 1 - np.asarray(image.convert("L"), np.float32) / 255

    # Blurred before and after the fading, so that strokes get narrower as they fade.
    spill = settings["spill"] * strength
    ink = ndimage.gaussian_filter(ink, spill)
    keep = 1.1 - settings["fade"] * strength * (0.6 + 1.2 * smooth_noise(rng, ink.shape, settings["fade_size"]))
    ink = np.clip((ink * np.clip(keep, 0, 1.1) - 0.2) * 2, 0, 1)
    ink = ndimage.gaussian_filter(ink, spill)
    ink *= settings["tone"]

    # Each version starts at a random place in the pattern, so that the dots fall differently.
    start_u, start_v = rng.uniform(0, 2 * np.pi, 2)
    y, x = np.indices(ink.shape, np.float32)
    angle, scale = np.radians(settings["angle"]), 2 * np.pi / settings["cell"]
    u = (x * np.cos(angle) + y * np.sin(angle)) * scale + start_u
    v = (y * np.cos(angle) - x * np.sin(angle)) * scale + start_v
    screen = 0.5 - (np.cos(u) + np.cos(v)) / 4  # 0 in the middle of a dot, 1 between the dots

    # The second part keeps the paper white, where the middle of a dot would otherwise be half ink.
    ink = np.minimum(0.5 + ink - screen, ink * 10)
    # From an amount of ink to perceived brightness, so that half ink is 0.73 as in the other effects.
    return (np.clip(1 - ink, 0, 1) ** (1 / 2.2)).astype(np.float32)
