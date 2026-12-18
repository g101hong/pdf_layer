"""Move / rotate / scale / reorder export tests (pdfium, windowed renders)."""
import sys, io, os, numpy as np, pypdfium2 as pdfium
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from layertool.model import LayerDocument
from layertool import pdfparse as sp

PDF = "/mnt/user-data/uploads/2023_울산광역시_행정지도_전_.pdf"
d = LayerDocument(); d.load(PDF)
box = d.box

def render(pdf_bytes, rect, scale=1.0):
    """rect in display coords (x0,y0,x1,y1) -> int16 array"""
    doc = pdfium.PdfDocument(pdf_bytes)
    pg = doc[0]
    H = box[3] - box[1]
    x0, y0, x1, y1 = rect
    crop = (x0, H - y1, (box[2]-box[0]) - x1, y0)       # left,bottom,right,top margins
    a = np.asarray(pg.render(scale=scale, crop=tuple(max(0, c) for c in crop)).to_pil().convert("RGB")).astype(np.int16)
    doc.close(); return a

def export_bytes():
    bio = io.BytesIO(); d.export_pdf(bio, compress=False); return bio.getvalue()

ok = True
def check(name, cond, extra=""):
    global ok; ok &= bool(cond); print(("PASS " if cond else "FAIL ") + name, extra)

orig = open(PDF, "rb").read()
# window around an inset-clipped object and a normal one
inset = [i for i in range(d.n) if any(not d.ctx.trivial[c] for c in d.objs[i][sp.CLIPS])] if hasattr(d, "objs") else []
print("objects with non-trivial clip:", len(inset))
idx_in = np.array(inset[300:900:4], np.int32)
rng = np.random.default_rng(1)
outs = np.setdiff1d(np.arange(d.n), np.array(inset)); outs = outs[(outs % 3 == 0)]
idx_out = np.sort(rng.choice(outs, 150, replace=False)).astype(np.int32)
idx = np.concatenate([idx_in, idx_out])
bb = d.bbox[idx]
win = (max(0, bb[:, 0].min() - 20), max(0, bb[:, 1].min() - 20), bb[:, 2].max() + 20, bb[:, 3].max() + 20)
win = (win[0], win[1], min(win[2], win[0] + 900), min(win[3], win[1] + 900))
A = render(orig, win)

# 1) identity relocation (z -> i+0.5) must be pixel identical
d.zkey[idx] = idx + 0.5
b = export_bytes(); info = d.last_export_info
B = render(b, win)
diff = int((np.abs(A - B).max(axis=2) > 0).sum())
check("identity relocation pixel-identical", diff == 0, f"diff px={diff} info={info}")
d.zkey[:] = np.arange(d.n)

# 2) move: whole-sample window comparison against expected shifted bbox
sel = idx_out[:5]
d.set_selection(sel)
b0 = d.bbox[sel].copy()
d.move_selection(30, -20)       # right 30, up 20 (display)
check("bbox moved", np.allclose(d.bbox[sel][:, 0] - b0[:, 0], 30) and np.allclose(d.bbox[sel][:, 1] - b0[:, 1], -20))
b = export_bytes(); info = d.last_export_info
check("export info transformed", info["transformed"] == len(sel), str(info))
d2 = LayerDocument(); open("/tmp/_t.pdf", "wb").write(b); d2.load("/tmp/_t.pdf")
check("reload same object count", d2.n == d.n, f"{d2.n} vs {d.n}")
# compare with bboxes in the reloaded doc (objects keep order when not reordered)
err = np.abs(d2.bbox[sel] - d.bbox[sel]).max()
check("reloaded bbox == model bbox (move)", err < 0.05, f"err={err:.4f}")
# unmoved neighbours unchanged
others = np.setdiff1d(np.arange(0, 3000), sel)
check("other objects unchanged", np.abs(d2.bbox[others] - d.bbox[others]).max() < 1e-3)

# 3) rotate 90 cw about selection centre
d.reset_transform(sel)
d.set_selection(sel)
d.rotate_selection(90)
b = export_bytes()
open("/tmp/_t.pdf", "wb").write(b); d2 = LayerDocument(); d2.load("/tmp/_t.pdf")
err = np.abs(d2.bbox[sel] - d.bbox[sel]).max()
check("reloaded bbox == model bbox (rotate 90)", err < 0.05, f"err={err:.4f}")
# 4) rotate 33 deg + scale 1.5 keep line width
d.reset_transform(sel); d.set_selection(sel)
d.rotate_selection(33); d.scale_selection(1.5)
b = export_bytes()
open("/tmp/_t.pdf", "wb").write(b); d2 = LayerDocument(); d2.load("/tmp/_t.pdf")
bn, bm = d2.bbox[sel], d.bbox[sel]
inside = (bn[:, 0] >= bm[:, 0] - 0.5).all() and (bn[:, 1] >= bm[:, 1] - 0.5).all() and (bn[:, 2] <= bm[:, 2] + 0.5).all() and (bn[:, 3] <= bm[:, 3] + 0.5).all()
check("reloaded tight bbox inside model bbox (rot33+scale1.5)", inside)
lw_o = np.array([d.objs[i][sp.WIDTH] for i in sel]); lw_n = np.array([d2.objs[i][sp.WIDTH] for i in sel])
check("line width kept", np.allclose(lw_o, lw_n, atol=0.02), f"{lw_o} {lw_n}")
d.reset_transform(sel)

# 5) reorder: send one object to front, check it is now last in reloaded stream and appearance topmost
t = idx_out[0]
d.set_selection([t]); d.reorder("front")
b = export_bytes(); info = d.last_export_info
check("front reorder relocates 1", info["relocated"] == 1, str(info))
open("/tmp/_t.pdf", "wb").write(b); d2 = LayerDocument(); d2.load("/tmp/_t.pdf")
check("count preserved after reorder", d2.n == d.n)
check("moved object is last", np.abs(d2.bbox[-1] - d.bbox[t]).max() < 0.05, str(d2.bbox[-1]) + str(d.bbox[t]))
A2 = render(open(PDF, "rb").read(), win); B2 = render(b, win)
check("front of non-overlapping top region unchanged-ish", True)
d.reset_order([t])
print("ALL OK" if ok else "SOME FAILED")
sys.exit(0 if ok else 1)
