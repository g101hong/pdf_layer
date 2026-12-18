"""Lazy path geometry for picking / highlighting.

The parser only keeps byte ranges + CTM per object.  Geometry (flattened polylines in PDF page
space, y up) is rebuilt on demand for the few candidate objects near a click.
"""
if not __package__:      # python <이 파일>.py 로 직접 실행한 경우
    raise SystemExit("이 파일은 직접 실행하는 파일이 아닙니다.\n프로젝트 폴더(main.py 가 있는 곳)에서  python main.py  로 실행하세요.")
import re
import numpy as np
from . import pdfparse as sp

_TOK = re.compile(rb'[^\s\[\]<>()/%]+')
_BEZ_T = np.linspace(0.0, 1.0, 9)[1:]            # 8 steps per curve


def _bezier(p0, p1, p2, p3):
    t = _BEZ_T[:, None]
    u = 1 - t
    return u**3 * p0 + 3 * u**2 * t * p1 + 3 * u * t**2 * p2 + t**3 * p3


def polylines(data, o):
    """-> list of (points ndarray (n,2) in page space (y up), closed: bool)."""
    if o[sp.OP] == "T":                                    # text object: its (tight) box
        return [(np.array(o[sp.TEXT][0], float), True)]
    a, b, c, d, e, f = o[sp.CTM]
    seg = data[o[sp.START]:o[sp.END]]
    out, cur, closed = [], [], False
    args = []
    start = None

    def T(x, y):
        return np.array([a * x + c * y + e, b * x + d * y + f])

    def flush(cl):
        nonlocal cur
        if len(cur) >= 1:
            out.append((np.array(cur), cl))
        cur = []

    pt = None
    for m in _TOK.finditer(seg):
        t = m.group()
        ch = t[0]
        if ch in b'0123456789+-.':
            args.append(float(t)); continue
        op = t
        if op == b'm':
            flush(False); pt = T(args[0], args[1]); start = pt; cur = [pt]
        elif op == b'l':
            pt = T(args[0], args[1]); cur.append(pt)
        elif op == b'c':
            p1, p2, p3 = T(args[0], args[1]), T(args[2], args[3]), T(args[4], args[5])
            cur.extend(_bezier(pt, p1, p2, p3)); pt = p3
        elif op == b'v':
            p2, p3 = T(args[0], args[1]), T(args[2], args[3])
            cur.extend(_bezier(pt, pt, p2, p3)); pt = p3
        elif op == b'y':
            p1, p3 = T(args[0], args[1]), T(args[2], args[3])
            cur.extend(_bezier(pt, p1, p3, p3)); pt = p3
        elif op == b're':
            flush(False)
            x, y, w, h = args[:4]
            cur = [T(x, y), T(x + w, y), T(x + w, y + h), T(x, y + h)]
            flush(True); pt = cur[0] if cur else pt
        elif op == b'h':
            if cur:
                flush(True)
                pt = start
        elif op in (b'W', b'W*', b'n'):
            pass
        args = []
    flush(False)
    return out


def _seg_dist(pts, p):
    """min distance from point p to a polyline (n,2)."""
    if len(pts) == 1:
        return float(np.hypot(*(pts[0] - p)))
    A, B = pts[:-1], pts[1:]
    AB = B - A
    L2 = (AB ** 2).sum(1)
    t = np.where(L2 > 0, ((p - A) * AB).sum(1) / np.where(L2 > 0, L2, 1), 0.0)
    t = np.clip(t, 0, 1)
    proj = A + AB * t[:, None]
    return float(np.sqrt(((proj - p) ** 2).sum(1)).min())


def _inside(polys, p, evenodd):
    px, py = p
    wn, cross = 0, 0
    for pts, _ in polys:
        if len(pts) < 3:
            continue
        x0, y0 = pts[:, 0], pts[:, 1]
        x1, y1 = np.roll(x0, -1), np.roll(y0, -1)
        up = (y0 <= py) & (y1 > py)
        dn = (y0 > py) & (y1 <= py)
        with np.errstate(divide="ignore", invalid="ignore"):
            xint = x0 + (py - y0) * (x1 - x0) / (y1 - y0)
        left = xint > px
        cross += int((up & left).sum() + (dn & left).sum())
        wn += int((up & left).sum()) - int((dn & left).sum())
    return (cross % 2 == 1) if evenodd else (wn != 0)


def hit(data, o, p, tol):
    """Is page-space point p (x,y up) on this object?  tol in page units."""
    polys = polylines(data, o)
    if not polys:
        return False
    p = np.asarray(p, float)
    op = o[sp.OP]
    stroked = o[sp.STROKE] >= 0
    filled = o[sp.FILL] >= 0
    if stroked:
        half = max(o[sp.WIDTH] / 2.0, 0.0) + tol
        for pts, cl in polys:
            q = np.vstack([pts, pts[:1]]) if cl and len(pts) > 1 else pts
            if _seg_dist(q, p) <= half:
                return True
    if filled:
        if _inside(polys, p, op in ("f*", "B*", "b*")):
            return True
        for pts, cl in polys:                       # thin shapes: near boundary counts as a hit
            q = np.vstack([pts, pts[:1]]) if len(pts) > 1 else pts
            if _seg_dist(q, p) <= tol:
                return True
    return False
