"""다른 프로그램이 만든 것과 비슷한 레이어 구조(MC0 이름, 일반 마커, OCMD, 기본 숨김)로 검증."""
import sys
sys.path.insert(0, "/home/claude/layertool")
import numpy as np, pikepdf, pypdfium2 as pdfium
from layertool.model import LayerDocument

pdf = pikepdf.new()
page = pdf.add_blank_page(page_size=(200, 200))
A = pdf.make_indirect(pikepdf.Dictionary(Type=pikepdf.Name.OCG, Name="Walls"))
B = pdf.make_indirect(pikepdf.Dictionary(Type=pikepdf.Name.OCG, Name="치수선"))
M = pdf.make_indirect(pikepdf.Dictionary(Type=pikepdf.Name.OCMD, OCGs=pikepdf.Array([A, B])))
page.Resources = pikepdf.Dictionary(Properties=pikepdf.Dictionary(MC0=A, MC1=B, MC2=M))
content = (b"/OC /MC0 BDC 1 0 0 RG 10 w 20 20 m 180 20 l S EMC\n"
           b"/Artifact <</Type /Pagination>> BDC 0 0 1 RG 6 w 20 60 m 180 60 l S EMC\n"
           b"/OC /MC1 BDC 0 0.6 0 RG 6 w 20 100 m 180 100 l S EMC\n"
           b"/OC /MC2 BDC 0 0 0 RG 6 w 20 140 m 180 140 l S EMC\n"
           b"0.5 G 6 w 20 170 m 180 170 l S\n")
page.Contents = pdf.make_stream(content)
pdf.Root.OCProperties = pikepdf.Dictionary(OCGs=pikepdf.Array([A, B]),
        D=pikepdf.Dictionary(Order=pikepdf.Array([A, B]), OFF=pikepdf.Array([B])))
pdf.save("/tmp/syn.pdf")

R = []
def check(n, ok, extra=""):
    R.append(ok); print(("PASS " if ok else "FAIL ") + n + (f"  [{extra}]" if extra else ""))
def img(p, s=2):
    pg = pdfium.PdfDocument(p)[0]; return np.asarray(pg.render(scale=s).to_pil().convert("RGB")).astype(int)
def diff(a, b): return int((np.abs(img(a) - img(b)).max(axis=2) > 0).sum())

d = LayerDocument(); d.load("/tmp/syn.pdf")
names = [(L.name, L.visible) for L in d.layers]
check("1 레이어 이름(유니코드)/기본 숨김", names == [("미분류", True), ("Walls", True), ("치수선", False)], str(names))
check("2 개체 5개 매핑 (OCMD는 첫 레이어, 일반 마커·무마커는 미분류)", d.assign.tolist() == [1, 0, 2, 1, 0], str(d.assign.tolist()))
check("3 OCMD 단순화 안내", any("OCMD" in w for w in d.warnings), str(d.warnings))
d.export_pdf("/tmp/syn_rt.pdf", compress=False)
q = pikepdf.open("/tmp/syn_rt.pdf"); c = q.pages[0].obj.Contents
st = (c.read_bytes() if not isinstance(c, pikepdf.Array) else b"".join(x.read_bytes() for x in c))
check("4 일반 마커(/Artifact)는 보존, 옛 /OC 마커는 제거", b"/Artifact" in st and b"/MC0" not in st and b"/MC1" not in st, "")
# the OCMD block (green->black line) was simplified to Walls (visible); the original showed it only if A or B visible -> same
check("5 내보낸 파일 화면 = 원본 화면 (B 숨김 유지)", diff("/tmp/syn.pdf", "/tmp/syn_rt.pdf") == 0, f"{diff('/tmp/syn.pdf', '/tmp/syn_rt.pdf')}px")
# move the first line to the hidden layer -> it must disappear in the exported file
d.assign_objects([0], 2); d.export_pdf("/tmp/syn_moved.pdf", compress=False)
a = img("/tmp/syn_rt.pdf"); b = img("/tmp/syn_moved.pdf")
changed = int((np.abs(a - b).max(axis=2) > 0).sum())
check("6 숨김 레이어로 옮기면 화면에서 사라짐", changed > 500, f"{changed}px 변화")
d2 = LayerDocument(); d2.load("/tmp/syn_moved.pdf")
check("7 다시 불러오면 같은 분류", d2.assign.tolist() == d.assign.tolist(), str(d2.assign.tolist()))
print(f"\n{sum(R)}/{len(R)} passed")
