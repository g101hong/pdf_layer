"""Headless GUI test: text tool (click -> dialog -> text object), double-click edit, move, delete, undo, export."""
import os, sys, time, io
os.environ["QT_QPA_PLATFORM"] = "offscreen"
sys.path.insert(0, "/home/claude/layertool")
import numpy as np
from PySide6.QtCore import Qt, QPoint
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QDialog, QMessageBox
import pypdfium2 as pdfium
from layertool import app as appmod
from layertool.app import MainWindow

SRC = "/home/claude/layertool/tests/data/text_sample.pdf"
app = QApplication([]); w = MainWindow(); w.resize(1400, 900); w.show(); R = []
QMessageBox.information = staticmethod(lambda *a, **k: None)      # no modal boxes in a headless run
QMessageBox.critical = staticmethod(lambda *a, **k: print("CRITICAL:", a[1:], flush=True))


def wait_for(cond, timeout=90):
    t = time.time()
    while time.time() - t < timeout:
        app.processEvents()
        if cond():
            return True
        time.sleep(0.02)
    return False


def check(n, ok, extra=""):
    R.append(ok); print(("PASS " if ok else "FAIL ") + n + (f"  [{extra}]" if extra else ""), flush=True)


def wpt(px, py):
    x, y = w.view.p2w(px, py); return QPoint(int(round(x)), int(round(y)))


# dialog stub: fills the real dialog widgets, then accepts
script = {"text": "테스트 글자 Test ★ #1\n두 번째 줄", "size": 18.0}


def fake_exec(self):
    self.edit.setPlainText(script["text"]); self.size.setValue(script["size"]); return QDialog.Accepted


appmod.TextDialog.exec = fake_exec

d = w.doc
w.open_path(SRC)
check("1 PDF 불러오기 (글자 개체 295)", wait_for(lambda: d.loaded and w.view.base is not None, 120) and int((d.ptype == 3).sum()) == 295)
n0 = d.n
check("2 글자 필터 체크박스 / 스타일 목록에 글자 행", any(pt == 3 for pt, _ in w.chk_types) and any(d.styles[s].ptype == 3 for s in w._style_order))

# select an existing PDF text by click
t0 = int(np.nonzero(d.ptype == 3)[0][40]); bb = d.bbox[t0]
w.a_sel.trigger(); app.processEvents()
QTest.mouseClick(w.view, Qt.LeftButton, Qt.NoModifier, wpt((bb[0] + bb[2]) / 2, (bb[1] + bb[3]) / 2)); app.processEvents()
check("3 PDF 글자 클릭 선택", t0 in d.selection.tolist() and "PDF 글자" in w.info.text(), w.info.text().split("<br>")[-1][:60])
w.edit_selected_text()                      # existing text: information box only (stubbed)
check("3b 기존 글자는 내용 편집 안 됨", len(d.texts) == 0)
# text tool
d.clear_selection()
w.a_text.trigger(); app.processEvents()
click = (300.0, 300.0)
QTest.mouseClick(w.view, Qt.LeftButton, Qt.NoModifier, wpt(*click)); app.processEvents()
check("4 글자 도구 클릭 → 입력 글자 생성", len(d.texts) == 1 and d.n == n0 + 1, f"texts={len(d.texts)}")
bb = d.bbox[n0]
check("5 클릭 위치가 글자 왼쪽 위", abs(bb[0] - click[0]) < 1.0 and abs(bb[1] - click[1]) < 12.0, f"{bb.round(1)}")
check("6 새 글자가 선택되고 정보창에 내용 표시", n0 in d.selection.tolist() and "테스트 글자" in w.info.text())
ok = wait_for(lambda: w._showing_rebuilt, 120)
check("7 화면이 입력 글자가 포함된 PDF 로 다시 구성됨", ok)
w.view.base = None; w.view.schedule_render(); wait_for(lambda: w.view.base is not None, 60)
img, bx, by, bw, bh, bs = w.view.base
arr = np.frombuffer(img.constBits(), np.uint8).reshape(img.height(), img.bytesPerLine())[:, :img.width() * 3].reshape(img.height(), img.width(), 3).astype(int)
x0 = int((bb[0] - bx) * bs); x1 = int((bb[2] - bx) * bs); y0 = int((bb[1] - by) * bs); y1 = int((bb[3] - by) * bs)
reg = arr[max(0, y0):y1, max(0, x0):x1]
check("8 글자 영역에 잉크 존재", reg.size > 0 and int((reg.sum(2) < 600).sum()) > 80, f"{int((reg.sum(2) < 600).sum())}px")

# double-click edit
w.a_sel.trigger(); app.processEvents(); d.clear_selection()
script.update(text="수정 후 Edited ㉠", size=22.0)
p = wpt((bb[0] + bb[2]) / 2, (bb[1] + bb[3]) / 2)
QTest.mouseDClick(w.view, Qt.LeftButton, Qt.NoModifier, p); app.processEvents()
check("9 더블클릭 편집", d.texts[0].text == "수정 후 Edited ㉠" and d.texts[0].size == 22.0, d.texts[0].text)

# move with the move tool
w.a_move.trigger(); app.processEvents()
b0 = d.bbox[n0].copy(); c = d.sel_center()
p0 = wpt(c[0], c[1]); p1 = QPoint(p0.x() + 30, p0.y() + 15)
QTest.mousePress(w.view, Qt.LeftButton, Qt.NoModifier, p0); QTest.mouseMove(w.view, p1)
QTest.mouseRelease(w.view, Qt.LeftButton, Qt.NoModifier, p1); app.processEvents()
check("10 입력 글자 이동", abs((d.bbox[n0][0] - b0[0]) - 30 / w.view.scale) < 0.6)
# layer
L = d.add_layer("메모"); w.assign_to(L.id)
check("11 입력 글자를 레이어로 이동", d.assign[n0] == L.id)
# export
out = "/tmp/t_text_gui.pdf"; done = []
w.export_to(out, lambda info: done.append(info))
check("12 내보내기", wait_for(lambda: bool(done), 180), str(done[0]) if done else "")
pg = pdfium.PdfDocument(out)[0]
check("13 저장 파일에서 글자 추출", "수정 후 Edited ㉠" in pg.get_textpage().get_text_range())
# delete + undo
w.delete_selected_texts()
check("14 삭제", len(d.texts) == 0 and d.n == n0)
d.undo(); check("15 삭제 되돌리기", len(d.texts) == 1 and d.n == n0 + 1 and d.assign[n0] == L.id)
w.grab().save("/tmp/gui_text.png")
ok_all = all(R)
print("ALL OK" if ok_all else "SOME FAILED", flush=True)
for j in list(w.jobs):
    j.wait()
w.close(); app.processEvents()
os._exit(0 if ok_all else 1)
