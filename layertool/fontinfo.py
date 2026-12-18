"""Glyph advance widths / vertical extents of the fonts used on a page (for text object bounding boxes).

Only what is needed to size a text run is read: /W + /DW (CID fonts) or /Widths (simple fonts),
and /FontDescriptor Ascent/Descent.  /ToUnicode is used to show the text content.
"""
import re
import pikepdf

_BF_CHAR = re.compile(rb"<([0-9A-Fa-f]+)>\s*<([0-9A-Fa-f]+)>")
_BF_RANGE = re.compile(rb"<([0-9A-Fa-f]+)>\s*<([0-9A-Fa-f]+)>\s*<([0-9A-Fa-f]+)>")


def _u16(h):
    try:
        return bytes.fromhex(h.decode()).decode("utf-16-be", "replace")
    except Exception:
        return ""


class FontInfo:
    def __init__(self, font):
        self.composite = False
        self.widths = {}
        self.dw = 1000.0
        self.first = 0
        self.asc, self.desc = 0.88, -0.2
        self.to_uni = {}
        self.vertical = False
        try:
            self._read(font)
        except Exception:
            pass

    def _read(self, f):
        sub = str(f.get("/Subtype", ""))
        desc = None
        if sub == "/Type0":
            self.composite = True
            enc = f.get("/Encoding")
            self.vertical = isinstance(enc, pikepdf.Name) and str(enc).endswith("-V")
            d = f.DescendantFonts[0]
            self.dw = float(d.get("/DW", 1000))
            W = d.get("/W")
            if W is not None:
                i, n = 0, len(W)
                while i < n:
                    c0 = int(W[i])
                    nxt = W[i + 1]
                    if isinstance(nxt, pikepdf.Array):
                        for k, w in enumerate(nxt):
                            self.widths[c0 + k] = float(w)
                        i += 2
                    else:
                        c1 = int(nxt); w = float(W[i + 2])
                        for c in range(c0, min(c1, c0 + 70000) + 1):
                            self.widths[c] = w
                        i += 3
            desc = d.get("/FontDescriptor")
        else:
            fc = int(f.get("/FirstChar", 0))
            self.first = fc
            ws = f.get("/Widths")
            fd = f.get("/FontDescriptor")
            mw = float(fd.get("/MissingWidth", 0)) if fd is not None else 0.0
            self.dw = mw or 500.0
            if ws is not None:
                for k, w in enumerate(ws):
                    self.widths[fc + k] = float(w)
            desc = fd
        if desc is not None:
            a = float(desc.get("/Ascent", 0)); d_ = float(desc.get("/Descent", 0))
            if a > 0:
                self.asc = min(max(a / 1000.0, 0.5), 1.3)
            if d_ < 0:
                self.desc = max(min(d_ / 1000.0, -0.05), -0.5)
        tu = f.get("/ToUnicode")
        if tu is not None:
            self._read_tounicode(tu.read_bytes())

    def _read_tounicode(self, data):
        # bfchar blocks
        for blk in re.findall(rb"beginbfchar(.*?)endbfchar", data, re.S):
            for s, d in _BF_CHAR.findall(blk):
                self.to_uni[int(s, 16)] = _u16(d)
        for blk in re.findall(rb"beginbfrange(.*?)endbfrange", data, re.S):
            for lo, hi, d in _BF_RANGE.findall(blk):
                a, b = int(lo, 16), int(hi, 16)
                base = _u16(d)
                if base and b - a < 70000:
                    c0 = ord(base[-1])
                    for k in range(b - a + 1):
                        self.to_uni[a + k] = base[:-1] + chr(c0 + k)

    # ------------------------------------------------------------------ measuring
    def measure(self, raw):
        """-> (sum of glyph advances in 1/1000 em, number of codes, number of 1-byte space codes)"""
        if self.composite:
            n = len(raw) // 2
            tot = 0.0
            w = self.widths; dw = self.dw
            for k in range(n):
                tot += w.get((raw[2 * k] << 8) | raw[2 * k + 1], dw)
            return tot, n, 0
        tot = 0.0; sp = 0
        for ch in raw:
            tot += self.widths.get(ch, self.dw)
            if ch == 32:
                sp += 1
        return tot, len(raw), sp

    def decode(self, raw):
        if self.composite:
            out = []
            for k in range(len(raw) // 2):
                c = (raw[2 * k] << 8) | raw[2 * k + 1]
                out.append(self.to_uni.get(c, ""))
            return "".join(out)
        return raw.decode("latin1", "replace")


def page_fonts(page):
    """{b'/G1': FontInfo, ...} for the fonts in the page's resources"""
    out = {}
    try:
        res = page.Resources
        fonts = res.get("/Font")
        if fonts is not None:
            for k, v in fonts.items():
                out[str(k).encode("latin1")] = FontInfo(v)
    except Exception:
        pass
    return out


def unescape_literal(tok):
    """'(abc\\)d)' token -> bytes"""
    s = tok[1:-1]
    out = bytearray(); i = 0
    while i < len(s):
        c = s[i]
        if c == 0x5C and i + 1 < len(s):
            n = s[i + 1]
            esc = {0x6E: 10, 0x72: 13, 0x74: 9, 0x62: 8, 0x66: 12, 0x28: 40, 0x29: 41, 0x5C: 92}
            if n in esc:
                out.append(esc[n]); i += 2; continue
            if 0x30 <= n <= 0x37:
                j = i + 1; v = 0; k = 0
                while j < len(s) and k < 3 and 0x30 <= s[j] <= 0x37:
                    v = v * 8 + s[j] - 0x30; j += 1; k += 1
                out.append(v & 255); i = j; continue
            if n in (10, 13):
                i += 2; continue
            out.append(n); i += 2; continue
        out.append(c); i += 1
    return bytes(out)


def string_bytes(tok):
    if tok[:1] == b"<":
        h = re.sub(rb"\s+", b"", tok[1:-1])
        if len(h) % 2:
            h += b"0"
        return bytes.fromhex(h.decode())
    return unescape_literal(tok)
