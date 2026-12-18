"""Typed-in text: add / edit / delete / undo / layers / transforms / save+reload / project file."""
import sys, io, os, numpy as np, pikepdf, pypdfium2 as pdfium
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from layertool.model import LayerDocument
from layertool import textfont as tf, pdfparse as sp

PDF = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data", "text_sample.pdf")
ok = True
def check(name, cond, extra=""):
    global ok; ok &= bool(cond); print(("PASS " if cond else "FAIL ") + name, extra, flush=True)
def render(b, scale=3):
    d = pdfium.PdfDocument(b); a = np.asarray(d[0].render(scale=scale).to_pil().convert("L")).astype(np.int16); d.close(); return a
def export_bytes(doc):
    bio = io.BytesIO(); info = doc.export_pdf(bio, compress=False); return bio.getvalue(), info

d = LayerDocument(); d.load(PDF)
n0 = d.n; font = tf.default_font_path()
A = render(open(PDF, "rb").read())
H = d.box[3]
TXT = "울산광역시 Ulsan City ①㎡℃ ★→© & <>#@%"
i = d.add_text(tf.TextItem(TXT, 100, 300, 24, (255, 0, 0), font))
check("1 글자 추가 → 개체 생성", d.n == n0 + 1 and d.ptype[i] == 3 and i == n0, f"index {i}, n {d.n}")
bb = d.bbox[i]
check("2 bbox 가 글자 영역", 150 < bb[2] - bb[0] < 600 and 15 < bb[3] - bb[1] < 40, f"{bb.round(1)}")
check("3 스타일 목록에 글자 스타일 추가", any(s.ptype == 3 and s.fill == "#ff0000" and s.count == 1 for s in d.styles))
b, info = export_bytes(d)
pg = pdfium.PdfDocument(b)[0]
check("4 저장 파일에서 글자 추출 (한글·영문·특수문자)", TXT in pg.get_textpage().get_text_range().replace("\r\n", "\n"), repr(pg.get_textpage().get_text_range()[-50:]))
B = render(b); y0, y1 = int((bb[1] - 3) * 3), int((bb[3] + 3) * 3)
check("5 글자가 bbox 안에 그려짐 / 그 밖의 화면은 그대로", int(((np.abs(A - B) > 40)[:y0].sum() + (np.abs(A - B) > 40)[y1:].sum())) == 0 and int((np.abs(A - B) > 40).sum()) > 500)
# layer
L = d.add_layer("메모"); d.assign_objects([i], L.id)
b, info = export_bytes(d)
q = pikepdf.open(io.BytesIO(b)); names = [str(o.Name) for o in q.Root.OCProperties.OCGs]
check("6 새 글자를 레이어에 지정해 저장", "메모" in names and info["pairs"] == 1, f"{names} pairs={info['pairs']}")
L.visible = False; b, _ = export_bytes(d); C = render(b)
check("7 그 레이어 끄면 글자 안 보임", int((np.abs(A - C) > 40).sum()) == 0)
L.visible = True
# move + rotate
d.set_selection([i]); d.move_selection(40, 25); d.rotate_selection(20)
b, _ = export_bytes(d)
d2 = LayerDocument(); open("/tmp/_nt.pdf", "wb").write(b); d2.load("/tmp/_nt.pdf")
t2 = np.nonzero(d2.ptype == 3)[0]
nt = [j for j in t2 if "울산광역시 Ulsan" in d2.objs[j][sp.TEXT][3]]
check("8 이동+회전 저장 → 다시 열면 글자 개체로 인식, 내용 유지", len(nt) == 1, f"{d2.objs[nt[0]][sp.TEXT][3]!r}" if nt else "")
if nt:
    e = np.abs(d2.bbox[nt[0]] - d.bbox[i]).max(); check("9 다시 연 bbox 가 모델과 일치 (회전 포함)", e < 3.0, f"err={e:.2f} (tight vs loose)")
d.reset_transform([i])
# edit
d.edit_text(0, tf.TextItem("수정된 글자 Edited ㉠", 100, 300, 24, (0, 0, 255), font))
check("10 글자 편집", d.texts[0].text.startswith("수정된") and d.sig[i] != 0 and d.bbox[i][2] > d.bbox[i][0])
b, _ = export_bytes(d); tx = pdfium.PdfDocument(b)[0].get_textpage().get_text_range()
check("11 편집 내용이 저장 파일에 반영", "수정된 글자 Edited ㉠" in tx and "Ulsan" not in tx.split("\n")[-1])
d.undo(); check("12 되돌리기 (편집)", d.texts[0].text.startswith("울산광역시"))
d.redo(); check("13 다시 실행 (편집)", d.texts[0].text.startswith("수정된"))
# project file
d.save_project("/tmp/_p.json")
dd = LayerDocument(); dd.load(PDF); dd.load_project("/tmp/_p.json")
check("14 작업 파일 저장/불러오기에 입력 글자 포함", dd.n == n0 + 1 and dd.texts[0].text.startswith("수정된") and dd.assign[n0] == L.id, f"assign={dd.assign[n0]}")
# second text, delete first, undo
j = d.add_text(tf.TextItem("두 번째\nline 2", 300, 200, 14, (0, 0, 0), font, "center"))
check("15 두 번째 글자 (여러 줄)", d.n == n0 + 2 and d.bbox[j][3] - d.bbox[j][1] > 25)
d.delete_text(0)
check("16 글자 삭제", d.n == n0 + 1 and d.texts[0].text.startswith("두 번째"))
d.undo(); check("17 삭제 되돌리기", d.n == n0 + 2 and d.texts[0].text.startswith("수정된") and d.assign[n0] == L.id)
while d._undo:
    d.undo()
check("18 모두 되돌리면 원래 상태", len(d.texts) == 0 and d.n == n0, f"texts={len(d.texts)} n={d.n}")
check("19 개체 수 불일치 없음 (행 배열 길이)", all(len(getattr(d, nm)) == d.n for nm in d._ROW_ARRAYS))
b, _ = export_bytes(d); check("20 원래 상태 저장 = 원본 화면", int((np.abs(A - render(b)) > 0).sum()) == 0)
print("ALL OK" if ok else "SOME FAILED"); sys.exit(0 if ok else 1)
