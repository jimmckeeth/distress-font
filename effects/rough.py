"""Rough edges, like TT2020 Style D. Uses GEGL.

GEGL is called as a library, because starting the gegl command takes ten times as long as the effect.
"""
import ctypes
import os
from functools import lru_cache
from xml.sax.saxutils import quoteattr

import numpy as np

SETTINGS = {
    "spread": (35, "roughness, in pixels at 625 pixels per em", 0, 60),
    "blur": (3.5, "smoothing, in pixels at 625 pixels per em", 0, 40),
}
INK_LIMITS = (0.6, 1.5)


def prepare():
    try:
        ctypes.CDLL("libgegl-0.4.so.0")
    except OSError:
        return "The rough effect needs the GEGL library. On Debian or Ubuntu: sudo apt install gegl"
    return None


class Rectangle(ctypes.Structure):
    _fields_ = [(field, ctypes.c_int) for field in ("x", "y", "width", "height")]


class Gegl:
    def __init__(self):
        os.environ["GEGL_THREADS"] = "1"  # the parallelism is one process per core
        self.gegl = ctypes.CDLL("libgegl-0.4.so.0")
        self.babl = ctypes.CDLL("libbabl-0.1.so.0")
        self.gobject = ctypes.CDLL("libgobject-2.0.so.0")
        self.gegl.gegl_node_new_from_xml.restype = ctypes.c_void_p
        self.gegl.gegl_node_new_from_xml.argtypes = [ctypes.c_char_p, ctypes.c_char_p]
        self.gegl.gegl_node_blit.restype = None
        self.gegl.gegl_node_blit.argtypes = [
            ctypes.c_void_p, ctypes.c_double, ctypes.POINTER(Rectangle),
            ctypes.c_void_p, ctypes.c_void_p, ctypes.c_int, ctypes.c_int]
        self.babl.babl_format.restype = ctypes.c_void_p
        self.babl.babl_format.argtypes = [ctypes.c_char_p]
        self.gobject.g_object_unref.argtypes = [ctypes.c_void_p]
        self.gegl.gegl_init(None, None)

    def run(self, path, size, operations):
        """Apply [(operation, parameters)] to a PNG. Return the brightness of each pixel, from 0 to 1."""
        width, height = size
        nodes = []
        for name, params in [("gegl:png-load", {"path": path}), *operations]:
            xml = "".join(f"<param name={quoteattr(k)}>{v}</param>" for k, v in params.items())
            nodes.insert(0, f"<node operation='{name}'><params>{xml}</params></node>")
        graph = self.gegl.gegl_node_new_from_xml(f"<gegl>{''.join(nodes)}</gegl>".encode(), b"/")
        if not graph:
            raise RuntimeError("GEGL rejected the effect")
        pixels = np.zeros((height, width), np.float32)
        self.gegl.gegl_node_blit(graph, 1.0, ctypes.byref(Rectangle(0, 0, width, height)),
                                 self.babl.babl_format(b"Y' float"), pixels.ctypes.data, width * 4, 0)
        self.gobject.g_object_unref(graph)
        if pixels[0, 0] < 0.99:  # the corner is always white
            raise RuntimeError("GEGL returned an unusable image")
        return pixels


load_gegl = lru_cache(Gegl)  # started once in each worker process, when first needed


def soften(path, size, seed, settings, strength):
    """Scatter the pixels twice, then blur."""
    spread, blur = round(settings["spread"] * strength), settings["blur"] * strength
    scatter = ("gegl:noise-spread", {"amount-x": spread, "amount-y": spread, "seed": seed})
    return load_gegl().run(path, size, [
        scatter, scatter,
        ("gegl:gaussian-blur", {"std-dev-x": blur, "std-dev-y": blur}),
    ])
