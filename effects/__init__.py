"""The effects. Each one is a module here with:

SETTINGS     {name: (default, help, lowest, highest)}; names must be unique across the effects
INK_LIMITS   (least, most) ink compared with the source. Outside them, a glyph gets a weaker effect
prepare()    loads what the effect needs. Return a message if something is missing
soften(path, size, seed, settings, strength)
             takes the PNG of a glyph, black on white, and returns the brightness of each pixel as a
             float array: 0 is black, 1 is white, and the outer edge must stay white. A strength
             below 1 asks for a weaker effect. The same arguments must give the same result.

The caller applies the threshold. Brightness is perceptual (sRGB-like), so half ink
is about 0.73, and the threshold setting means the same for every effect.
"""
from . import halftone, rough, worn

EFFECTS = {"rough": rough, "worn": worn, "halftone": halftone}
EFFECT_SETTINGS = {key: (name, *setting) for name, effect in EFFECTS.items()
                   for key, setting in effect.SETTINGS.items()}
