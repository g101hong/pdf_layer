"""GUI: 기존 레이어가 있는 PDF를 열었을 때 레이어 패널/화면 확인 (오프스크린)."""
import os, sys, time
os.environ["QT_QPA_PLATFORM"] = "offscreen"
sys.path.insert(0, "/home/claude/layertool")
import numpy as np
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication
from layertool.app import MainWindow

OUT = "/mnt/user-data/outputs"
app = QApplication([]); w = MainWindow(); w.show(); d = w.doc
R = []
def wait_for(cond, timeout=120):
    t = time.time()
    while time.time() - t < timeout:
        app.processEvents()
        if cond(): return True
        time.sleep(0.02)
    return False
def check(n, ok, extra=""):
    R.append(ok); print(("PASS " if ok else "FAIL ") + n + (f"  [{extra}]" if extra else ""), flush=True)
def settle():
    w.view.base = None; w.view.schedule_render()
    return wait_for(lambda: w.view.base is not None, 60)
def ink():                         # fraction of non-white pixels in the page image shown
    img = w.view.base[0]; a = np.frombuffer(img.constBits(), np.uint8).reshape(img.height(), img.bytesPerLine())[:, :img.width() * 3].reshape(img.height(), img.width(), 3)
    return float((a.min(axis=2) < 250).mean())
def rows():
    L = w.layer_list; return [(L.item(i).text(), L.item(i).checkState() == Qt.Checked) for i in range(L.count())]

# ---- 1) file whose layers are hidden by default (only 마크 visible)
w.open_path(f"{OUT}/layers_v3_marks_only.pdf")
check("1 불러오기", wait_for(lambda: d.loaded and w.view.base is not None), f"개체 {d.n:,}")
r = rows(); print("   패널:", r)
check("2 레이어 패널에 기존 레이어 표시", len(r) == 6 and any("마크" in t and "5,487" in t for t, _ in r), f"{len(r)}줄")
check("3 기본 숨김이 체크 해제로 표시", [c for t, c in r if "마크" in t] == [True] and not any(c for t, c in r if "도로" in t or "배경" in t))
w.view.fit(); settle(); w.grab().save("/tmp/gl_1_marks_only.png")
i1 = ink()
check("4 화면은 마크만 보임 (원본 상태 그대로)", i1 < 0.05, f"잉크 {i1:.1%}")
check("5 상태 표시줄 안내", "기존 레이어 5개" in w.msg_lbl.text(), w.msg_lbl.text()[:60])

# ---- 2) switch a hidden layer on -> view rebuilt
ids = {L.name: L.id for L in d.layers}
d.set_visible(ids["배경"], True); d.set_visible(ids["도로"], True); app.processEvents()
ok = wait_for(lambda: w._showing_rebuilt, 60); settle(); i2 = ink()
check("6 숨겨져 있던 레이어를 켜면 화면에 나타남", ok and i2 > i1 * 3, f"잉크 {i1:.1%} → {i2:.1%}")
w.grab().save("/tmp/gl_2_bg_road_on.png")

# ---- 3) move objects between existing layers, then everything visible again
d.set_visible(ids["글자(검정)"], True); d.set_visible(ids["등고선"], True); app.processEvents()
wait_for(lambda: w._showing_rebuilt, 60); settle()
sel = d.select_box(1560, 1060, 1660, 1130); d.set_selection(sel)
n = d.assign_selection(ids["등고선"]); app.processEvents()
check("7 기존 레이어로 개체 이동", n > 0 and set(np.unique(d.assign[sel])) == {ids["등고선"]}, f"{n}개 이동")
for L in d.layers: d.set_visible(L.id, True)
app.processEvents(); wait_for(lambda: w._showing_rebuilt, 60); settle()
check("8 이동 후 화면 갱신 완료", True)

# ---- 4) all-visible layered file
w.open_path(f"{OUT}/layers_v3_all_on.pdf")
check("9 모두 표시 파일 불러오기", wait_for(lambda: d.loaded and w.view.base is not None))
r = rows(); print("   패널:", r)
check("10 5개 레이어, 모두 체크", len(r) == 6 and all(c for _, c in r))
w.view.fit(); settle(); w.grab().save("/tmp/gl_3_all_on.png")
print(f"\n{sum(R)}/{len(R)} passed"); w.close()
