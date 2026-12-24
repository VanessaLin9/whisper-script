"""Windows WebView2 最小化／還原後的畫面恢復。

WebView2 是子視窗，主視窗最小化或還原時不會收到對應訊息。宿主必須在
最小化時把控制器設為不可見，還原後再設回可見並重設範圍，否則合成表面
可能無法重畫，內容區會整片空白。
"""
from __future__ import annotations

import logging
import threading
from typing import Any, Callable

from src.platform_support import is_windows

logger = logging.getLogger("meeting_desk.launch")

_RESTORE_REFRESH_DELAY_SEC = 0.1


def bind_windows_webview_lifecycle(window: Any) -> None:
    """在 Windows 獨立視窗上掛上最小化／還原處理；其他平台不做事。"""
    if not is_windows() or window is None:
        return
    events = getattr(window, "events", None)
    if events is None:
        return

    hidden_for_minimize = False

    def on_minimized(*_args: Any) -> None:
        nonlocal hidden_for_minimize
        hidden_for_minimize = True
        _invoke_on_ui(window, lambda: _set_webview_visible(window, False))

    def still_restored() -> bool:
        return not hidden_for_minimize

    def on_restored(*_args: Any) -> None:
        nonlocal hidden_for_minimize
        hidden_for_minimize = False
        _restore_webview(window, still_restored)

    def on_maximized(*_args: Any) -> None:
        nonlocal hidden_for_minimize
        # 最大化視窗最小化後還原時，WinForms 會回到 Maximized，不會發 restored。
        if hidden_for_minimize:
            hidden_for_minimize = False
            _restore_webview(window, still_restored)
        else:
            _invoke_on_ui(window, lambda: _refresh_webview_bounds(window))

    _subscribe(events, "minimized", on_minimized)
    _subscribe(events, "restored", on_restored)
    _subscribe(events, "maximized", on_maximized)


def _subscribe(events: Any, name: str, handler: Callable[..., None]) -> None:
    event = getattr(events, name, None)
    if event is None:
        return
    try:
        event += handler
    except Exception:
        logger.exception("無法訂閱視窗事件：%s", name)


def _restore_webview(window: Any, still_restored: Callable[[], bool] | None = None) -> None:
    def apply() -> None:
        _set_webview_visible(window, True, force_toggle=True)
        _refresh_webview_bounds(window)
        _notify_page_resize(window)

    def delayed() -> None:
        if still_restored is not None and not still_restored():
            return
        if _window_disposed(window):
            return
        _invoke_on_ui(window, apply)

    _invoke_on_ui(window, apply)
    timer = threading.Timer(_RESTORE_REFRESH_DELAY_SEC, delayed)
    timer.daemon = True
    timer.start()


def _window_disposed(window: Any) -> bool:
    form = getattr(window, "native", None)
    control = _webview_control(window)
    try:
        if form is not None and bool(getattr(form, "IsDisposed", False)):
            return True
    except Exception:
        return True
    try:
        if control is not None and bool(getattr(control, "IsDisposed", False)):
            return True
    except Exception:
        return True
    return False


def _invoke_on_ui(window: Any, action: Callable[[], None]) -> None:
    target = getattr(window, "native", None) or _webview_control(window)
    if target is None:
        try:
            action()
        except Exception:
            logger.exception("無法恢復 Windows WebView 畫面")
        return
    invoke_required = False
    try:
        invoke_required = bool(getattr(target, "InvokeRequired", False))
    except Exception:
        invoke_required = False
    if invoke_required:
        try:
            from System import Action  # type: ignore

            invoker = getattr(target, "BeginInvoke", None) or getattr(target, "Invoke", None)
            if callable(invoker):
                invoker(Action(action))
                return
        except Exception:
            logger.exception("無法切換到 Windows UI 執行緒")
    try:
        action()
    except Exception:
        logger.exception("無法恢復 Windows WebView 畫面")


def _webview_control(window: Any) -> Any:
    native = getattr(window, "native", None)
    if native is not None:
        control = getattr(native, "webview", None)
        if control is not None:
            return control
        browser = getattr(native, "browser", None)
        if browser is not None:
            control = getattr(browser, "webview", None)
            if control is not None:
                return control
    return getattr(window, "webview", None)


def _controller(control: Any) -> Any:
    if control is None:
        return None
    for name in ("CoreWebView2Controller", "_coreWebView2Controller"):
        controller = getattr(control, name, None)
        if controller is not None:
            return controller
    return None


def _set_webview_visible(window: Any, visible: bool, *, force_toggle: bool = False) -> None:
    control = _webview_control(window)
    if control is None:
        return
    try:
        if force_toggle and visible:
            # 即使 Visible 仍為 True，也強制觸發 OnVisibleChanged，讓控制器重新顯示。
            if bool(getattr(control, "Visible", True)):
                control.Visible = False
            control.Visible = True
        else:
            control.Visible = visible
    except Exception:
        logger.exception("無法設定 WebView 控制項可見性")
    controller = _controller(control)
    if controller is None:
        return
    try:
        controller.IsVisible = visible
    except Exception:
        logger.exception("無法設定 WebView2 控制器可見性")


def _client_size(form: Any) -> tuple[int, int]:
    size = getattr(form, "ClientSize", None)
    if size is None:
        return 0, 0
    try:
        return int(getattr(size, "Width", 0) or 0), int(getattr(size, "Height", 0) or 0)
    except (TypeError, ValueError):
        return 0, 0


def _refresh_webview_bounds(window: Any) -> None:
    form = getattr(window, "native", None)
    control = _webview_control(window)
    if control is None:
        return
    width, height = _client_size(form) if form is not None else (0, 0)
    if width <= 0 or height <= 0:
        try:
            width = int(getattr(control, "Width", 0) or 0)
            height = int(getattr(control, "Height", 0) or 0)
        except (TypeError, ValueError):
            width, height = 0, 0
    if width <= 1 or height <= 1:
        return
    dock = getattr(control, "Dock", None)
    dock_none = _dock_style_none()
    try:
        if form is not None and hasattr(form, "PerformLayout"):
            form.PerformLayout()
    except Exception:
        logger.exception("無法重排 Windows 視窗配置")
    undocked = False
    if dock is not None and dock_none is not None:
        try:
            # 輕微改尺寸前先解除 Dock。pythonnet 3.x 需要 DockStyle 列舉，不能指定整數 0。
            control.Dock = dock_none
            undocked = True
        except Exception:
            logger.exception("無法暫時解除 WebView Dock")
    try:
        # 輕微改尺寸可迫使 WebView2 重設 compositor bounds。
        control.Width = width - 1
        control.Width = width
        control.Height = height
    except Exception:
        logger.exception("無法重設 WebView 尺寸")
    try:
        if undocked:
            control.Dock = dock
        if form is not None and hasattr(form, "PerformLayout"):
            form.PerformLayout()
    except Exception:
        logger.exception("無法還原 WebView Dock")
    controller = _controller(control)
    if controller is not None:
        notify = getattr(controller, "NotifyParentWindowPositionChanged", None)
        if callable(notify):
            try:
                notify()
            except Exception:
                logger.exception("無法通知 WebView2 父視窗位置")
        try:
            controller.IsVisible = True
        except Exception:
            logger.exception("無法在重設尺寸後顯示 WebView2")
    for method_name in ("Invalidate", "Refresh", "Update"):
        method = getattr(control, method_name, None)
        if callable(method):
            try:
                method()
            except Exception:
                logger.exception("無法重畫 WebView：%s", method_name)


def _dock_style_none() -> Any:
    """取得 WinForms DockStyle.None；測試環境沒有 pythonnet 時回傳 None。"""
    try:
        from System.Windows.Forms import DockStyle  # type: ignore
    except Exception:
        return None
    try:
        return getattr(DockStyle, "None")
    except Exception:
        logger.exception("無法解析 DockStyle.None")
        return None


def _notify_page_resize(window: Any) -> None:
    run_js = getattr(window, "run_js", None)
    if not callable(run_js):
        return
    try:
        run_js("window.dispatchEvent(new Event('resize'));")
    except Exception:
        logger.exception("無法通知頁面重新計算版面")
