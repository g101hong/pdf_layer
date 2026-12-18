"""Write layer assignments, object transforms and paint order into a PDF.

Layers are Optional Content Groups: every drawing object is wrapped in `/OC /L<id> BDC ... EMC`
(path + paint operator only).  Existing `/OC ... BDC` / `EMC` pairs that only enclose path
objects are removed first, otherwise old and new layers would be nested.

Transforms: a moved / rotated / scaled object is wrapped in `q <cm> ... Q`; its own coordinates,
colours and paint operators are never edited.

Paint order: a re-ordered object is cut out of its old place and re-emitted self-contained
(colours, line state, clipping) right after its new predecessor.
"""
if not __package__:      # python <이 파일>.py 로 직접 실행한 경우
    raise SystemExit("이 파일은 직접 실행하는 파일이 아닙니다.\n프로젝트 폴더(main.py 가 있는 곳)에서  python main.py  로 실행하세요.")
from bisect import bisect_right
import copy
import numpy as np
import pikepdf
from . import pdfparse as sp
from . import xform as xf_
from . import geometry


def _strip(data, strips):
    """remove byte ranges; return (clean_data, shift(x) -> new offset)."""
    if not strips:
        return data, (lambda x: x)
    pieces, pos, starts, cum, removed = [], 0, [], [], 0
    for a, b in strips:
        pieces.append(data[pos:a]); pos = b
        removed += b - a
        starts.append(a); cum.append(removed)
    pieces.append(data[pos:])

    def shift(x):
        i = bisect_right(starts, x) - 1
        return x - (cum[i] if i >= 0 else 0)
    return b"".join(pieces), shift


def _strip_shows(seg):
    """text block without its glyph-showing operators (Tj TJ ' \"); font, colour, Tc/Tw ... stay because later blocks may rely on them"""
    out, pos, first, ops = [], 0, -1, []
    for m in sp.TOKEN.finditer(seg):
        t = m.group(); ch = t[0]
        if ch in sp.OPERAND_START:
            if ch == 37:
                continue
            if first < 0:
                first = m.start()
            ops.append(t)
            continue
        if t in (b"Tj", b"TJ", b"'", b'"'):
            out.append(seg[pos:first if first >= 0 else m.start()])
            if t == b"'":
                out.append(b"T*")
            elif t == b'"' and len(ops) >= 2:
                out.append(ops[0] + b" Tw " + ops[1] + b" Tc T*")
            pos = m.end()
        first = -1; ops = []
    out.append(seg[pos:])
    return b"".join(out)


def fmt(x):
    t = ("%.8f" % x).rstrip("0").rstrip(".")
    return (t if t not in ("", "-0") else "0").encode()


def _color_ops(cs, comps, stroke):
    if cs in (b"DeviceGray", b"DeviceRGB", b"DeviceCMYK"):
        ops = {b"DeviceGray": (b"g", b"G"), b"DeviceRGB": (b"rg", b"RG"), b"DeviceCMYK": (b"k", b"K")}[cs]
        return b" ".join(comps) + b" " + ops[1 if stroke else 0]
    out = cs + (b" CS" if stroke else b" cs")
    if comps and comps[0] != b"init":
        out += b" " + b" ".join(comps) + (b" SCN" if stroke else b" scn")
    return out


def _scale_dash(dash, s):
    if abs(s - 1.0) < 1e-12:
        return dash
    return b" ".join(t if t in (b"[", b"]") else fmt(float(t) / s) for t in dash.split())


class ExportContext:
    """Everything the builder needs besides the per-object assignment/transform arrays."""

    def __init__(self, data, res, box):
        self.data, self.objs = data, res.objs
        self.is_text = np.fromiter((o[sp.OP] == "T" for o in res.objs), bool, len(res.objs))
        self.clips, self.top_bounds = res.clips, res.top_bounds
        self.colors, self.styles = res.colors, res.styles
        self.trivial = []
        for (cs_, ce_, ctm) in res.clips:               # a clip that covers the whole page does nothing
            fake = [None] * 21
            fake[sp.START], fake[sp.END], fake[sp.CTM] = cs_, ce_, ctm
            pts = [p for p, _ in geometry.polylines(data, fake)]
            if not pts:
                self.trivial.append(False); continue
            P = np.vstack(pts)
            self.trivial.append(bool(P[:, 0].min() <= box[0] + 1 and P[:, 0].max() >= box[2] - 1
                                     and P[:, 1].min() <= box[1] + 1 and P[:, 1].max() >= box[3] - 1))

    def snapshot(self):
        """copy that stays valid while the model changes on the GUI thread (used by background rebuilds)"""
        c = copy.copy(self)
        c.objs = list(self.objs); c.is_text = self.is_text.copy()
        return c

    def nontrivial_clips(self, o):
        return tuple(c for c in o[sp.CLIPS] if not self.trivial[c])


def build_stream_ex(ctx, assign, xf=None, zkey=None, strips=(), wrap_unassigned=False, keep_width=True, deleted=None):
    """Returns (stream bytes, info dict)."""
    data, shift = _strip(ctx.data, strips)
    objs = ctx.objs
    n = len(objs)
    dele = np.zeros(n, bool) if deleted is None else np.asarray(deleted, bool)[:n]
    has_xf = (np.zeros(n, bool) if xf is None else ~xf_.is_identity(xf)) & ~dele
    z = np.arange(n, dtype=float) if zkey is None else zkey
    moved_z = (z != np.arange(n)) & ~ctx.is_text[:n] & ~dele
    info = {"relocated": int(moved_z.sum()), "inline": 0, "boundary": 0, "approx": 0,
            "transformed": int(has_xf.sum()), "pairs": 0, "deleted": int(dele.sum())}

    # ---- where does each re-ordered object go?
    inserts = []                                   # (pos, z, obj, mode)
    if moved_z.any():
        fixed = np.nonzero(~moved_z)[0]
        tb = sorted(set([shift(b) for b in ctx.top_bounds] + [len(data)]))
        for r in np.nonzero(moved_z)[0]:
            r = int(r)
            k = int(np.searchsorted(fixed, z[r], side="left")) - 1      # predecessor among fixed objects
            if k < 0:
                inserts.append((0, z[r], r, "full")); info["boundary"] += 1
                continue
            j = int(fixed[k])
            if ctx.nontrivial_clips(objs[r]) == ctx.nontrivial_clips(objs[j]):
                inserts.append((shift(objs[j][sp.END]), z[r], r, "inline:%d" % j)); info["inline"] += 1
            else:                                   # different clipping region: put it at a clip-free spot
                e = shift(objs[j][sp.END]); q = bisect_right(tb, e)
                inserts.append((tb[q] if q < len(tb) else len(data), z[r], r, "full"))
                info["boundary"] += 1; info["approx"] += 1

    def state_block(o, s):
        cap, join, miter, dash, gs = ctx.styles[o[sp.STYLE]]
        parts = []
        if gs:
            parts.append(gs + b" gs")
        if o[sp.FILL] >= 0:
            parts.append(_color_ops(*ctx.colors[o[sp.FILL]], False))
        if o[sp.STROKE] >= 0:
            parts.append(_color_ops(*ctx.colors[o[sp.STROKE]], True))
            parts.append(fmt(o[sp.LW] / s) + b" w")
            parts += [b"%d J" % cap, b"%d j" % join, fmt(miter) + b" M", _scale_dash(dash, s) + b" d"]
        return b"\n".join(parts) + b"\n"

    def cm_bytes(M):
        return b" ".join(fmt(v) for v in xf_.to6(M)) + b" cm\n"

    def obj_text(i):
        o = objs[i]
        return data[shift(o[sp.START]):shift(o[sp.END])]

    def wrapped_in_place(i):
        o = objs[i]
        P = xf_.M3(xf[i])
        M = xf_.M3(o[sp.CTM])
        L = M @ P @ np.linalg.inv(M)               # CTM_total = L @ M == M @ P
        if ctx.is_text[i]:
            # text: state set inside BT..ET (colour, font, Tc ...) must survive, so no q/Q -- undo the cm instead
            L6 = [round(v, 8) for v in xf_.to6(L)]
            Li = [round(v, 8) for v in xf_.to6(np.linalg.inv(xf_.M3(L6)))]
            return (b" ".join(fmt(v) for v in L6) + b" cm\n" + obj_text(i) + b"\n"
                    + b" ".join(fmt(v) for v in Li) + b" cm")
        s = xf_.det_scale(xf[i]) if keep_width else 1.0
        extra = b""
        if abs(s - 1.0) > 1e-9 and o[sp.STROKE] >= 0:
            dash = ctx.styles[o[sp.STYLE]][3]
            extra = fmt(o[sp.LW] / s) + b" w\n" + _scale_dash(dash, s) + b" d\n"
        return b"q " + cm_bytes(L) + extra + obj_text(i) + b"\nQ"

    def relocated(i, mode):
        o = objs[i]
        P = xf_.M3(xf[i]) if xf is not None else np.eye(3)
        M = xf_.M3(o[sp.CTM])
        s = xf_.det_scale(xf[i]) if (xf is not None and keep_width) else 1.0
        out = [b"\nq\n"]
        if mode == "full":                          # insertion point has an empty graphics state
            for cid in o[sp.CLIPS]:
                cs_, ce_, ctm = ctx.clips[cid]
                Mc = xf_.M3(ctm)
                out += [cm_bytes(Mc), data[shift(cs_):shift(ce_)], b"\n", cm_bytes(np.linalg.inv(Mc))]
            out += [state_block(o, s), cm_bytes(M @ P)]
        else:                                       # inline: same clipping as the predecessor, CTM = its CTM
            Mj = xf_.M3(objs[int(mode.split(":")[1])][sp.CTM])
            out += [state_block(o, s), cm_bytes(M @ P @ np.linalg.inv(Mj))]
        out += [obj_text(i), b"\nQ"]
        return b"".join(out)

    # ---- units: (start, end, kind, layer, text, z)
    units = []
    for i, o in enumerate(objs):
        lay = int(assign[i])
        s_, e_ = shift(o[sp.START]), shift(o[sp.END])
        layer = None if (lay == 0 and not wrap_unassigned) else lay
        if dele[i]:
            seg = data[s_:e_]
            if o[sp.OP] == "T":
                text = _strip_shows(seg)                           # keep the state operators, drop the glyphs
            elif o[sp.CLIP]:
                text = seg[:len(seg) - len(o[sp.OP])] + b"n"        # clip + paint in one: keep the clip, drop the paint
            else:
                text = b""
            units.append((s_, e_, 0, None, text, 0.0))
            continue
        if moved_z[i]:
            text = b""
        elif has_xf[i]:
            text = wrapped_in_place(i)
        else:
            text = data[s_:e_]
        units.append((s_, e_, 0, layer, text, 0.0))
    for pos, zz, r, mode in inserts:
        lay = int(assign[r])
        layer = None if (lay == 0 and not wrap_unassigned) else lay
        units.append((pos, pos, 1, layer, relocated(r, mode), float(zz)))
    units.sort(key=lambda u: (u[0], u[2], u[5]))

    out, pos, open_layer, pairs = [], 0, None, 0
    for s_, e_, _k, layer, text, _z in units:
        gap = data[pos:s_] if s_ > pos else b""
        if open_layer is not None and (layer != open_layer or gap.strip() != b""):
            out.append(b"\nEMC"); open_layer = None
        out.append(gap)
        if layer is not None and open_layer is None:
            out.append(b"/OC /L%d BDC\n" % layer); open_layer = layer; pairs += 1
        out.append(text)
        pos = max(pos, e_)
    if open_layer is not None:
        out.append(b"\nEMC")
    out.append(data[pos:])
    info["pairs"] = pairs
    return b"".join(out), info


def build_stream(data, objs, assign, strips=(), wrap_unassigned=False):
    """kept for compatibility: layers only"""
    class _C:
        pass
    c = _C(); c.data, c.objs = data, objs
    c.clips, c.top_bounds, c.colors, c.styles, c.trivial = [], [0], [], [], []
    s, info = build_stream_ex(c, assign, None, None, strips, wrap_unassigned)
    return s, info["pairs"]


def _filter_arr(arr, keep):
    """copy of a (possibly nested) OCG array without OCGs that are not in `keep` (set of objgen)."""
    out = pikepdf.Array()
    for it in arr:
        if isinstance(it, pikepdf.Array):
            sub = _filter_arr(it, keep)
            if len(sub):
                out.append(sub)
        elif isinstance(it, pikepdf.Dictionary):
            if tuple(it.objgen) in keep:
                out.append(it)
        else:
            out.append(it)                                  # labels (strings)
    return out


def _prune_config(cfg, keep):
    for k in ("/ON", "/OFF", "/Locked", "/Order"):
        if k in cfg and isinstance(cfg[k], pikepdf.Array):
            cfg[k] = _filter_arr(cfg[k], keep)
    if "/RBGroups" in cfg:
        groups = pikepdf.Array()
        for g in cfg.RBGroups:
            fg = _filter_arr(g, keep)
            if len(fg):
                groups.append(fg)
        cfg["/RBGroups"] = groups


def write_pdf(src_path, stream, layers, target, compress=True, texts=None):
    """layers: objects with .id .name .visible .ocg (objgen or None) .parent (layer id or None),
    in display order.  target: file path or file-like object."""
    pdf = pikepdf.open(src_path)
    page = pdf.pages[0]
    ocg = {}
    for L in layers:
        obj = None
        if getattr(L, "ocg", None):
            try:
                obj = pdf.get_object(tuple(L.ocg))
                if str(obj.get("/Type", "")) != "/OCG":
                    obj = None
            except Exception:
                obj = None
        if obj is None:
            obj = pdf.make_indirect(pikepdf.Dictionary(Type=pikepdf.Name.OCG, Name=L.name))
        else:
            obj.Name = L.name
        ocg[L.id] = obj
    keep = {tuple(o.objgen) for o in ocg.values()}
    if "/Resources" not in page.obj:
        page.obj.Resources = pikepdf.Dictionary()
    page.Resources["/Properties"] = pikepdf.Dictionary({"/L%d" % L.id: ocg[L.id] for L in layers})

    kids, ids = {}, {L.id for L in layers}
    for L in layers:
        kids.setdefault(L.parent if L.parent in ids else None, []).append(L)

    def order(parent):
        arr = pikepdf.Array()
        for L in kids.get(parent, []):
            arr.append(ocg[L.id])
            if L.id in kids:
                arr.append(order(L.id))
        return arr

    old = pdf.Root.get("/OCProperties")
    if old is not None:
        ocp = old
        ocp["/OCGs"] = pikepdf.Array([ocg[L.id] for L in layers])
        D = ocp.get("/D")
        if D is None:
            D = ocp["/D"] = pikepdf.Dictionary()
        for k in ("/ON", "/AS"):
            if k in D:
                del D[k]
        _prune_config(D, keep)
        if "/Configs" in ocp:
            for cfg in ocp.Configs:
                _prune_config(cfg, keep)
    else:
        ocp = pikepdf.Dictionary(OCGs=pikepdf.Array([ocg[L.id] for L in layers]))
        D = pikepdf.Dictionary()
        ocp["/D"] = D
        pdf.Root["/OCProperties"] = ocp
    D["/Order"] = order(None)
    D["/BaseState"] = pikepdf.Name.ON
    D["/OFF"] = pikepdf.Array([ocg[L.id] for L in layers if not L.visible])
    page.Contents = pdf.make_stream(stream)
    if texts:
        from . import textfont
        textfont.embed_fonts(pdf, texts)
    pdf.save(target, compress_streams=compress)
    return target
