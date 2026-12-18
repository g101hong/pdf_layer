import sys, pickle, pikepdf
sys.path.insert(0, "/home/claude/layertool")
from layertool.colors import ColorTable
P = pickle.load(open("/tmp/parsed.pkl", "rb")); CM = pickle.load(open("/tmp/colormap.pkl", "rb"))
pdf = pikepdf.open("/mnt/user-data/uploads/2023_울산광역시_행정지도_전_.pdf")
ct = ColorTable(pdf, pdf.pages[0], P["colors"])
print("colours:", len(ct.rgb), "warnings:", set(ct.warnings))
ref = {**{("f", k): v for k, v in CM["fill"].items()}, **{("s", k): v for k, v in CM["stroke"].items()}}
mx, bad, n = 0, 0, 0
worst = []
for (t, cid), hx in ref.items():
    if hx is None: continue
    r = tuple(int(hx[i:i+2], 16) for i in (1, 3, 5)); o = ct.rgb[cid]
    d = max(abs(a - b) for a, b in zip(r, o)); mx = max(mx, d); n += 1
    if d > 3: bad += 1; worst.append((d, cid, hx, ct.hex(cid)))
print(f"compared {n} colour ids vs PyMuPDF: max channel diff = {mx}, ids differing by >3 = {bad}")
print(sorted(worst, reverse=True)[:5])
