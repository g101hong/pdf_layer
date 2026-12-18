"""
streamparse.py - PDF content stream object extractor (PoC)

Purpose
-------
Walk a (decoded, concatenated) PDF page content stream and report every
"drawing object" = one path-painting operator (S s f F f* B B* b b*) together
with:
  * byte range [start, end) of the path construction + paint operator
    (start = first operand of the first path-construction operator),
  * q/Q nesting depth at start and end (must be equal to safely wrap
    the object with BDC ... EMC),
  * bounding box in page space (control points included),
  * style: fill/stroke colour signature, effective line width, dash/cap/join, gs name.

Also reports non-path drawing operators that cannot be layered by a path
object (sh, BT..ET text, Do, BI) so the caller can decide how to treat them.

No third-party dependencies. Memory stays flat because the tokenizer is a
lazy regex iterator and only one small tuple per object is kept.
"""
if not __package__:      # python <이 파일>.py 로 직접 실행한 경우
    raise SystemExit("이 파일은 직접 실행하는 파일이 아닙니다.\n프로젝트 폴더(main.py 가 있는 곳)에서  python main.py  로 실행하세요.")
import re
from collections import Counter
from bisect import bisect_right
from .fontinfo import string_bytes

TOKEN = re.compile(
    rb'[^\s\[\]<>()/%]+'          # numbers / operators
    rb'|/[^\s\[\]<>()/%]*'        # names
    rb'|\[|\]|<<|>>'              # arrays / dicts
    rb'|<[0-9A-Fa-f\s]*>'          # hex strings
    rb'|\((?:\\.|[^\\()])*\)'     # literal strings (no nesting; fine for PoC)
    rb'|%[^\r\n]*'                # comments
)
# first byte of a token that is an operand (not an operator)
OPERAND_START = frozenset(b'0123456789+-./[]()<>%')

PAINT = {
    b'S': (False, True, False),   # (fill, stroke, close)
    b's': (False, True, True),
    b'f': (True, False, False),
    b'F': (True, False, False),
    b'f*': (True, False, False),
    b'B': (True, True, False),
    b'B*': (True, True, False),
    b'b': (True, True, True),
    b'b*': (True, True, True),
}

# record layout (tuple indices)
START, END, QD0, QD1, OP, X0, Y0, X1, Y1, FILL, STROKE, WIDTH, STYLE, NSEG, CLIP, NC, NRE, CTM, OC, LW, CLIPS, TEXT = range(22)
# TEXT: None for paths; for text objects (OP == 'T'): (polygon (4,2) page space, font resource name, size, string)


class ParseResult:
    def __init__(self):
        self.objs = []            # list of tuples, see layout above
        self.specials = []        # (offset, operator) for sh / text / Do / BI
        self.colors = []          # id -> (colorspace, comps tuple)
        self.styles = []          # id -> (cap, join, miter, dash, gs)
        self.op_counts = Counter()
        self.q_underflow = 0
        self.q_left_open = 0
        self.clips = []           # id -> (start, end, ctm) : bytes of '<path> W n' and the CTM they were defined under
        self.top_bounds = [0]     # offsets where the q-stack is empty (safe insertion points)
        self.oc_strip = []        # (start, end) byte ranges of existing '/OC /x BDC' and matching 'EMC' (safe to remove)
        self.nested_oc = 0        # objects inside more than one optional-content block
        self.oc_with_specials = 0 # OC blocks that also contain non-path drawing (kept untouched)
        self.mc_unbalanced = 0
        self.end_ctm = (1.0, 0.0, 0.0, 1.0, 0.0, 0.0)   # CTM after the last operator (non-identity if the page does not balance q/cm)
        self.end_clips = ()
        self.n_text = 0


def np_poly(poly):
    import numpy as np
    return np.array(poly, float)


def _mul(m, n):
    """row-vector convention: apply m first, then n"""
    return (m[0] * n[0] + m[1] * n[2], m[0] * n[1] + m[1] * n[3],
            m[2] * n[0] + m[3] * n[2], m[2] * n[1] + m[3] * n[3],
            m[4] * n[0] + m[5] * n[2] + n[4], m[4] * n[1] + m[5] * n[3] + n[5])


def parse(data, fonts=None):
    res = ParseResult()
    objs = res.objs
    colors_idx, styles_idx = {}, {}

    def color_id(cs, comps):
        key = (cs, comps)
        i = colors_idx.get(key)
        if i is None:
            i = len(res.colors)
            colors_idx[key] = i
            res.colors.append(key)
        return i

    def style_id(cap, join, miter, dash, gs):
        key = (cap, join, miter, dash, gs)
        i = styles_idx.get(key)
        if i is None:
            i = len(res.styles)
            styles_idx[key] = i
            res.styles.append(key)
        return i

    # ---- graphics state (kept in locals for speed)
    a, b, c, d, e, f = 1.0, 0.0, 0.0, 1.0, 0.0, 0.0
    black = color_id(b'DeviceGray', (b'0',))
    fill, stroke = black, black
    csF = csS = b'DeviceGray'
    lw = 1.0
    cap = join = 0
    miter = 10.0
    dash = b'[] 0'
    gs = b''
    stack = []

    # ---- path state
    has_path = False
    path_start = -1
    qd0 = 0
    minx = miny = 1e30
    maxx = maxy = -1e30
    nseg = 0
    nc = nre = 0
    ctm0 = (1.0, 0.0, 0.0, 1.0, 0.0, 0.0)
    clip_pending = False
    cur_clips = ()

    # ---- text state (part of the graphics state: saved by q / restored by Q)
    tfont, tfs, tc, tw, tz, tl, trise = None, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0
    in_bt = False
    tm = tlm = (1.0, 0.0, 0.0, 1.0, 0.0, 0.0)
    bt_start = bt_qd0 = 0
    bt_ctm = tm
    bt_pts = []
    bt_str = []
    bt_fill = -1
    bt_font = b''
    bt_size = 0.0
    fonts = fonts or {}

    def show(items):
        nonlocal tm, bt_fill, bt_font, bt_size
        fi = fonts.get(tfont)
        for it in items:
            if it[:1] in (b'(', b'<'):
                raw = string_bytes(it)
                if fi is not None:
                    tot, n, nsp = fi.measure(raw)
                    asc, desc = fi.asc, fi.desc
                    bt_str.append(fi.decode(raw))
                else:
                    tot, n, nsp = 500.0 * len(raw), len(raw), raw.count(b' ')
                    asc, desc = 0.88, -0.2
                    bt_str.append(raw.decode('latin1', 'replace'))
                adv = (tot / 1000.0 * tfs + n * tc + nsp * tw) * tz
                M = _mul(tm, (a, b, c, d, e, f))
                y0_ = trise + desc * tfs; y1_ = trise + asc * tfs
                for (px, py) in ((0.0, y0_), (adv, y0_), (adv, y1_), (0.0, y1_)):
                    bt_pts.append((M[0] * px + M[2] * py + M[4], M[1] * px + M[3] * py + M[5]))
                bt_fill = fill; bt_font = tfont; bt_size = abs(tfs) * (abs(M[0] * M[3] - M[1] * M[2]) ** 0.5)
                tm = _mul((1.0, 0.0, 0.0, 1.0, adv, 0.0), tm)
            else:
                try:
                    tm = _mul((1.0, 0.0, 0.0, 1.0, -float(it) / 1000.0 * tfs * tz, 0.0), tm)
                except ValueError:
                    pass

    mc_stack = []            # entries: (oc_property_name | None, bdc_start, bdc_end, n_specials_at_open)
    operands = []
    first_tok = -1
    counts = res.op_counts

    for m in TOKEN.finditer(data):
        t = m.group()
        ch = t[0]
        if ch in OPERAND_START:
            if ch == 37:                       # comment
                continue
            if not operands:
                first_tok = m.start()
            operands.append(t)
            continue

        op = t
        counts[op] += 1

        # ---------------- path construction (hot path first)
        if op == b'l':
            x = float(operands[0]); y = float(operands[1])
            if b == 0.0 and c == 0.0:
                X = a * x + e; Y = d * y + f
            else:
                X = a * x + c * y + e; Y = b * x + d * y + f
            if X < minx: minx = X
            if X > maxx: maxx = X
            if Y < miny: miny = Y
            if Y > maxy: maxy = Y
            nseg += 1
        elif op == b'm':
            if not has_path:
                has_path = True
                path_start = first_tok
                qd0 = len(stack)
                ctm0 = (a, b, c, d, e, f)
            x = float(operands[0]); y = float(operands[1])
            X = a * x + c * y + e; Y = b * x + d * y + f
            if X < minx: minx = X
            if X > maxx: maxx = X
            if Y < miny: miny = Y
            if Y > maxy: maxy = Y
        elif op == b'c':
            for k in (0, 2, 4):
                x = float(operands[k]); y = float(operands[k + 1])
                X = a * x + c * y + e; Y = b * x + d * y + f
                if X < minx: minx = X
                if X > maxx: maxx = X
                if Y < miny: miny = Y
                if Y > maxy: maxy = Y
            nseg += 1
            nc += 1
        elif op == b'v' or op == b'y':
            for k in (0, 2):
                x = float(operands[k]); y = float(operands[k + 1])
                X = a * x + c * y + e; Y = b * x + d * y + f
                if X < minx: minx = X
                if X > maxx: maxx = X
                if Y < miny: miny = Y
                if Y > maxy: maxy = Y
            nseg += 1
            nc += 1
        elif op == b're':
            if not has_path:
                has_path = True
                path_start = first_tok
                qd0 = len(stack)
                ctm0 = (a, b, c, d, e, f)
            x = float(operands[0]); y = float(operands[1])
            w_ = float(operands[2]); h_ = float(operands[3])
            for (px, py) in ((x, y), (x + w_, y), (x + w_, y + h_), (x, y + h_)):
                X = a * px + c * py + e; Y = b * px + d * py + f
                if X < minx: minx = X
                if X > maxx: maxx = X
                if Y < miny: miny = Y
                if Y > maxy: maxy = Y
            nseg += 1
            nre += 1
        elif op == b'h':
            pass

        # ---------------- painting
        elif op in PAINT:
            if has_path:
                sc = (abs(a * d - b * c)) ** 0.5
                oc = None
                if mc_stack:
                    n_oc = 0
                    for ent in reversed(mc_stack):
                        if ent[0] is not None:
                            n_oc += 1
                            if oc is None:
                                oc = ent[0]
                    if n_oc > 1:
                        res.nested_oc += 1
                objs.append((
                    path_start, m.end(), qd0, len(stack), op.decode(),
                    minx, miny, maxx, maxy,
                    fill if PAINT[op][0] else -1,
                    stroke if PAINT[op][1] else -1,
                    lw * sc if PAINT[op][1] else 0.0,
                    style_id(cap, join, miter, dash, gs),
                    nseg, clip_pending, nc, nre, ctm0, oc, lw, cur_clips, None))
            has_path = False
            clip_pending = False
            minx = miny = 1e30; maxx = maxy = -1e30; nseg = 0; nc = nre = 0
        elif op == b'n':
            if clip_pending and has_path:
                res.clips.append((path_start, m.end(), ctm0))
                cur_clips = cur_clips + (len(res.clips) - 1,)
            has_path = False
            clip_pending = False
            minx = miny = 1e30; maxx = maxy = -1e30; nseg = 0; nc = nre = 0
        elif op == b'W' or op == b'W*':
            clip_pending = True

        # ---------------- graphics state
        elif op == b'q':
            stack.append((a, b, c, d, e, f, fill, stroke, lw, csF, csS, cap, join, miter, dash, gs, cur_clips,
                          (tfont, tfs, tc, tw, tz, tl, trise)))
        elif op == b'Q':
            if stack:
                (a, b, c, d, e, f, fill, stroke, lw, csF, csS, cap, join, miter, dash, gs, cur_clips,
                 (tfont, tfs, tc, tw, tz, tl, trise)) = stack.pop()
                if not stack:
                    res.top_bounds.append(m.end())
            else:
                res.q_underflow += 1
        elif op == b'cm':
            a1, b1, c1, d1, e1, f1 = [float(v) for v in operands]
            a, b, c, d, e, f = (
                a1 * a + b1 * c, a1 * b + b1 * d,
                c1 * a + d1 * c, c1 * b + d1 * d,
                e1 * a + f1 * c + e, e1 * b + f1 * d + f)
        elif op == b'w':
            lw = float(operands[0])
        elif op == b'J':
            cap = int(operands[0])
        elif op == b'j':
            join = int(operands[0])
        elif op == b'M':
            miter = float(operands[0])
        elif op == b'd':
            dash = b' '.join(operands)
        elif op == b'gs':
            gs = operands[0]
        elif op == b'i' or op == b'ri':
            pass

        # ---------------- colour
        elif op == b'g':
            csF = b'DeviceGray'; fill = color_id(csF, tuple(operands))
        elif op == b'G':
            csS = b'DeviceGray'; stroke = color_id(csS, tuple(operands))
        elif op == b'rg':
            csF = b'DeviceRGB'; fill = color_id(csF, tuple(operands))
        elif op == b'RG':
            csS = b'DeviceRGB'; stroke = color_id(csS, tuple(operands))
        elif op == b'k':
            csF = b'DeviceCMYK'; fill = color_id(csF, tuple(operands))
        elif op == b'K':
            csS = b'DeviceCMYK'; stroke = color_id(csS, tuple(operands))
        elif op == b'cs':
            csF = operands[0]; fill = color_id(csF, (b'init',))
        elif op == b'CS':
            csS = operands[0]; stroke = color_id(csS, (b'init',))
        elif op == b'sc' or op == b'scn':
            fill = color_id(csF, tuple(operands))
        elif op == b'SC' or op == b'SCN':
            stroke = color_id(csS, tuple(operands))

        # ---------------- marked content (optional content layers)
        elif op == b'BDC':
            if len(operands) >= 2 and operands[0] == b'/OC' and operands[1][:1] == b'/':
                mc_stack.append((operands[1][1:].decode('latin1'), first_tok, m.end(), len(res.specials)))
            else:
                mc_stack.append((None, 0, 0, 0))
        elif op == b'BMC':
            mc_stack.append((None, 0, 0, 0))
        elif op == b'EMC':
            if mc_stack:
                name, bs, be, nsp = mc_stack.pop()
                if name is not None:
                    if len(res.specials) == nsp:          # only path objects inside -> safe to strip
                        res.oc_strip.append((bs, be))
                        res.oc_strip.append((m.start(), m.end()))
                    else:
                        res.oc_with_specials += 1

        # ---------------- text objects (BT ... ET = one object)
        elif op == b'BT':
            in_bt = True
            bt_start = m.start(); bt_qd0 = len(stack); bt_ctm = (a, b, c, d, e, f)
            tm = tlm = (1.0, 0.0, 0.0, 1.0, 0.0, 0.0)
            bt_pts = []; bt_str = []
        elif op == b'ET':
            if in_bt and bt_pts:
                P = bt_pts
                L = (bt_ctm[0], bt_ctm[1], bt_ctm[2], bt_ctm[3])
                det = L[0] * L[3] - L[1] * L[2]
                if abs(det) > 1e-12:                       # polygon in the block's own frame (tight for rotated text)
                    ia, ib, ic, id_ = L[3] / det, -L[1] / det, -L[2] / det, L[0] / det
                    q = [(x * ia + y * ic, x * ib + y * id_) for x, y in P]
                    fx0 = min(v[0] for v in q); fx1 = max(v[0] for v in q)
                    fy0 = min(v[1] for v in q); fy1 = max(v[1] for v in q)
                    poly = [(x * L[0] + y * L[2], x * L[1] + y * L[3]) for x, y in ((fx0, fy0), (fx1, fy0), (fx1, fy1), (fx0, fy1))]
                else:
                    xs = [v[0] for v in P]; ys = [v[1] for v in P]
                    poly = [(min(xs), min(ys)), (max(xs), min(ys)), (max(xs), max(ys)), (min(xs), max(ys))]
                xs = [v[0] for v in poly]; ys = [v[1] for v in poly]
                oc = None
                if mc_stack:
                    for ent in reversed(mc_stack):
                        if ent[0] is not None:
                            oc = ent[0]; break
                objs.append((
                    bt_start, m.end(), bt_qd0, len(stack), 'T',
                    min(xs), min(ys), max(xs), max(ys),
                    bt_fill, -1, 0.0, style_id(0, 0, 10.0, b'[] 0', gs),
                    1, False, 0, 0, bt_ctm, oc, 0.0, cur_clips,
                    (np_poly(poly), bt_font.decode('latin1'), bt_size, ''.join(bt_str))))
                res.n_text += 1
            in_bt = False
        elif op == b'Tf':
            if len(operands) >= 2:
                tfont = operands[0]; tfs = float(operands[1])
        elif op == b'Tm':
            if len(operands) >= 6:
                tm = tlm = tuple(float(v) for v in operands[:6])
        elif op == b'Td' or op == b'TD':
            if len(operands) >= 2:
                tx_, ty_ = float(operands[0]), float(operands[1])
                if op == b'TD':
                    tl = -ty_
                tlm = _mul((1.0, 0.0, 0.0, 1.0, tx_, ty_), tlm); tm = tlm
        elif op == b'T*':
            tlm = _mul((1.0, 0.0, 0.0, 1.0, 0.0, -tl), tlm); tm = tlm
        elif op == b'Tc':
            tc = float(operands[0])
        elif op == b'Tw':
            tw = float(operands[0])
        elif op == b'Tz':
            tz = float(operands[0]) / 100.0
        elif op == b'TL':
            tl = float(operands[0])
        elif op == b'Ts':
            trise = float(operands[0])
        elif op == b'Tj':
            if in_bt and operands:
                show(operands[:1])
        elif op == b'TJ':
            if in_bt:
                show([t_ for t_ in operands if t_ not in (b'[', b']')])
        elif op == b"'":
            if in_bt and operands:
                tlm = _mul((1.0, 0.0, 0.0, 1.0, 0.0, -tl), tlm); tm = tlm
                show(operands[:1])
        elif op == b'"':
            if in_bt and len(operands) >= 3:
                tw = float(operands[0]); tc = float(operands[1])
                tlm = _mul((1.0, 0.0, 0.0, 1.0, 0.0, -tl), tlm); tm = tlm
                show(operands[2:3])

        # ---------------- things that draw but are not path objects
        elif op in (b'sh', b'Do', b'BI'):
            res.specials.append((m.start(), op.decode()))
        # anything else (BT/ET/Tf/Tm/Tc/Tw/BDC/EMC...) is ignored but counted

        operands = []

    res.q_left_open = len(stack)
    res.end_ctm = (a, b, c, d, e, f)
    res.end_clips = cur_clips
    res.mc_unbalanced = len(mc_stack)
    res.oc_strip.sort()
    return res


def stream_locator(stream_starts):
    """Return f(offset) -> (stream_index, local_offset) for concatenated streams."""
    def locate(off):
        i = bisect_right(stream_starts, off) - 1
        return i, off - stream_starts[i]
    return locate
