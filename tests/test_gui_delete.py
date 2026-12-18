"""Headless GUI: select -> Delete key -> view rebuilt without the objects -> undo; menu action; status text."""
import os, sys, time
os.environ["QT_QPA_PLATFORM"] = "offscreen"
sys.path.insert(0, "/home/claude/layertool")
import numpy as np
from PySide6.QtCore import Qt, QPoint
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication
from layertool.app import MainWindow

SRC = "/home/claude/layertool/tests/data/text_sample.pdf"
app = QApplication([]); w = MainWindow(); w.resize(1400, 900); w.show(); R = []

def wait_for(cond, timeout=90):
    t = time.time()
    while time.time() - t < timeout:
        app.processEvents()
        if cond(): return True
        time.sleep(0.02)
    return False

def check(n, ok, extra=""):
    R.append(ok); print(("PASS " if ok else "FAIL ") + n + (f"  [{extra}]" if extra else ""), flush=True)

d = w.doc
w.open_path(SRC)
check("1 불러오기", wait_for(lambda: d.loaded and w.view.base is not None, 120))
n0 = d.n
txt = np.nonzero(d.ptype == 3)[0]
sel = txt[:12].astype(np.int32)
d.set_selection(sel)
w.view.setFocus(); app.processEvents()
from PySide6.QtGui import QKeySequence
acts = [a for m in w.menuBar().findChildren(type(w.menuBar().addMenu("x"))) for a in m.actions() if a.text() == "선택 개체 삭제"]
check("1b 편집 메뉴에 '선택 개체 삭제'가 Delete 단축키로 등록", len(acts) == 1 and acts[0].shortcut() == QKeySequence("Delete"))
acts[0].trigger(); app.processEvents()
check("2 Delete 키로 선택 개체 삭제", int(d.deleted.sum()) == 12 and len(d.selection) == 0 and "삭제" in w.msg_lbl.text(), w.msg_lbl.text()[:50])
check("3 스타일 개체 수가 줄어듦", sum(s.count for s in d.styles) == n0 - 12)
ok = wait_for(lambda: w._showing_rebuilt, 120)
check("4 화면이 삭제 상태로 다시 구성됨", ok)
check("5 삭제 개체는 클릭 선택 안 됨", d.pick((d.bbox[sel[3]][0] + d.bbox[sel[3]][2]) / 2, (d.bbox[sel[3]][1] + d.bbox[sel[3]][3]) / 2, 0.5) != int(sel[3]))
d.undo(); app.processEvents()
check("6 Ctrl+Z 되돌리기", int(d.deleted.sum()) == 0 and sum(s.count for s in d.styles) == n0)
w.restore_deleted_objects(); check("7 복원 메뉴 (삭제 없음 안내)", "복원할 삭제 개체가 없습니다" in w.msg_lbl.text())
d.set_selection(sel[:3]); w.delete_selected_objects(); w.restore_deleted_objects()
check("8 삭제 후 '모두 복원'", int(d.deleted.sum()) == 0 and "복원했습니다" in w.msg_lbl.text())
ok_all = all(R)
print("ALL OK" if ok_all else "SOME FAILED", flush=True)
for j in list(w.jobs):
    j.wait()
w.close(); app.processEvents()
os._exit(0 if ok_all else 1)
