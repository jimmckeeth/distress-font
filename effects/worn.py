"""Uneven ink, like a worn ribbon or a lightly struck key. Inspired by TT2020 Styles B and E. Uses SciPy."""
import numpy as np
from PIL import Image

from .shared import scipy_problem, smooth_noise

SETTINGS = {
    "bleed": (9.0, "how far the ink's edge can swell and shrink, in pixels at 625 pixels per em", 0, 20),
    "uneven": (0.3, "how much the inking varies across a letter", 0, 1),
    "patch": (45.0, "size of the light and heavy areas, in pixels", 8, 200),
    "gaps": (0.15, "how much ink is missing in flecks", 0, 1),
    "fleck": (4.0, "size of the flecks, in pixels", 1.5, 20),
    "grain": (0.12, "fine roughness of the edges", 0, 1),
}
INK_LIMITS = (0.35, 1.6)


def prepare():
    return scipy_problem("worn")


def flecks(rng, shape, size, patches):
    """Scattered spots from 0 to 1, with more of them where the inking is light."""
    from scipy import ndimage
    result = np.zeros(shape, np.float32)
    for scale in (0.6, 1, 1.7):
        radius = size * scale
        chance = 0.05 / radius ** 2 * np.clip(0.7 - patches, 0.1, None)
        points = (rng.random(shape, dtype=np.float32) < chance).astype(np.float32)
        points *= rng.uniform(0.5, 1.4, shape).astype(np.float32) * 2 * np.pi * radius ** 2
        result += ndimage.gaussian_filter(points, radius, truncate=3)
    return np.clip(result, 0, 1.2)


def soften(path, size, seed, settings, strength):
    """Blur the glyph, then vary how dark it is, so that the threshold gives thick, thin and missing parts."""
    from scipy import ndimage
    rng = np.random.default_rng(seed)
    with Image.open(path) as image:
        ink = 1 - np.asarray(image.convert("L"), np.float32) / 255
    ink = ndimage.gaussian_filter(ink, settings["bleed"] * strength, truncate=3)
    patches = smooth_noise(rng, ink.shape, settings["patch"])
    fine = smooth_noise(rng, ink.shape, 5)
    spots = flecks(rng, ink.shape, settings["fleck"], patches)
    # Multiplied, so that ink only varies where there is some. Flecks are ragged because of the grain.
    ink *= 1 + strength * (settings["uneven"] * patches + settings["grain"] * fine - settings["gaps"] * spots)
    # From an amount of ink to perceived brightness, so that half ink is 0.73 as in the other effects.
    return np.clip(1 - ink, 0, 1) ** (1 / 2.2)
