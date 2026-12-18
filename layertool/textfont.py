"""Text typed into the app: font handling, content-stream generation and PDF font embedding.

Text is saved as real PDF text (BT .. ET, Type0 / Identity-H font, subset of the chosen font file
embedded, /ToUnicode so it can be searched and copied).  Supported font files: TrueType / OpenType
(CFF or glyf) / TTC.  Glyph ids are kept (retain_gids) because several viewers map CID -> glyph id
directly when the font is a subset.
"""
if not __package__:      # python <이 파일>.py 로 직접 실행한 경우
    raise SystemExit("이 파일은 직접 실행하는 파일이 아닙니다.\n프로젝트 폴더(main.py 가 있는 곳)에서  python main.py  로 실행하세요.")
import io, os, re, sys
from dataclasses import dataclass, replace
from fontTools.ttLib import TTFont, TTCollection
from fontTools import subset
import pikepdf
from .fontinfo import FontInfo

HERE = os.path.dirname(os.path.abspath(__file__))
FONT_DIRS = [os.path.join(HERE, "fonts")]
CANDIDATES = [
    "NotoSansCJKkr-Regular.otf", "NotoSansKR-Regular.otf", "NotoSansKR-Regular.ttf", "NotoSansCJK-Regular.ttc",
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
    "C:/Windows/Fonts/malgun.ttf", "C:/Windows/Fonts/NanumGothic.ttf", "/Library/Fonts/NanumGothic.ttf",
    "/System/Library/Fonts/AppleSDGothicNeo.ttc", "/usr/share/fonts/truetype/nanum/NanumGothic.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
]


def default_font_path():
    for c in CANDIDATES:
        paths = [c] if os.path.isabs(c) else [os.path.join(d, c) for d in FONT_DIRS]
        for p in paths:
            if os.path.exists(p):
                return p
    return None


@dataclass(frozen=True)
class TextItem:
    text: str
    x: float                      # baseline-left of the first line, PDF page space (y up)
    y: float
    size: float = 12.0
    color: tuple = (0, 0, 0)      # r, g, b 0..255
    font: str = ""                # font file path
    align: str = "left"           # left | center | right
    leading: float = 1.2

    def to_json(self):
        return dict(text=self.text, x=self.x, y=self.y, size=self.size, color=list(self.color),
                    font=self.font, align=self.align, leading=self.leading)

    @staticmethod
    def from_json(d):
        return TextItem(d["text"], d["x"], d["y"], d.get("size", 12.0), tuple(d.get("color", (0, 0, 0))),
                        d.get("font", ""), d.get("align", "left"), d.get("leading", 1.2))


class FontKit:
    """one font file"""
    _cache = {}

    @classmethod
    def get(cls, path):
        k = cls._cache.get(path)
        if k is None:
            k = cls._cache[path] = FontKit(path)
        return k

    def __init__(self, path):
        self.path = path
        self.index = 0
        if path.lower().endswith(".ttc"):
            col = TTCollection(path, lazy=True)
            for i, f in enumerate(col.fonts):
                fam = f["name"].getDebugName(1) or ""
                if "KR" in fam or "Korean" in fam:
                    self.index = i; break
        f = TTFont(path, fontNumber=self.index, lazy=True)
        self.is_cff = "CFF " in f
        self.upm = f["head"].unitsPerEm
        self.cmap = f.getBestCmap()
        self.hmtx = f["hmtx"]
        self.fs_type = f["OS/2"].fsType if "OS/2" in f else 0
        nm = f["name"]
        self.family = nm.getDebugName(1) or os.path.basename(path)
        self.ps_name = re.sub(r"[^A-Za-z0-9-]", "", nm.getDebugName(6) or "Font") or "Font"
        hhea = f["hhea"]
        self.asc = max(0.5, min(1.3, hhea.ascent / self.upm))
        self.desc = min(-0.05, max(-0.5, hhea.descent / self.upm))
        self.cid_keyed = False
        if self.is_cff:
            try:
                self.cid_keyed = hasattr(f["CFF "].cff.topDictIndex[0], "ROS")
            except Exception:
                self.cid_keyed = False
        self._glyph_order = f.getGlyphOrder()
        self._gid = {n: i for i, n in enumerate(self._glyph_order)}
        self._prep = {}

    # -- license: bit 1 = restricted (no embedding), bit 9 = no subsetting
    @property
    def embeddable(self):
        return not (self.fs_type & 0x0002) and not (self.fs_type & 0x0100)

    def has(self, ch):
        return ord(ch) in self.cmap

    def missing(self, text):
        return sorted({c for c in text if c not in "\n\r" and not self.has(c)})

    def glyph_name(self, ch):
        return self.cmap.get(ord(ch))

    def cid(self, ch):
        n = self.glyph_name(ch)
        if n is None:
            return None
        if self.cid_keyed and n.startswith("cid"):
            return int(n[3:])
        return self._gid[n]

    def advance(self, ch):
        """advance in 1/1000 em"""
        n = self.glyph_name(ch)
        if n is None:
            return 0.0
        return self.hmtx[n][0] * 1000.0 / self.upm

    def line_width(self, line, size):
        return sum(self.advance(c) for c in line) / 1000.0 * size

    # -- subset
    def prepare(self, chars):
        key = frozenset(c for c in chars if self.has(c))
        r = self._prep.get(key)
        if r is not None:
            return r
        f = TTFont(self.path, fontNumber=self.index, lazy=True)
        o = subset.Options()
        o.layout_features = []; o.notdef_outline = True; o.glyph_names = False; o.retain_gids = True
        o.name_IDs = [1, 2, 6]; o.hinting = False; o.drop_tables += ["DSIG", "FFTM"]
        s = subset.Subsetter(o)
        s.populate(unicodes=sorted(ord(c) for c in key))
        s.subset(f)
        bio = io.BytesIO(); f.flavor = None; f.save(bio)
        r = dict(font=bio.getvalue(), cids={c: self.cid(c) for c in key},
                 widths={self.cid(c): round(self.advance(c)) for c in key}, chars=key)
        self._prep[key] = r
        return r

    def font_info(self, chars):
        """FontInfo for the content parser (bounding boxes of the generated text)"""
        fi = FontInfo.__new__(FontInfo)
        fi.composite = True; fi.vertical = False; fi.first = 0; fi.to_uni = {}
        fi.dw = 1000.0; fi.asc, fi.desc = self.asc, self.desc
        fi.widths = {self.cid(c): self.advance(c) for c in chars if self.has(c)}
        fi.widths[0] = 0.0
        return fi


def _hex(cids):
    return "".join("%04X" % c for c in cids)


def _num(v):
    t = ("%.4f" % v).rstrip("0").rstrip(".")
    return t if t not in ("", "-0") else "0"


def generate(items, end_ctm=(1, 0, 0, 1, 0, 0)):
    """-> (region bytes, {resname bytes: FontInfo}, {path: (resname, kit, chars)})"""
    fonts = {}
    for it in items:
        fonts.setdefault(it.font, None)
    res = {}
    for k, path in enumerate(fonts):
        kit = FontKit.get(path)
        chars = set()
        for it in items:
            if it.font == path:
                chars |= {c for c in it.text if c not in "\n\r"}
        res[path] = ("/FLT%d" % k, kit, {c for c in chars if kit.has(c)})
    out = []
    inv = None
    if tuple(round(v, 9) for v in end_ctm) != (1, 0, 0, 1, 0, 0):
        import numpy as np
        a, b, c, d, e, f = end_ctm
        M = np.array([[a, b, 0], [c, d, 0], [e, f, 1.0]])
        I = np.linalg.inv(M)
        inv = " ".join(_num(v) for v in (I[0, 0], I[0, 1], I[1, 0], I[1, 1], I[2, 0], I[2, 1])) + " cm\n"
    for it in items:
        name, kit, _ = res[it.font]
        lines = it.text.replace("\r", "").split("\n")
        widths = [kit.line_width(l, it.size) for l in lines]
        offs = [0.0 if it.align == "left" else (-w / 2 if it.align == "center" else -w) for w in widths]
        r, g, b = (v / 255.0 for v in it.color)
        s = ["q\n"]
        if inv:
            s.append(inv)
        s.append("%s %s %s rg\nBT\n%s %s Tf\n%s TL\n1 0 0 1 %s %s Tm\n" % (
            _num(r), _num(g), _num(b), name, _num(it.size), _num(it.size * it.leading), _num(it.x + offs[0]), _num(it.y)))
        for n, l in enumerate(lines):
            if n:
                s.append("%s %s Td\n" % (_num(offs[n] - offs[n - 1]), _num(-it.size * it.leading)))
            s.append("<%s> Tj\n" % _hex([kit.cid(c) for c in l if kit.has(c)]))
        s.append("ET\nQ\n")
        out.append("".join(s))
    infos = {res[p][0].encode(): res[p][1].font_info(res[p][2]) for p in res}
    return "".join(out).encode("ascii"), infos, res


def _tounicode(cids):
    lines = ["/CIDInit /ProcSet findresource begin 12 dict begin begincmap",
             "/CIDSystemInfo << /Registry (Adobe) /Ordering (UCS) /Supplement 0 >> def",
             "/CMapName /Adobe-Identity-UCS def /CMapType 2 def", "1 begincodespacerange <0000> <FFFF> endcodespacerange"]
    pairs = sorted((cid, ord(ch)) for ch, cid in cids.items() if ord(ch) <= 0xFFFF)
    for i in range(0, len(pairs), 100):
        chunk = pairs[i:i + 100]
        lines.append("%d beginbfchar" % len(chunk))
        lines += ["<%04X> <%04X>" % p for p in chunk]
        lines.append("endbfchar")
    lines.append("endcmap CMapName currentdict /CMap defineresource pop end end")
    return "\n".join(lines).encode()


def embed_fonts(pdf, items):
    """add the (subset) fonts used by `items` to the page resources of an open pikepdf document"""
    if not items:
        return
    _, _, res = generate(items)
    page = pdf.pages[0]
    if "/Resources" not in page.obj:
        page.obj.Resources = pikepdf.Dictionary()
    if "/Font" not in page.Resources:
        page.Resources["/Font"] = pikepdf.Dictionary()
    for path, (name, kit, chars) in res.items():
        if not kit.embeddable:
            raise ValueError(f"이 글꼴은 PDF 삽입이 허용되지 않습니다: {kit.family}")
        pr = kit.prepare(chars)
        psn = "/AAAAAA+" + kit.ps_name
        ff = pdf.make_stream(pr["font"])
        if kit.is_cff:
            ff["/Subtype"] = pikepdf.Name.OpenType; key, sub = "/FontFile3", pikepdf.Name.CIDFontType0
        else:
            ff["/Length1"] = len(pr["font"]); key, sub = "/FontFile2", pikepdf.Name.CIDFontType2
        desc = pdf.make_indirect(pikepdf.Dictionary(
            Type=pikepdf.Name.FontDescriptor, FontName=pikepdf.Name(psn), Flags=4,
            FontBBox=[-200, int(kit.desc * 1000) - 100, 1200, int(kit.asc * 1000) + 100], ItalicAngle=0,
            Ascent=int(kit.asc * 1000), Descent=int(kit.desc * 1000), CapHeight=int(kit.asc * 800), StemV=80))
        desc[key] = ff
        W = pikepdf.Array()
        for cid in sorted(pr["widths"]):
            W.append(cid); W.append(pikepdf.Array([pr["widths"][cid]]))
        cf = pikepdf.Dictionary(Type=pikepdf.Name.Font, Subtype=sub, BaseFont=pikepdf.Name(psn),
                                CIDSystemInfo=pikepdf.Dictionary(Registry=pikepdf.String("Adobe"), Ordering=pikepdf.String("Identity"), Supplement=0),
                                FontDescriptor=desc, DW=1000, W=W)
        if not kit.is_cff:
            cf["/CIDToGIDMap"] = pikepdf.Name.Identity
        f0 = pdf.make_indirect(pikepdf.Dictionary(
            Type=pikepdf.Name.Font, Subtype=pikepdf.Name.Type0, BaseFont=pikepdf.Name(psn), Encoding=pikepdf.Name("/Identity-H"),
            DescendantFonts=pikepdf.Array([pdf.make_indirect(cf)]), ToUnicode=pdf.make_stream(_tounicode(pr["cids"]))))
        page.Resources.Font[name] = f0
