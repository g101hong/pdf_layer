"""Colour handling: convert the parser's colour signatures to display RGB (no PyMuPDF).

Supports DeviceGray / DeviceRGB / DeviceCMYK and ICCBased colour spaces (via Pillow ImageCms).
Unknown spaces (Pattern, Separation, ...) fall back to mid-grey and are reported in `warnings`.
"""
import io
from PIL import Image, ImageCms

_SRGB = None


def _srgb():
    global _SRGB
    if _SRGB is None:
        _SRGB = ImageCms.createProfile("sRGB")
    return _SRGB


def _f(tok):
    try:
        return float(tok)
    except Exception:
        return None


class ColorTable:
    def __init__(self, pdf, page, colors):
        """colors: ParseResult.colors -> list[(colourspace name bytes, tuple(operand bytes))]"""
        self.warnings = []
        self.rgb = []                         # id -> (r,g,b) 0..255
        cs_res = {}
        try:
            res = page.Resources
            if "/ColorSpace" in res:
                for k, v in res.ColorSpace.items():
                    cs_res[str(k)] = v
        except Exception:
            pass
        self._icc = {}
        for cid, (cs, comps) in enumerate(colors):
            self.rgb.append(self._convert(cs, comps, cs_res))

    # -------------------------------------------------------------- internals
    def _icc_transform(self, key, stream):
        if key in self._icc:
            return self._icc[key]
        n = int(stream.get("/N", 3))
        try:
            prof = ImageCms.ImageCmsProfile(io.BytesIO(stream.read_bytes()))
            mode = {1: "L", 3: "RGB", 4: "CMYK"}[n]
            tr = ImageCms.buildTransformFromOpenProfiles(prof, _srgb(), mode, "RGB",
                                                         renderingIntent=ImageCms.Intent.RELATIVE_COLORIMETRIC)
            self._icc[key] = (n, mode, tr)
        except Exception as e:                     # broken profile -> treat as device space
            self.warnings.append(f"ICC profile {key} unusable ({e}); using device fallback")
            self._icc[key] = (n, None, None)
        return self._icc[key]

    def _device(self, n, v):
        if n == 1:
            g = round(v[0] * 255); return (g, g, g)
        if n == 3:
            return tuple(round(max(0, min(1, x)) * 255) for x in v)
        c, m, y, k = v
        return tuple(round(255 * (1 - min(1, a + k))) for a in (c, m, y))

    def _convert(self, cs, comps, cs_res):
        name = cs.decode("latin1")
        vals = [_f(t) for t in comps]
        if comps and comps[0] == b"init":
            vals = None
        if name in ("DeviceGray", "G"):
            return self._device(1, vals or [0.0])
        if name in ("DeviceRGB", "RGB"):
            return self._device(3, vals or [0.0, 0.0, 0.0])
        if name in ("DeviceCMYK", "CMYK"):
            return self._device(4, vals or [0.0, 0.0, 0.0, 1.0])
        spec = cs_res.get(name)
        if spec is not None:
            try:
                if str(spec[0]) == "/ICCBased":
                    n, mode, tr = self._icc_transform(name, spec[1])
                    v = vals if vals and None not in vals else [0.0] * n
                    v = v[:n] + [0.0] * (n - len(v))
                    if tr is None:
                        return self._device(n if n != 2 else 3, v)
                    px = tuple(round(max(0, min(1, x)) * 255) for x in v)
                    img = Image.new(mode, (1, 1), px if n > 1 else px[0])
                    return ImageCms.applyTransform(img, tr).getpixel((0, 0))
            except Exception as e:
                self.warnings.append(f"colour {name}: {e}")
        self.warnings.append(f"unsupported colour space {name}")
        return (128, 128, 128)

    def hex(self, cid):
        if cid is None or cid < 0:
            return None
        r, g, b = self.rgb[cid]
        return f"#{r:02x}{g:02x}{b:02x}"
