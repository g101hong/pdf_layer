"""Headless GUI test (QT_QPA_PLATFORM=offscreen): drives the real window with simulated mouse input."""
import os, sys, time, json
os.environ["QT_QPA_PLATFORM"] = "offscreen"
sys.path.insert(0, "/home/claude/layertool")
import numpy as np
from PySide6.QtCore import Qt, QPoint
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication
import pypdfium2 as pdfium
from layertool.app import MainWindow

SRC = "/mnt/user-data/uploads/2023_울산광역시_행정지도_전_.pdf"
app = QApplication([])
w = MainWindow(); w.show()
R = []


def wait_for(cond, timeout=90):
    t = time.time()
    while time.time() - t < timeout:
        app.processEvents()
        if cond():
            return True
        time.sleep(0.02)
    return False


def check(name, ok, extra=""):
    R.append((name, ok)); print(("PASS " if ok else "FAIL ") + name + (f"  [{extra}]" if extra else ""), flush=True)


def settle():
    """wait until the view has a freshly rendered base image"""
    w.view.base = None
    w.view.schedule_render()
    return wait_for(lambda: w.view.base is not None, 60)


def click_page(px, py, mods=Qt.NoModifier):
    x, y = w.view.p2w(px, py)
    QTest.mouseClick(w.view, Qt.LeftButton, mods, QPoint(int(round(x)), int(round(y))))
    app.processEvents()


d = w.doc
t0 = time.time()
w.open_path(SRC)
check("1 PDF 불러오기", wait_for(lambda: d.loaded and w.view.base is not None, 120), f"{time.time()-t0:.1f}s, 개체 {d.n:,}, 스타일 {len(d.styles)}")
w.view.setFocus(); app.processEvents()
w.grab().save("/tmp/gui_1_loaded.png")

# ---- zoom to the school/library/police area
w.view.set_view_rect(1500, 1060, 150, 100)
check("2 확대 후 타일 렌더링", settle(), f"배율 {w.view.scale:.2f}")
w.grab().save("/tmp/gui_2_zoom.png")

# ---- click select (school flag icon object #92952)
i0 = 92952
g = d.geometry_of(i0)[0][0]                       # a point that really lies on the flag outline
cx, cy = float(g[0][0]), float(g[0][1])
bb = d.bbox[i0]
click_page(cx, cy)
sel = d.selection
check("3 클릭 선택 (학교 기호)", i0 in set(sel.tolist()), f"선택 {len(sel)}개 {sel[:5].tolist()}")
w.grab().save("/tmp/gui_3_click.png")

# ---- click in empty area clears
click_page((bb[0] + bb[2]) / 2 + 0.0, bb[1] - 6.0)          # just above the icon: must NOT pick the flag
check("4 아이콘 바로 옆 클릭은 다른 개체/해제", i0 not in set(d.selection.tolist()), f"선택 {len(d.selection)}개 {d.selection[:3].tolist()}")

# ---- select similar
click_page(cx, cy)
n_before = len(d.selection)
w.select_similar()
check("5 같은 스타일 모두 선택", len(d.selection) >= n_before, f"{n_before} → {len(d.selection)}개")

# ---- default layers + assign
d.add_default_layers(); app.processEvents()
ids = {L.name: L.id for L in d.layers}
w.layer_list.setCurrentRow([L.name for L in d.layers].index("마크"))
t = time.time(); w.btn_assign.click(); app.processEvents()
moved = int((d.assign == ids["마크"]).sum())
check("6 선택 개체 → 마크 레이어 이동", moved == len(d.selection) and moved > 0, f"{moved}개, {1000*(time.time()-t):.0f}ms")

# ---- undo / redo
d.undo(); app.processEvents(); u = int((d.assign == ids["마크"]).sum())
d.redo(); app.processEvents(); r = int((d.assign == ids["마크"]).sum())
check("7 되돌리기/다시 실행", u == 0 and r == moved, f"undo→{u}, redo→{r}")

# ---- box select around the icons (drag with the mouse)
x0, y0 = w.view.p2w(1500, 1060); x1, y1 = w.view.p2w(1650, 1160)
QTest.mousePress(w.view, Qt.LeftButton, Qt.NoModifier, QPoint(int(x0) + 5, int(y0) + 5))
QTest.mouseMove(w.view, QPoint(int(x0) + 200, int(y0) + 150)); QTest.mouseMove(w.view, QPoint(int(x1) - 5, int(y1) - 5))
QTest.mouseRelease(w.view, Qt.LeftButton, Qt.NoModifier, QPoint(int(x1) - 5, int(y1) - 5)); app.processEvents()
check("8 드래그 박스 선택", len(d.selection) > 50, f"{len(d.selection)}개")
w.grab().save("/tmp/gui_4_box.png")

# ---- type filter: only fill shapes
for pt, cb in w.chk_types:
    cb.setChecked(pt == 1)
app.processEvents()
QTest.mousePress(w.view, Qt.LeftButton, Qt.NoModifier, QPoint(int(x0) + 5, int(y0) + 5))
QTest.mouseMove(w.view, QPoint(int(x1) - 5, int(y1) - 5)); QTest.mouseMove(w.view, QPoint(int(x1) - 4, int(y1) - 4))
QTest.mouseRelease(w.view, Qt.LeftButton, Qt.NoModifier, QPoint(int(x1) - 4, int(y1) - 4)); app.processEvents()
only_fill = bool((d.ptype[d.selection] != 0).all()) if len(d.selection) else False
check("9 선택 대상 필터(면만)", only_fill and len(d.selection) > 0, f"{len(d.selection)}개 (선 제외 확인)")
for pt, cb in w.chk_types: cb.setChecked(True)
app.processEvents()

# ---- style panel: click first row selects the whole style
w.style_tbl.selectRow(0); app.processEvents()
top = d.styles[w._style_order[0]]
check("10 스타일 목록 선택", len(d.selection) == top.count, f"최다 스타일 {top.count:,}개 선택")
w.grab().save("/tmp/gui_5_style.png")

# ---- assign the whole style to 도로 (like the app workflow) and check mixed-layer column
w.layer_list.setCurrentRow([L.name for L in d.layers].index("도로"))
w.btn_assign.click(); app.processEvents()
check("11 스타일 전체 → 도로 레이어", int((d.assign == ids["도로"]).sum()) == top.count, f"{top.count:,}개")
txt = w.style_tbl.item(0, 4).text()
check("12 스타일 표의 '현재 레이어' 갱신", "도로" in txt, txt)

# ---- visibility: hide 마크 and 도로, view is rebuilt
w.view.set_view_rect(1500, 1060, 150, 100); settle()
before = w.view.grab().toImage().copy()
d.set_visible(ids["마크"], False); d.set_visible(ids["도로"], False); app.processEvents()
t = time.time()
ok = wait_for(lambda: w._showing_rebuilt, 60); settle()
dt = time.time() - t
after = w.view.grab().toImage().copy()
diff = sum(1 for x in range(0, before.width(), 4) for y in range(0, before.height(), 4) if before.pixel(x, y) != after.pixel(x, y))
check("13 레이어 숨김 → 화면 반영", ok and diff > 200, f"갱신 {dt:.1f}s, 달라진 샘플 {diff}")
w.grab().save("/tmp/gui_6_hidden.png")
# hidden objects are not pickable
click_page(cx, cy)
check("14 숨긴 레이어 개체는 선택 안 됨", not any(d.assign[d.selection] == ids["마크"]) if len(d.selection) else True)

# ---- show again
d.set_visible(ids["마크"], True); d.set_visible(ids["도로"], True); app.processEvents()
ok = wait_for(lambda: not w._showing_rebuilt, 30); settle()
check("15 다시 표시 → 원본 문서로 복귀", ok)

# ---- project save / load
d.save_project("/tmp/t.layerproj.json")
a0 = d.assign.copy(); d.assign[:1000] = 3
d.load_project("/tmp/t.layerproj.json")
check("16 작업 저장/불러오기", bool((d.assign == a0).all()), f"RLE {len(json.load(open('/tmp/t.layerproj.json'))['assign_rle'])}구간")

# ---- export through the GUI path, then verify
d.set_visible(ids["마크"], False)
out = "/tmp/t_export.pdf"; done = []
w.export_to(out, lambda runs: done.append(runs))
check("17 레이어 PDF 내보내기", wait_for(lambda: bool(done), 120), f"{os.path.getsize(out)/1e6:.1f} MB" if os.path.exists(out) else "")
import pikepdf
q = pikepdf.open(out)
names = [str(o.Name) for o in q.Root.OCProperties.OCGs]; off = [str(o.Name) for o in q.Root.OCProperties.D.OFF]
check("18 OCG 이름/기본 숨김 상태", "마크" in names and off == ["마크"], f"{names} OFF={off}")
d.set_visible(ids["마크"], True)
d.export_pdf("/tmp/t_export_on.pdf")
def render(p, s=0.5):
    pg = pdfium.PdfDocument(p)[0]; return np.asarray(pg.render(scale=s).to_pil().convert("RGB")).astype(int)
diff_px = int((np.abs(render(SRC) - render("/tmp/t_export_on.pdf")).max(axis=2) > 0).sum())
check("19 모든 레이어 켬 = 원본 (픽셀 차이 0)", diff_px == 0, f"차이 {diff_px}px")

w.close()
print(f"\n{sum(ok for _, ok in R)}/{len(R)} passed")
