"""Deleting selected objects: paths, text blocks (colour hand-over), clip+paint objects, undo/redo, project file."""
import sys, io, os, re, numpy as np, pikepdf, pypdfium2 as pdfium
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from layertool.model import LayerDocument
from layertool import pdfparse as sp, textfont as tf

HERE = os.path.dirname(os.path.abspath(__file__))
PDF = os.path.join(HERE, "data", "text_sample.pdf")
ok = True


def check(name, cond, extra=""):
    global ok; ok &= bool(cond); print(("PASS " if cond else "FAIL ") + name, extra, flush=True)


def render(b, scale=3):
    d = pdfium.PdfDocument(b); a = np.asarray(d[0].render(scale=scale).to_pil().convert("L")).astype(np.int16); d.close(); return a


def export_bytes(doc):
    bio = io.BytesIO(); info = doc.export_pdf(bio, compress=False); return bio.getvalue(), info


def box_mask(shape, boxes, s=3.0, pad=1.5):
    m = np.zeros(shape, bool)
    for x0, y0, x1, y1 in boxes:
        m[max(0, int((y0 - pad) * s)):int((y1 + pad) * s) + 1, max(0, int((x0 - pad) * s)):int((x1 + pad) * s) + 1] = True
    return m


d = LayerDocument(); d.load(PDF)
n0 = d.n; orig = open(PDF, "rb").read(); A = render(orig)
paths = np.nonzero(d.ptype != 3)[0]; txt = np.nonzero(d.ptype == 3)[0]

# ---- 1) delete 60 paths
rng = np.random.default_rng(3)
sel = np.sort(rng.choice(paths, 60, replace=False)).astype(np.int32)
d.set_selection(sel)
nf, nt = d.delete_objects()
check("1 경로 60개 삭제 → 선택에서 빠짐, 카운트 반영", (nf, nt) == (60, 0) and len(d.selection) == 0 and int(d.deleted.sum()) == 60)
b, info = export_bytes(d)
d2 = LayerDocument(); open("/tmp/_del.pdf", "wb").write(b); d2.load("/tmp/_del.pdf")
check("2 저장 후 다시 열면 개체 수가 정확히 60개 줄어듦", d2.n == n0 - 60 and info["deleted"] == 60, f"{d2.n} vs {n0}-60")
keep = np.setdiff1d(np.arange(n0), sel)
err = np.abs(d2.bbox - d.bbox[keep]).max()
check("3 남은 개체의 위치는 그대로", err < 1e-6, f"max err {err:.2e}")
B = render(b)
diff = np.abs(A - B) > 24
mask = box_mask(diff.shape, [d.orig_bbox[i] for i in sel])
check("4 화면 변화는 삭제한 개체 영역 안에만 있음", int((diff & ~mask).sum()) == 0 and int(diff.sum()) > 0, f"밖 {int((diff & ~mask).sum())}px / 안 {int(diff.sum())}px")
d.undo()
check("5 되돌리기 → 모두 복원", int(d.deleted.sum()) == 0 and not d.is_modified())
b0, _ = export_bytes(d); check("6 복원 후 저장 = 원본 화면", int((np.abs(A - render(b0)) > 0).sum()) == 0)
d.redo(); check("7 다시 실행", int(d.deleted.sum()) == 60)
d.undo()

# ---- 2) text blocks whose colour is inherited by later blocks (the dangerous case)
carry = []                       # blocks that SET a colour inside and are followed by a block that does not
for k, i in enumerate(txt[:-1]):
    blk = d.data[d.objs[i][sp.START]:d.objs[i][sp.END]]
    nxt = d.data[d.objs[txt[k + 1]][sp.START]:d.objs[txt[k + 1]][sp.END]]
    if re.search(rb"\b(k|rg|g)\b", blk) and not re.search(rb"\b(k|rg|g|scn|sc)\b", nxt):
        carry.append(int(i))
carry = np.array(carry[:40], np.int32)
d.set_selection(carry); d.delete_objects()
b, info = export_bytes(d); B = render(b)
diff = np.abs(A - B) > 24
mask = box_mask(diff.shape, [d.orig_bbox[i] for i in carry])
check("8 색을 지정하는 글자 블록을 삭제해도 뒤 글자 색·상태는 유지", len(carry) >= 20 and int((diff & ~mask).sum()) == 0,
      f"대상 {len(carry)}개, 밖의 변경 {int((diff & ~mask).sum())}px")
d2 = LayerDocument(); open("/tmp/_del.pdf", "wb").write(b); d2.load("/tmp/_del.pdf")
check("9 글자 출력만 제거: 색 상태 연산은 남고, 해당 글자 개체는 사라짐 (295-40=255)", int((d2.ptype == 3).sum()) == len(txt) - len(carry),
      f"text objs {int((d2.ptype == 3).sum())}")
d.undo()

# ---- 3) delete all text
d.set_selection(txt); nf, nt = d.delete_objects()
b, _ = export_bytes(d); B = render(b)
tx = pdfium.PdfDocument(b)[0].get_textpage().get_text_range().strip()
diff = np.abs(A - B) > 24
mask = box_mask(diff.shape, [d.orig_bbox[i] for i in txt])
check("10 글자 295개 모두 삭제 → 텍스트 추출이 비어 있음", tx == "", repr(tx[:40]))
check("11 글자 밖의 화면은 변하지 않음", int((diff & ~mask).sum()) == 0 and int(diff.sum()) > 5000, f"밖 {int((diff & ~mask).sum())}px, 변경 {int(diff.sum())}px")
d.undo()

# ---- 4) mixed with layers / transform / typed-in text / project file
font = tf.default_font_path()
i_new = d.add_text(tf.TextItem("임시 글자 Temp", 200, 400, 14, (0, 0, 0), font))
L = d.add_layer("L1"); d.assign_objects(paths[:30], L.id)
d.set_selection(paths[30:40]); d.move_selection(15, 5)
mixed = np.concatenate([paths[20:34], [i_new]]).astype(np.int32)        # layered + moved + typed-in
d.set_selection(mixed); nf, nt = d.delete_objects()
check("12 섞어서 삭제 (레이어·이동된 개체·입력 글자)", (nf, nt) == (14, 1) and len(d.texts) == 0, f"{nf},{nt}")
b, info = export_bytes(d)
d2 = LayerDocument(); open("/tmp/_del.pdf", "wb").write(b); d2.load("/tmp/_del.pdf")
check("13 저장 → 개체 수 = 원본 - 14", d2.n == n0 - 14 and info["deleted"] == 14, f"{d2.n}")
check("14 레이어 개수/구간 정상", info["pairs"] >= 1, str(info))
d.save_project("/tmp/_pd.json")
dd = LayerDocument(); dd.load(PDF); dd.load_project("/tmp/_pd.json")
check("15 작업 파일에 삭제 상태 저장/복원", np.array_equal(np.nonzero(dd.deleted)[0], np.nonzero(d.deleted)[0]) and int(dd.deleted.sum()) == 14)
base = LayerDocument(); base.load(PDF); n_box = len(base.select_box(0, 0, base.W, base.H))
gone = set(np.nonzero(dd.deleted)[0].tolist()); inbox = set(base.select_box(0, 0, base.W, base.H).tolist()) & gone
sb = set(dd.select_box(0, 0, dd.W, dd.H).tolist())
p25 = int(paths[25]); g = dd.geometry_of(p25)[0][0][0]            # a point that really lies on a deleted object
check("16 삭제 개체는 박스선택·클릭에서 제외", not (sb & gone) and len(sb) == n_box - len(inbox) and dd.pick(g[0], g[1], 0.3) != p25,
      f"박스선택 {len(sb)} (기준 {n_box} - 삭제 {len(inbox)})")
dd.restore_deleted(); check("17 삭제한 개체 모두 복원", int(dd.deleted.sum()) == 0 and len(dd.select_box(0, 0, dd.W, dd.H)) == n_box)

# ---- 5) clip+paint object: clip must survive
pdf = pikepdf.new(); pdf.add_blank_page(page_size=(200, 100))
content = b"q\n0 0 1 rg\n10 10 80 80 re W f\n1 0 0 rg\n0 0 200 50 re f\nQ\n"
pdf.pages[0].Contents = pdf.make_stream(content); pdf.save("/tmp/_clip.pdf")
dc = LayerDocument(); dc.load("/tmp/_clip.pdf")
check("18 합성: 클립+칠 개체 인식", dc.n == 2 and dc.objs[0][sp.CLIP], f"n={dc.n}")
dc.set_selection([0]); dc.delete_objects()
bc, _ = export_bytes(dc)
img = np.asarray(pdfium.PdfDocument(bc)[0].render(scale=1).to_pil().convert("RGB")).astype(int)
def px(x, y): return tuple(img[100 - y, x])                  # PDF coords -> image
check("19 파란 칠은 사라지고 빨강은 클립 안에서만 보임", px(50, 70) == (255, 255, 255) and px(50, 25)[0] > 200 and px(50, 25)[1] < 40 and px(150, 25) == (255, 255, 255),
      f"in={px(50,25)} out={px(150,25)} blue_area={px(50,70)}")
print("ALL OK" if ok else "SOME FAILED"); sys.exit(0 if ok else 1)
