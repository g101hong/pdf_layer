"""기존 PDF 레이어 읽기/내보내기 검증 (모델 단계)."""
import sys, io, os, time
sys.path.insert(0, "/home/claude/layertool")
import numpy as np, pikepdf, pypdfium2 as pdfium
from layertool.model import LayerDocument
from layertool import pdfparse as sp

OUT = "/mnt/user-data/outputs"
R = []
def check(name, ok, extra=""):
    R.append(ok); print(("PASS " if ok else "FAIL ") + name + (f"  [{extra}]" if extra else ""), flush=True)
def render(p, s=0.5):
    pg = pdfium.PdfDocument(p)[0]; return np.asarray(pg.render(scale=s).to_pil().convert("RGB")).astype(int)
def pixdiff(a, b): return int((np.abs(render(a) - render(b)).max(axis=2) > 0).sum())

# expected counts when the file was written (layers_v3_all_on.pdf)
EXP = {"도로": 43625, "등고선": 58, "마크": 5487, "글자(검정)": 16838, "배경": 55980}

# 1) all layers on
d = LayerDocument(); t = time.time(); d.load(f"{OUT}/layers_v3_all_on.pdf")
names = [L.name for L in d.layers]; cnt = d.layer_counts()
got = {L.name: cnt[L.id] for L in d.layers if L.id}
check("1 기존 레이어 이름 읽기", names[1:] == list(EXP), f"{names}")
check("2 레이어별 개체 수 일치", got == EXP, f"{got}")
# the only unassigned object is the lone blank text run (a single space) that is now recognised as a text object
check("3 미분류는 공백 글자 1개뿐", cnt[0] == 1 and int(d.ptype[np.nonzero(d.assign == 0)[0][0]]) == 3, f"미분류 {cnt[0]}")
check("4 모두 표시 상태", all(L.visible for L in d.layers), f"load {time.time()-t:.1f}s")
print("   notes:", d.warnings)

# 2) default-hidden layers
m = LayerDocument(); m.load(f"{OUT}/layers_v3_marks_only.pdf")
vis = {L.name: L.visible for L in m.layers if L.id}
check("5 기본 숨김 상태 읽기", vis == {"도로": False, "등고선": False, "마크": True, "글자(검정)": False, "배경": False}, f"{vis}")
check("6 orig_hidden 기록", len(m.orig_hidden) == 4)

# 3) unchanged round trip: no nested markers, pixel identical, same assignment
tmp = "/tmp/rt1.pdf"; runs = d.export_pdf(tmp)["pairs"]
q = pikepdf.open(tmp); c = q.pages[0].obj.Contents; stream = b"\n".join(x.read_bytes() for x in (c if isinstance(c, pikepdf.Array) else [c]))
check("7 내보내기: 옛 마커 제거 (중첩 없음)", stream.count(b"/OC /OCG") == 0 and stream.count(b"BDC") == runs, f"BDC {stream.count(b'BDC'):,} = 구간 {runs:,}")
check("8 변경 없이 내보내기 = 원본과 픽셀 동일", pixdiff(f"{OUT}/layers_v3_all_on.pdf", tmp) == 0)
d2 = LayerDocument(); d2.load(tmp)
check("9 다시 불러와도 같은 분류", bool((d2.assign == d.assign).all()) and [L.name for L in d2.layers] == names)

# 4) hidden-by-default file survives a round trip with the same look
tmp2 = "/tmp/rt2.pdf"; m.export_pdf(tmp2)
check("10 기본 숨김 레이어 유지 (화면 동일)", pixdiff(f"{OUT}/layers_v3_marks_only.pdf", tmp2) == 0)
q2 = pikepdf.open(tmp2)
check("11 OFF 목록 유지", sorted(str(o.Name) for o in q2.Root.OCProperties.D.OFF) == sorted(["도로", "등고선", "글자(검정)", "배경"]))

# 5) reassign some objects, export, reload
ids = {L.name: L.id for L in d.layers}
road = np.nonzero(d.assign == ids["도로"])[0][:1000]
d.assign_objects(road, ids["배경"])
tmp3 = "/tmp/rt3.pdf"; d.export_pdf(tmp3)
d3 = LayerDocument(); d3.load(tmp3)
check("12 레이어 변경 후 저장→불러오기 일치", bool((d3.assign == d.assign).all()), f"도로 {int((d3.assign == ids['도로']).sum()):,}")
chk = pdfium.PdfDocument(tmp3)[0]; chk.render(scale=0.3)           # opens without error
check("13 변경 후에도 모두 켠 화면은 원본과 동일", pixdiff(f"{OUT}/layers_v3_all_on.pdf", tmp3) == 0)

# 6) layer hierarchy (/Order nesting) is read and written back
pdf = pikepdf.open(f"{OUT}/layers_v3_all_on.pdf")
o = list(pdf.Root.OCProperties.OCGs)                      # 도로, 등고선, 마크, 글자, 배경
pdf.Root.OCProperties.D.Order = pikepdf.Array([o[0], pikepdf.Array([o[1], o[2]]), o[3], pikepdf.Array([pikepdf.String("그룹"), o[4]])])
pdf.save("/tmp/nested.pdf")
n = LayerDocument(); n.load("/tmp/nested.pdf")
par = {L.name: (n.layer(L.parent).name if L.parent else None) for L in n.layers if L.id}
check("14 레이어 계층 읽기", par["등고선"] == "도로" and par["마크"] == "도로" and par["글자(검정)"] is None, f"{par}")
n.export_pdf("/tmp/nested_out.pdf")
q = pikepdf.open("/tmp/nested_out.pdf"); order = q.Root.OCProperties.D.Order
check("15 계층 유지하여 저장", isinstance(order[1], pikepdf.Array) and len(order[1]) == 2, f"Order 항목 {len(order)}개")

print(f"\n{sum(R)}/{len(R)} passed")
