"""Existing text (BT..ET) recognised as objects: select, layer, move, rotate; verified with pdfium renders."""
import sys, io, os, numpy as np, pypdfium2 as pdfium
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from layertool.model import LayerDocument
from layertool import pdfparse as sp

PDF = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data", "text_sample.pdf")
ok = True
def check(name, cond, extra=""):
    global ok; ok &= bool(cond); print(("PASS " if cond else "FAIL ") + name, extra, flush=True)

def render(b, scale=3):
    d = pdfium.PdfDocument(b); a = np.asarray(d[0].render(scale=scale).to_pil().convert("L")).astype(np.int16); d.close(); return a

d = LayerDocument(); d.load(PDF)
txt = np.nonzero(d.ptype == 3)[0]
check("1 글자 개체 인식", len(txt) == 295, f"{len(txt)}개 / 전체 {d.n}")
check("2 글자 스타일 목록 항목", any(s.ptype == 3 for s in d.styles), f"{sum(1 for s in d.styles if s.ptype==3)}종")
orig = open(PDF, "rb").read(); A = render(orig)

# bbox accuracy: move every 3rd text off the page, the changed pixels must lie inside the bboxes of exactly those objects
sel = txt[::3]
d.set_selection(sel); d.move_selection(5000, 0)
bio = io.BytesIO(); d.export_pdf(bio, compress=False); B = render(bio.getvalue())
diff = np.abs(A - B) > 40
H, W = diff.shape; s = 3.0
mask = np.zeros_like(diff)
for i in sel:
    x0, y0, x1, y1 = d.orig_bbox[i]
    mask[max(0, int((y0 - 1) * s)):int((y1 + 1) * s) + 1, max(0, int((x0 - 1) * s)):int((x1 + 1) * s) + 1] = True
outside = int((diff & ~mask).sum())
check("3 이동한 글자 외 화면은 변하지 않음 (색/상태 누출 없음)", outside == 0, f"밖의 변경 픽셀 {outside}, 변경 {int(diff.sum())}")
cover = 0
vis = [i for i in sel if d.orig_bbox[i][2] - d.orig_bbox[i][0] >= 4]        # narrower ones are blanks (no ink)
for i in vis:
    x0, y0, x1, y1 = d.orig_bbox[i]
    sub = diff[max(0, int((y0 - 1) * s)):int((y1 + 1) * s) + 1, max(0, int((x0 - 1) * s)):int((x1 + 1) * s) + 1]
    cover += int(sub.any())
check("4 폭 4pt 이상 글자는 모두 실제로 잉크가 이동함", cover == len(vis), f"{cover}/{len(vis)}")
d.undo()

# layer: assign all text to a layer, all-on == original, off == text removed
L = d.add_layer("글자"); d.assign_objects(txt, L.id)
bio = io.BytesIO(); info = d.export_pdf(bio, compress=False)
C = render(bio.getvalue())
check("5 글자 레이어 지정 후 모두 표시 = 원본", int((np.abs(A - C) > 0).sum()) == 0, f"BDC {info['pairs']}")
L.visible = False
bio2 = io.BytesIO(); d.export_pdf(bio2, compress=False)
import pikepdf
q = pikepdf.open(io.BytesIO(bio2.getvalue())); off = [str(o.Name) for o in q.Root.OCProperties.D.OFF]
Dd = render(bio2.getvalue())
check("6 글자 레이어 끄면 글자만 사라짐", off == ["글자"] and int((np.abs(A - Dd) > 40).sum()) > 2000, f"OFF={off} 변화 {int((np.abs(A-Dd)>40).sum())}px")
L.visible = True

# rotate + scale a text object: reload and compare polygon
t = txt[10]
d.set_selection([t]); d.rotate_selection(30); d.scale_selection(1.5)
bio = io.BytesIO(); d.export_pdf(bio, compress=False)
open("/tmp/_tx.pdf", "wb").write(bio.getvalue())
d2 = LayerDocument(); d2.load("/tmp/_tx.pdf")
t2 = np.nonzero(d2.ptype == 3)[0]
check("7 회전·크기 저장 후 다시 열어도 글자 개체 수 동일", len(t2) == len(txt), f"{len(t2)}")
err = np.abs(d2.bbox[t2[10]] - d.bbox[t]).max()
check("8 회전·크기 저장 후 bbox 일치", err < 0.6, f"err={err:.3f}")
# state leakage with rotation: everything else unchanged
E = render(bio.getvalue())
mask = np.zeros_like(diff)
for bb in (d.orig_bbox[t], d.bbox[t]):
    mask[max(0, int((bb[1] - 2) * s)):int((bb[3] + 2) * s) + 1, max(0, int((bb[0] - 2) * s)):int((bb[2] + 2) * s) + 1] = True
dd = (np.abs(A - E) > 40) & ~mask
check("9 회전한 글자 외 화면은 변하지 않음", int(dd.sum()) == 0, f"{int(dd.sum())}px")
print("ALL OK" if ok else "SOME FAILED"); sys.exit(0 if ok else 1)
