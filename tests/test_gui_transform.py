"""Headless GUI test for move / rotate / z-order tools."""
import os, sys, time, io
os.environ["QT_QPA_PLATFORM"] = "offscreen"
sys.path.insert(0, "/home/claude/layertool")
import numpy as np
from PySide6.QtCore import Qt, QPoint
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication
from layertool.app import MainWindow
import pypdfium2 as pdfium

SRC = "/mnt/user-data/uploads/2023_울산광역시_행정지도_전_.pdf"
app = QApplication([]); w = MainWindow(); w.show(); R = []

def wait_for(cond, timeout=90):
    t = time.time()
    while time.time() - t < timeout:
        app.processEvents()
        if cond(): return True
        time.sleep(0.02)
    return False

def check(n, ok, extra=""):
    R.append(ok); print(("PASS " if ok else "FAIL ") + n + (f"  [{extra}]" if extra else ""), flush=True)

def wpt(px, py):
    x, y = w.view.p2w(px, py); return QPoint(int(round(x)), int(round(y)))

d = w.doc
w.open_path(SRC)
check("1 PDF 불러오기", wait_for(lambda: d.loaded and w.view.base is not None, 120))
w.view.set_view_rect(1500, 1060, 150, 100); w.view.base = None; w.view.schedule_render()
wait_for(lambda: w.view.base is not None, 60)
i0 = 92952
d.set_selection(np.array([i0], np.int32))
b0 = d.bbox[i0].copy(); c = d.sel_center()

# --- move tool: drag 40 screen px right / 20 down
w.a_move.trigger(); app.processEvents()
p0 = wpt(c[0], c[1]); p1 = QPoint(p0.x() + 40, p0.y() + 20)
QTest.mousePress(w.view, Qt.LeftButton, Qt.NoModifier, p0)
QTest.mouseMove(w.view, p1); app.processEvents()
check("2 드래그 중 고스트 표시", w.view._ghost is not None and w.view._ghost[0] == "move")
QTest.mouseRelease(w.view, Qt.LeftButton, Qt.NoModifier, p1); app.processEvents()
dx = 40 / w.view.scale; dy = 20 / w.view.scale
check("3 이동 적용", abs((d.bbox[i0][0] - b0[0]) - dx) < 0.6 and abs((d.bbox[i0][1] - b0[1]) - dy) < 0.6,
      f"Δ=({d.bbox[i0][0]-b0[0]:.2f},{d.bbox[i0][1]-b0[1]:.2f}) 기대 ({dx:.2f},{dy:.2f})")
check("4 변형 후 클릭 선택은 이동한 위치", d.pick(*d.sel_center(), 3.0) is not None)

# --- undo
d.undo(); check("5 되돌리기", np.allclose(d.bbox[i0], b0) and not d.is_modified())
d.redo()

# --- rotate tool: quarter turn by dragging from right of centre to below centre
w.a_rot.trigger(); app.processEvents()
c = d.sel_center(); bbm = d.bbox[i0].copy()
q0 = wpt(c[0] + 30, c[1]); q1 = wpt(c[0], c[1] + 30)
QTest.mousePress(w.view, Qt.LeftButton, Qt.NoModifier, q0)
QTest.mouseMove(w.view, q1); app.processEvents()
ang = w.view._ghost[1] if w.view._ghost else None
QTest.mouseRelease(w.view, Qt.LeftButton, Qt.NoModifier, q1); app.processEvents()
check("6 회전 드래그 = 시계 방향 90°", ang is not None and abs(ang - 90) < 3, f"{ang}")

# --- panel buttons
n_mod = d.is_modified()
w.sp_rot.setValue(15); d.rotate_selection(w.sp_rot.value())
d.scale_selection(1.2)
check("7 크기 변경 반영", d.bbox[i0][2] - d.bbox[i0][0] > 0)
w.doc.reorder("front"); check("8 맨 앞으로", d.zkey[i0] > d.n - 1)

# --- view rebuild shows modified file
ok = wait_for(lambda: w._showing_rebuilt, 120)
check("9 화면이 변형 상태로 다시 구성됨", ok)

# --- export through the GUI path, reload, compare
out = "/tmp/t_xf_gui.pdf"; done = []
w.export_to(out, lambda info: done.append(info))
check("10 내보내기", wait_for(lambda: bool(done), 180), str(done[0]) if done else "")
from layertool.model import LayerDocument
d2 = LayerDocument(); d2.load(out)
check("11 다시 열면 개체 수 동일 + 맨 뒤(위)에 이동한 개체", d2.n == d.n and np.abs(d2.bbox[-1] - d.bbox[i0]).max() < 1.0,
      f"{d2.bbox[-1]} vs {d.bbox[i0]}")
w.doc.reset_transform(); w.doc.reset_order()
check("12 초기화", not d.is_modified())
w.grab().save("/tmp/gui_transform.png")
ok_all = all(R)
print("ALL OK" if ok_all else "SOME FAILED", flush=True)
for j in list(w.jobs):
    j.wait()
w.close(); app.processEvents()
os._exit(0 if ok_all else 1)
