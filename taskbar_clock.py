# taskbar_clock.py
# タスクバーの時計が「いまどこにあるか」と「いま見えているか」を調べる。
# タスクバーウィジェット(taskbar_widget.py)が、時計に重ねる位置を決めるために使う。
#
# 位置は UI オートメーション(UIA)で読む。時計はタスクバーの中の
# クラス名 "SystemTray.OmniButton" のボタンで、BoundingRectangle がそのまま物理pxの
# 矩形になる(プライマリ・セカンダリのどちらでも同じ形。2026-12-18 実機で確認)。
# 画像から文字を探す方式にしなかったのは、壁紙が透ける・日付の行数が変わる・
# 隣のボタンと見分ける、のどれでも壊れやすいため。
#
# UIA は COM なので、専用のスレッドで回して結果だけを共有する(メインスレッドで
# 毎回呼ぶと、タスクバーの再描画中に数百ms 止まることがある)。COM のオブジェクトは
# そのスレッドの中で作って、そのスレッドの中で手放す(外へは (left, top, right, bottom)
# の数値だけを渡す)。
#
# 見えているかは Z 順で判定する(clock_is_covered)。時計の中心点を含む最前面の窓が
# タスクバー自身なら見えている。全画面のアプリ・時計のカレンダーのポップアップ・
# 最前面固定の窓が上に乗っているときは覆われている、として扱う。
import threading
import time

import window_tools

# 時計のボタンのクラス名。隣のボリュームは OmniButtonRight、ネットワークは AccentButton。
CLOCK_CLASS = "SystemTray.OmniButton"
# 名前は「時計 8:13 …」(日本語)。他言語でも拾えるよう、名前で決められないときは
# OmniButton が1つだけならそれを時計とみなす。
CLOCK_NAME_PREFIXES = ("時計", "clock")

TASKBAR_CLASSES = (window_tools.PRIMARY_TASKBAR_CLASS, window_tools.SECONDARY_TASKBAR_CLASS)

POLL_INTERVAL_SECONDS = 1.0
# 最初の結果が出るまで待つ上限(秒)。UIA の初回は型ライブラリの読み込みで1秒ほどかかる。
FIRST_RESULT_TIMEOUT = 3.0

# 時計の上に乗っていても「覆っている」とみなさない窓。クリックを通すだけの
# オーバーレイ(WS_EX_TRANSPARENT)は、見た目だけで時計の操作を邪魔しない。
WS_EX_TRANSPARENT = 0x00000020


def _pick_clock(elements: list):
    """OmniButton の候補から時計を1つ選ぶ。elements は (name, rect) の並び。"""
    for name, rect in elements:
        if name.strip().lower().startswith(CLOCK_NAME_PREFIXES):
            return rect
    if len(elements) == 1:
        return elements[0][1]
    return None


def _poll_once(automation, uia_module) -> list:
    """全タスクバーの時計の矩形 (left, top, right, bottom) を返す(物理px・right/bottom排他)。
    見つからなかったタスクバーは含めない。"""
    root = automation.GetRootElement()
    class_property = uia_module.UIA_ClassNamePropertyId
    scope_children = uia_module.TreeScope_Children
    scope_descendants = uia_module.TreeScope_Descendants

    bars_condition = automation.CreateOrCondition(
        automation.CreatePropertyCondition(class_property, TASKBAR_CLASSES[0]),
        automation.CreatePropertyCondition(class_property, TASKBAR_CLASSES[1]),
    )
    clock_condition = automation.CreatePropertyCondition(class_property, CLOCK_CLASS)

    clocks = []
    bars = root.FindAll(scope_children, bars_condition)
    for index in range(bars.Length):
        bar = bars.GetElement(index)
        found = bar.FindAll(scope_descendants, clock_condition)
        candidates = []
        for j in range(found.Length):
            element = found.GetElement(j)
            rect = element.CurrentBoundingRectangle
            if rect.right - rect.left <= 0 or rect.bottom - rect.top <= 0:
                continue  # 非表示(オフスクリーン)の要素
            candidates.append((element.CurrentName or "",
                               (int(rect.left), int(rect.top), int(rect.right), int(rect.bottom))))
        picked = _pick_clock(candidates)
        if picked is not None:
            clocks.append(picked)
    return clocks


class ClockLocator:
    """時計の位置を1秒ごとに読み直す専用スレッド。latest() で最新の結果を受け取る。

    読めない(UIA が使えない・タスクバーが無い)ときは空のリストになる。
    使う側は「空なら出さない」と決めてあるので、ここでは代わりの位置を作らない。"""

    def __init__(self, poll_poller=None):
        # poll_poller はテスト用の差し替え口。引数なしで clocks のリストを返す関数。
        self._poller = poll_poller
        self._lock = threading.Lock()
        self._clocks = []
        self._ready = threading.Event()
        self._stop = threading.Event()
        self._thread = None
        self.last_error = ""

    def start(self) -> None:
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return
            self._stop.clear()
            self._thread = threading.Thread(target=self._run, name="taskbar-clock", daemon=True)
            self._thread.start()

    def stop(self) -> None:
        self._stop.set()

    def latest(self, wait: bool = False) -> list:
        """最新の時計の矩形の並び。wait=True なら最初の結果が出るまで少し待つ。"""
        if wait:
            self._ready.wait(FIRST_RESULT_TIMEOUT)
        with self._lock:
            return list(self._clocks)

    def _publish(self, clocks: list) -> None:
        with self._lock:
            self._clocks = clocks
        self._ready.set()

    def _run(self) -> None:
        if self._poller is not None:
            self._loop(self._poller)
            return
        try:
            import comtypes
            import comtypes.client
            comtypes.CoInitialize()
        except Exception as error:  # noqa: BLE001
            self.last_error = f"comtypes を使えません: {error}"
            self._publish([])
            return
        try:
            comtypes.client.GetModule("UIAutomationCore.dll")
            import comtypes.gen.UIAutomationClient as uia_module
            automation = comtypes.client.CreateObject(
                uia_module.CUIAutomation, interface=uia_module.IUIAutomation)
            self._loop(lambda: _poll_once(automation, uia_module))
        except Exception as error:  # noqa: BLE001
            self.last_error = f"UI オートメーションを開始できません: {error}"
            self._publish([])
        finally:
            try:
                comtypes.CoUninitialize()
            except Exception:  # noqa: BLE001
                pass

    def _loop(self, poller) -> None:
        while not self._stop.is_set():
            try:
                clocks = poller()
                self.last_error = ""
            except Exception as error:  # noqa: BLE001  1回の失敗で止めない。空=出さない
                clocks = []
                self.last_error = f"{type(error).__name__}: {error}"
            self._publish(clocks)
            self._stop.wait(POLL_INTERVAL_SECONDS)


_locator = None
_locator_lock = threading.Lock()


def get_locator() -> ClockLocator:
    """プロセスで共有する ClockLocator(まだ動いていなければ起動する)。"""
    global _locator
    with _locator_lock:
        if _locator is None:
            _locator = ClockLocator()
        _locator.start()
        return _locator


def clock_is_covered(device_rect, windows=None) -> bool:
    """時計の矩形(物理px)の中心が、タスクバー以外の窓に覆われているか。

    window_tools.list_windows は Z 順(前面から)で、最小化・クローク・デスクトップを
    除いて返す。中心点を含む最初の窓が、その位置で一番上に見えているもの。
    自プロセスの窓(ウィジェット本体・ランチャのパネル・付箋)は飛ばす。ウィジェット自身が
    時計の上に乗っているのは前提で、それで「覆われた」と判断してはいけない。
    クリックを通すだけの窓(WS_EX_TRANSPARENT)も飛ばす。

    windows はテスト用の差し替え口: (hwnd, タイトル, 矩形, クラス名, 自プロセスか, 拡張スタイル)
    の並び。通常は None で、実際の窓を調べる。"""
    left, top, right, bottom = device_rect
    x = (left + right) // 2
    y = (top + bottom) // 2
    if windows is None:
        windows = []
        for hwnd, title, bounds in window_tools.list_windows():
            windows.append((hwnd, title, bounds, window_tools.get_window_class(hwnd),
                            window_tools.is_own_window(hwnd), window_tools.get_ex_style(hwnd)))
    for _hwnd, _title, bounds, class_name, own, ex_style in windows:
        wl, wt, wr, wb = bounds
        if not (wl <= x < wr and wt <= y < wb):
            continue
        if own:
            continue
        if ex_style & WS_EX_TRANSPARENT:
            continue
        return class_name not in TASKBAR_CLASSES
    # どの窓も含まない(デスクトップだけ)。タスクバーの上のはずなので、見えていない扱い。
    return True
