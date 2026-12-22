"""Helpers for the effects that use SciPy."""
import numpy as np


def scipy_problem(effect):
    """What prepare() should return for an effect that needs SciPy."""
    try:
        import scipy.ndimage  # noqa: F401  (loaded here because it is slow, and not every effect needs it)
    except ImportError:
        return f"The {effect} effect needs SciPy: .venv/bin/pip install -r requirements.txt"
    return None


def smooth_noise(rng, shape, size):
    """Random hills and valleys about `size` pixels across, mostly from -1 to 1."""
    from scipy import ndimage
    # Made small and enlarged, because blurring by a large amount is slow.
    step = max(1, size / 6)
    small = rng.standard_normal([int(n / step) + 8 for n in shape], dtype=np.float32)
    small = ndimage.gaussian_filter(small, size / step / 3)
    small /= small.std() * 1.6
    if step == 1:
        return small[:shape[0], :shape[1]]
    return ndimage.affine_transform(small, [1 / step] * 2, offset=2, output_shape=shape, order=1)
