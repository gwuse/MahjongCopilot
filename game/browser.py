""" Game Broswer class for controlling maj-soul web client operations"""
import base64
from collections import deque
import json
import logging
import math
import random
import time
import threading
import queue
import os

from io import BytesIO
from playwright._impl._errors import TargetClosedError
from playwright.sync_api import sync_playwright, BrowserContext, Page
from common import utils
from common.utils import Folder, FPSCounter, list_children
from common.log_helper import LOGGER
from .cursor import (
    CanvasBounds,
    CursorProfile,
    MAX_CLICK_JIGGLE_PX,
    Pt,
    estimate_approach_ms,
    generate_approach,
    generate_drag,
    play_trajectory,
)

def _build_launch_env(base_env: dict | None = None) -> dict[str, str]:
    """Return process env with Chromium Google API key placeholders set to suppress missing-key infobar."""
    env = dict(os.environ if base_env is None else base_env)
    for key in ("GOOGLE_API_KEY", "GOOGLE_DEFAULT_CLIENT_ID", "GOOGLE_DEFAULT_CLIENT_SECRET"):
        if not env.get(key):
            env[key] = "no"
    return env


class GameBrowser:
    """ Wrapper for Playwright browser controlling maj-soul operations
    Browser runs in a thread, and actions are queued to be processed by the thread"""

    SUPPORTS_HUMAN_CURSOR = True

    def __init__(self, width:int, height:int):
        """ Set browser with viewport size (width, height)"""
        self.width = width
        self.height = height
        self._target_width = width
        self._target_height = height
        self._action_queue = queue.Queue()       # thread safe queue for actions
        self._stop_event = threading.Event()    # set this event to stop processing actions
        self._browser_thread = None
        self._mouse_pos_lock = threading.Lock()
        self._cursor_gen_lock = threading.Lock()
        self._cursor_gen: int = 0

        self.init_vars()

    def init_vars(self):
        """ initialize internal variables"""
        self.context:BrowserContext = None
        self.page:Page = None        # playwright page, only used by thread
        self.fps_counter = FPSCounter()

        # for tracking page info
        self._page_title:str = None
        self._last_update_time:float = 0
        self.zoomlevel_check:float = None
        self._base_dpr:float | None = None
        self._last_seen_inner: tuple[int, int] | None = None
        self._stable_inner_ticks: int = 0
        self._last_snap_attempt: tuple[int, int] | None = None

        # overlay info
        self._canvas_id = None              # for HUD overlay
        self._cursor_canvas_id = None       # for virtual mouse cursor & trail overlay
        self._last_botleft_text = None
        self._last_guide = None
        self._last_indicators = None
        # physical mouse yield/avoidance state
        self._input_mon_key: str | None = None
        self._last_phys_poll_time: float = 0.0
        self._physical_yield_seconds: float = 3.5
        self._physical_yield_leave_cap: float = 1.2
        with self._mouse_pos_lock:
            self._mouse_pos: tuple[float, float] | None = None
            self._physical_yield_until: float = 0.0
            self._recent_synthetic: deque[tuple[float, float, float]] = deque(maxlen=200)
            self._last_synthetic_btn_ts: float = 0.0
            self._last_synthetic_wheel_ts: float = 0.0
        self.bump_cursor_gen()
        self._cdp_session = None

    def __del__(self):
        self.stop()

    def start(self, url:str, proxy:str=None, width:int=None, height:int=None, enable_chrome_ext:bool=False):
        """ Launch the browser in a thread, and start processing action queue
        params:
            url(str): url of the page to open upon browser launch
            proxy(str): proxy server to use. e.g. http://1.2.3.4:555"
            width, height: viewport width and height
            enable_ext: True to enable chrome extensions
        """
        # using thread here to avoid playwright sync api not usable in async context (textual) issue
        if self.is_running():
            logging.info('Browser already running.')
            return
        if width is not None:
            self.width = width
            self._target_width = width
        if height is not None:
            self.height = height
            self._target_height = height
        self._clear_action_queue()
        self._stop_event.clear()
        self._browser_thread = threading.Thread(
            target=self._run_browser_and_action_queue,
            args=(url, proxy, enable_chrome_ext),
            name="BrowserThread",
            daemon=True)
        self._browser_thread.start()


    def _run_browser_and_action_queue(self, url:str, proxy:str, enable_chrome_ext:bool=False):
        """ run browser and keep processing action queue (blocking)"""
        
        if proxy:
            proxy_object = {"server": proxy}
        else:
            proxy_object = None

        # read all subfolder names from Folder.CRX and form extension list
        if enable_chrome_ext:
            extensions_list = list_children(Folder.CHROME_EXT, True, False, True)
            # extensions_list = []
            # for root, dirs, files in os.walk(utils.sub_folder(Folder.CHROME_EXT)):
            #     for extension_dir in dirs:
            #         extensions_list.append(os.path.join(root, extension_dir))
            LOGGER.info('Extensions loaded: %s', extensions_list)
            disable_extensions_except_args = "--disable-extensions-except=" + ",".join(extensions_list)
            load_extension_args = "--load-extension=" + ",".join(extensions_list)

        LOGGER.info('Starting Chromium, viewport=%dx%d, proxy=%s', self.width, self.height, proxy)
        # Ensure Playwright finds bundled .local-browsers if PLAYWRIGHT_BROWSERS_PATH is not set
        if not os.environ.get("PLAYWRIGHT_BROWSERS_PATH"):
            try:
                import playwright as _pw_pkg
                local_browsers = os.path.join(
                    os.path.dirname(_pw_pkg.__file__), "driver", "package", ".local-browsers"
                )
                if os.path.isdir(local_browsers):
                    os.environ["PLAYWRIGHT_BROWSERS_PATH"] = "0"
            except Exception:  # pylint: disable=broad-exception-caught
                pass
        is_linux_root = hasattr(os, "geteuid") and os.geteuid() == 0
        # Initial outer window estimate (refined via CDP Browser.setWindowBounds right after launch)
        init_win_w = max(640, int(self._target_width) + 16)
        init_win_h = max(420, int(self._target_height) + 92)
        launch_args = [
            "--noerrdialogs",
            f"--window-size={init_win_w},{init_win_h}",
        ]
        ignore_args = ["--enable-automation"]
        if is_linux_root:
            launch_args.append("--no-sandbox")
        else:
            # Playwright defaults chromium_sandbox=False (injecting --no-sandbox);
            # explicitly enable sandbox & strip default --no-sandbox to eliminate the warning bar
            ignore_args.append("--no-sandbox")
        if enable_chrome_ext:
            launch_args.extend([disable_extensions_except_args, load_extension_args])
        launch_env = _build_launch_env()

        with sync_playwright() as playwright:
            try:
                chromium = playwright.chromium
                # Use no_viewport=True so page content always fills the real Chrome window
                # (eliminates Playwright's fixed-viewport black bar when infobars vanish or window resizes)
                self.context = chromium.launch_persistent_context(
                    user_data_dir=utils.sub_folder(Folder.BROWSER_DATA),
                    headless=False,
                    chromium_sandbox=not is_linux_root,
                    no_viewport=True,
                    proxy=proxy_object,
                    ignore_default_args=ignore_args,
                    args=launch_args,
                    env=launch_env,
                )
            except Exception as e:
                LOGGER.error('Error launching the browser: %s', e, exc_info=True)
                return

            try:
                # Reuse persistent context's initial page to avoid leaving a stray blank tab
                self.page = self.context.pages[0] if self.context.pages else self.context.new_page()
                self._fit_window_to_inner_size(self._target_width, self._target_height)
                for attempt in range(2):
                    try:
                        self.page.goto(url, wait_until="domcontentloaded", timeout=30000)
                        break
                    except Exception as nav_err:
                        if attempt == 0:
                            LOGGER.warning("Initial page.goto failed (%s), retrying...", nav_err)
                            time.sleep(0.8)
                        else:
                            raise
                self._fit_window_to_inner_size(self._target_width, self._target_height)
            except Exception as e:
                LOGGER.error('Error opening page. Check if certificate is installed. \n%s', e)

            self._clear_action_queue()
            # keep running actions until stop event is set
            while self._stop_event.is_set() is False:
                self.fps_counter.frame()
                try:        # test if page is still alive
                    if self.page is None or self.page.is_closed():
                        open_pages = [p for p in self.context.pages if not p.is_closed()] if self.context else []
                        if open_pages:
                            LOGGER.info("Active page closed; adopting remaining open browser tab.")
                            self.page = open_pages[-1]
                            self._canvas_id = None
                            self._cursor_canvas_id = None
                            self._input_mon_key = None
                            self._cdp_session = None
                            self._base_dpr = None
                            self._last_seen_inner = None
                            self._stable_inner_ticks = 0
                            self._last_snap_attempt = None
                            self._last_update_time = 0
                        else:
                            LOGGER.info("All browser pages closed. exiting browser thread.")
                            break

                    if time.time() - self._last_update_time > 0.6:
                        try:
                            title = self.page.title()
                            self._page_title = title if title else (self._page_title or "Majsoul")
                            self._sync_viewport_and_window()
                            self._last_update_time = time.time()
                        except TargetClosedError:
                            if self.page.is_closed():
                                continue
                            raise
                        except Exception as nav_e:
                            # Transient error during page navigation/redirect; do NOT kill browser thread
                            LOGGER.debug("Transient page check error (ignoring): %s", nav_e)
                            self._last_update_time = time.time()

                    now_mono = time.perf_counter()
                    if self.is_page_normal() and now_mono - self._last_phys_poll_time >= 0.10:
                        self._last_phys_poll_time = now_mono
                        self._poll_physical_mouse()
                except TargetClosedError:
                    LOGGER.info("Browser target closed. exiting.")
                    break
                except Exception as e:
                    LOGGER.warning("Page error %s. exiting.", e)
                    break

                try:
                    action = self._action_queue.get(timeout=0.05)
                    action()
                    # LOGGER.debug("Browser action %s",str(action))
                except queue.Empty:
                    pass
                except Exception as e:
                    LOGGER.error('Error processing action: %s', e, exc_info=True)

            # stop event is set: close browser
            LOGGER.debug("Closing browser")
            try:
                if self.page and self.page.is_closed() is False:
                    self.page.close()
                if self.context:
                    self.context.close()
            except TargetClosedError as e:
                # ok if closed already
                pass
            except Exception as e:
                LOGGER.error('Error closing browser: %s', e ,exc_info=True)
            self.init_vars()
        return

    def _clear_action_queue(self):
        """ Clear the action queue"""
        while True:
            try:
                self._action_queue.get_nowait()
            except queue.Empty:
                break

    def _get_cdp_session(self):
        """Return cached CDP session for active page, creating one if needed."""
        if self._cdp_session is None and self.context is not None and self.page is not None:
            self._cdp_session = self.context.new_cdp_session(self.page)
        return self._cdp_session

    def _resize_overlay_canvases(self, width: int, height: int) -> None:
        """Keep HUD and virtual-cursor overlay canvases matched to live viewport dimensions."""
        ids = [cid for cid in (self._canvas_id, self._cursor_canvas_id) if cid]
        if not ids or self.page is None or self.page.is_closed():
            return
        js_ids = json.dumps(ids)
        try:
            self.page.evaluate(
                f"(() => {{ for (const id of {js_ids}) {{ "
                f"const c = document.getElementById(id); "
                f"if (c) {{ c.width = {int(width)}; c.height = {int(height)}; }} "
                f"}} }})()"
            )
            self._last_botleft_text = None
            self._last_guide = None
            self._last_indicators = None
        except Exception:  # pylint: disable=broad-exception-caught
            pass

    def _apply_live_viewport(self, inner_w: int, inner_h: int) -> None:
        """Update tracked viewport size and resize overlays when window inner size changes."""
        if inner_w < 100 or inner_h < 100:
            return
        if inner_w != self.width or inner_h != self.height:
            LOGGER.debug("Viewport synced: %dx%d -> %dx%d", self.width, self.height, inner_w, inner_h)
            self.width = inner_w
            self.height = inner_h
            self._resize_overlay_canvases(inner_w, inner_h)

    def _fit_window_to_inner_size(self, target_w: int, target_h: int) -> tuple[int, int] | None:
        """Resize outer Chrome window via CDP so inner content area matches (target_w, target_h) with zero black bars.

        Returns the resulting (inner_w, inner_h), or None if window is maximized/fullscreen/unavailable.
        """
        if self.page is None or self.page.is_closed():
            return None
        try:
            cdp = self._get_cdp_session()
            if cdp is None:
                return None
            win_info = cdp.send("Browser.getWindowForTarget")
            win_id = win_info.get("windowId")
            bounds = win_info.get("bounds") or {}
            if win_id is None or bounds.get("windowState", "normal") != "normal":
                return None

            dims = self.page.evaluate("() => [window.innerWidth, window.innerHeight]")
            if not dims or len(dims) < 2:
                return None
            cur_w, cur_h = int(round(dims[0])), int(round(dims[1]))
            if cur_w < 100 or cur_h < 100:
                return None

            outer_w = int(round(bounds.get("width", cur_w)))
            outer_h = int(round(bounds.get("height", cur_h)))
            chrome_w = max(0, min(120, outer_w - cur_w))
            chrome_h = max(0, min(260, outer_h - cur_h))

            want_w = max(480, int(round(target_w)))
            want_h = max(270, int(round(target_h)))
            if abs(cur_w - want_w) > 1 or abs(cur_h - want_h) > 1:
                cdp.send(
                    "Browser.setWindowBounds",
                    {
                        "windowId": win_id,
                        "bounds": {
                            "width": want_w + chrome_w,
                            "height": want_h + chrome_h,
                        },
                    },
                )
                dims = self.page.evaluate("() => [window.innerWidth, window.innerHeight]")
                if dims and len(dims) >= 2:
                    cur_w, cur_h = int(round(dims[0])), int(round(dims[1]))

            self._apply_live_viewport(cur_w, cur_h)
            return (cur_w, cur_h)
        except Exception as e:  # pylint: disable=broad-exception-caught
            LOGGER.debug("Window bounds fit skipped: %s", e)
            self._cdp_session = None
            return None

    def _sync_viewport_and_window(self) -> None:
        """Sync live viewport dimensions, relative browser zoom, and snap normal windows to exact 16:9."""
        if self.page is None or self.page.is_closed():
            return
        metrics = self.page.evaluate(
            "() => [window.innerWidth, window.innerHeight, "
            "window.devicePixelRatio || 1, (window.visualViewport && window.visualViewport.scale) || 1]"
        )
        if not metrics or len(metrics) < 4:
            return

        inner_w = int(round(metrics[0]))
        inner_h = int(round(metrics[1]))
        dpr = float(metrics[2]) or 1.0
        vv_scale = float(metrics[3]) or 1.0

        # Track zoom relative to initial OS DPI so 125%/150% HiDPI screens do not false-alarm CHECK_ZOOM
        if self._base_dpr is None and dpr > 0:
            self._base_dpr = dpr
        base_dpr = self._base_dpr or 1.0
        self.zoomlevel_check = (dpr / base_dpr) * vv_scale

        if inner_w < 100 or inner_h < 100:
            return
        self._apply_live_viewport(inner_w, inner_h)

        # Wait until window size has been stable (not actively being dragged) before snapping 16:9
        cur_pair = (inner_w, inner_h)
        if cur_pair == self._last_seen_inner:
            self._stable_inner_ticks += 1
        else:
            self._last_seen_inner = cur_pair
            self._stable_inner_ticks = 1

        ideal_h = max(270, int(round(inner_w * 9.0 / 16.0)))
        if abs(inner_h - ideal_h) <= 2:
            self._last_snap_attempt = None
            return

        if self._stable_inner_ticks < 2 or cur_pair == self._last_snap_attempt:
            return

        self._last_snap_attempt = cur_pair
        fitted = self._fit_window_to_inner_size(inner_w, ideal_h)
        if fitted is None:
            return
        new_w, new_h = fitted
        # If OS screen height clamped the window below ideal_h, fit width to actual_h instead
        if abs(new_h - ideal_h) > 4:
            fit_w = max(480, int(round(new_h * 16.0 / 9.0)))
            fitted2 = self._fit_window_to_inner_size(fit_w, new_h)
            if fitted2 is not None:
                new_w, new_h = fitted2
        self._last_seen_inner = (new_w, new_h)
        self._last_snap_attempt = (new_w, new_h)

    def stop(self, join_thread:bool=False):
        """ Shutdown browser thread"""
        if self.is_running():
            self._stop_event.set()
            if join_thread:
                self._browser_thread.join()
            self._browser_thread = None

    def is_running(self):
        """ return True if browser thread is still running"""
        if self._browser_thread and self._browser_thread.is_alive():
            return True
        else:
            return False

    def is_page_normal(self):
        """ return True if page is loaded """
        if self.page:
            if self._page_title:
                return True
        else:
            return False

    def is_overlay_working(self):
        """ return True if overlay is on and working"""
        if self.page is None:
            return False
        if self._canvas_id is None:
            return False
        return True

    def is_cursor_overlay_working(self):
        """Return True if virtual mouse cursor overlay canvas is active."""
        return self.page is not None and self._cursor_canvas_id is not None

    def start_cursor_overlay(self):
        """Queue action: enable virtual mouse cursor & trajectory visualization overlay."""
        self._action_queue.put(self._action_start_cursor_overlay)

    def stop_cursor_overlay(self):
        """Queue action: disable virtual mouse cursor overlay."""
        self._action_queue.put(self._action_stop_cursor_overlay)

    def get_mouse_pos(self) -> tuple[float, float] | None:
        """Return last known virtual cursor position (x, y) in viewport pixels."""
        with self._mouse_pos_lock:
            return self._mouse_pos

    def _set_mouse_pos(self, x: float, y: float) -> None:
        with self._mouse_pos_lock:
            self._mouse_pos = (float(x), float(y))

    def _record_synthetic_move(self, x: float, y: float) -> None:
        now = time.perf_counter()
        with self._mouse_pos_lock:
            self._recent_synthetic.append((float(x), float(y), now))

    def _record_synthetic_button(self) -> None:
        now = time.perf_counter()
        with self._mouse_pos_lock:
            self._last_synthetic_btn_ts = now

    def _record_synthetic_wheel(self) -> None:
        now = time.perf_counter()
        with self._mouse_pos_lock:
            self._last_synthetic_wheel_ts = now

    def is_physical_mouse_yielding(self) -> bool:
        """Return True while idle automation should yield because user moved/clicked physical mouse."""
        now = time.perf_counter()
        with self._mouse_pos_lock:
            return now < self._physical_yield_until

    def _is_synthetic_match(
        self,
        x: float,
        y: float,
        now: float,
        tol_px: float = 3.0,
        window_s: float = 2.0,
    ) -> bool:
        """Return True if (x, y) matches a synthetic move emitted within `window_s`."""
        with self._mouse_pos_lock:
            for sx, sy, ts in reversed(self._recent_synthetic):
                if now - ts > window_s:
                    break
                if math.hypot(x - sx, y - sy) <= tol_px:
                    return True
        return False

    def _ensure_physical_mouse_monitor(self) -> bool:
        """Install lightweight passive DOM listener to detect real physical mouse input inside viewport."""
        if self.page is None or self.page.is_closed() or not hasattr(self.page, "evaluate"):
            return False
        if self._input_mon_key:
            return True
        key = "__mc_im_" + utils.random_str(8)
        js_code = f"""(() => {{
            if (document['{key}']) return true;
            const buf = [];
            let lastT = 0;
            let lastX = -9999;
            let lastY = -9999;
            const push = (ev) => {{
                buf.push(ev);
                if (buf.length > 64) buf.shift();
            }};
            window.addEventListener('mousemove', (e) => {{
                const now = performance.now();
                const dx = e.clientX - lastX;
                const dy = e.clientY - lastY;
                if (now - lastT < 25 && (dx * dx + dy * dy) < 9) return;
                lastT = now;
                lastX = e.clientX;
                lastY = e.clientY;
                push({{ t: 'move', x: e.clientX, y: e.clientY }});
            }}, {{ capture: true, passive: true }});
            window.addEventListener('mousedown', (e) => {{
                push({{ t: 'down', x: e.clientX, y: e.clientY }});
            }}, {{ capture: true, passive: true }});
            window.addEventListener('wheel', (e) => {{
                push({{ t: 'wheel', x: e.clientX, y: e.clientY }});
            }}, {{ capture: true, passive: true }});
            document.documentElement.addEventListener('mouseleave', () => {{
                push({{ t: 'leave' }});
            }}, {{ passive: true }});
            Object.defineProperty(document, '{key}', {{
                value: () => buf.splice(0, buf.length),
                configurable: true,
                enumerable: false,
            }});
            return true;
        }})()"""
        try:
            self.page.evaluate(js_code)
            self._input_mon_key = key
            return True
        except Exception:  # pylint: disable=broad-exception-caught
            return False

    def _process_page_mouse_events(self, events: list[dict], now: float | None = None) -> bool:
        """Inspect drained page mouse events; yield idle cursor and sync position on physical input."""
        if not events:
            return False
        ts = time.perf_counter() if now is None else float(now)
        physical_detected = False
        last_phys_pos: tuple[float, float] | None = None
        saw_leave_after_phys = False

        with self._mouse_pos_lock:
            btn_recent = (ts - self._last_synthetic_btn_ts) <= 0.6
            wheel_recent = (ts - self._last_synthetic_wheel_ts) <= 0.6

        for ev in events:
            if not isinstance(ev, dict):
                continue
            etype = ev.get("t")
            if etype == "move":
                ex, ey = ev.get("x"), ev.get("y")
                if ex is None or ey is None:
                    continue
                fx, fy = float(ex), float(ey)
                if not self._is_synthetic_match(fx, fy, ts):
                    physical_detected = True
                    last_phys_pos = (fx, fy)
                    saw_leave_after_phys = False
            elif etype == "down":
                if not btn_recent:
                    physical_detected = True
                    ex, ey = ev.get("x"), ev.get("y")
                    if ex is not None and ey is not None:
                        last_phys_pos = (float(ex), float(ey))
                    saw_leave_after_phys = False
            elif etype == "wheel":
                if not wheel_recent:
                    physical_detected = True
                    ex, ey = ev.get("x"), ev.get("y")
                    if ex is not None and ey is not None:
                        last_phys_pos = (float(ex), float(ey))
                    saw_leave_after_phys = False
            elif etype == "leave":
                saw_leave_after_phys = True

        if physical_detected:
            bounds = CanvasBounds.from_viewport(self.width, self.height)
            clamped_pt: Pt | None = None
            if last_phys_pos is not None:
                clamped_pt = bounds.clamp(Pt(last_phys_pos[0], last_phys_pos[1]))
            yield_sec = self._physical_yield_leave_cap if saw_leave_after_phys else self._physical_yield_seconds
            with self._mouse_pos_lock:
                if clamped_pt is not None:
                    self._mouse_pos = (clamped_pt.x, clamped_pt.y)
                self._physical_yield_until = max(self._physical_yield_until, ts + yield_sec)
            self.bump_cursor_gen()
            if clamped_pt is not None:
                self._render_cursor_marker(clamped_pt.x, clamped_pt.y, "physical")
            return True

        if saw_leave_after_phys:
            with self._mouse_pos_lock:
                if self._physical_yield_until > ts + self._physical_yield_leave_cap:
                    self._physical_yield_until = ts + self._physical_yield_leave_cap
        return False

    def _poll_physical_mouse(self) -> bool:
        """Drain physical mouse events from the page and yield idle cursor if user touched the window."""
        if self.page is None or self.page.is_closed() or not hasattr(self.page, "evaluate"):
            return False
        if not self._input_mon_key:
            self._ensure_physical_mouse_monitor()
            return False
        try:
            events = self.page.evaluate(
                f"(() => {{ const fn = document['{self._input_mon_key}']; return fn ? fn() : null; }})()"
            )
            if events is None:
                # Page reloaded/navigated; re-install monitor cleanly
                self._input_mon_key = None
                self._ensure_physical_mouse_monitor()
                return False
            if isinstance(events, list) and events:
                return self._process_page_mouse_events(events)
        except Exception:  # pylint: disable=broad-exception-caught
            pass
        return False

    def get_cursor_gen(self) -> int:
        """Return current cursor generation token (incremented when active gestures preempt idle)."""
        with self._cursor_gen_lock:
            return self._cursor_gen

    def bump_cursor_gen(self) -> int:
        """Increment cursor generation so any already-queued stale idle move points become no-ops."""
        with self._cursor_gen_lock:
            self._cursor_gen += 1
            return self._cursor_gen

    def _wait_for_finish(
        self,
        finish_event: threading.Event,
        cancel_event: threading.Event | None = None,
    ) -> None:
        while not finish_event.wait(timeout=0.05):
            if cancel_event is not None and cancel_event.is_set():
                return
            if self._stop_event.is_set():
                return
            if self._browser_thread is not None and not self._browser_thread.is_alive():
                return

    def mouse_move_point_if_gen(self, x: float, y: float, gen: int) -> bool:
        """Queue a single non-blocking idle move point guarded by cursor generation.

        Drops the point if generation changed or queue is already backlogged.
        """
        if self.get_cursor_gen() != gen:
            return False
        if self._action_queue.qsize() > 6:
            return False
        self._action_queue.put(lambda: self._action_mouse_move_point_if_gen(x, y, gen))
        return True

    def mouse_move(
        self,
        x: float,
        y: float,
        steps: int = 5,
        blocking: bool = False,
        *,
        duration_ms: int | None = None,
        humanize: bool = True,
        expressive: bool = True,
        is_drag: bool = False,
        cancel_event: threading.Event | None = None,
        profile: CursorProfile | None = None,
    ):
        """Queue action: mouse move to (x, y) on viewport.

        When `humanize=True` (default), generates a smooth curved minimum-jerk trajectory
        from the last tracked cursor position with 8ms cadence and optional overshoot.
        """
        finish_event = threading.Event()
        self._action_queue.put(
            lambda: self._action_mouse_move(
                x, y, steps, finish_event,
                duration_ms=duration_ms,
                humanize=humanize,
                expressive=expressive,
                is_drag=is_drag,
                cancel_event=cancel_event,
                profile=profile,
            )
        )
        if blocking:
            self._wait_for_finish(finish_event, cancel_event)

    def mouse_click(
        self,
        delay: float = 80,
        blocking: bool = False,
        x: float | None = None,
        y: float | None = None,
        *,
        jiggle: bool = True,
    ):
        """Queue action: mouse click at (x, y) on viewport (or current pos if x/y None)."""
        finish_event = threading.Event()
        self._action_queue.put(
            lambda: self._action_mouse_click(delay, finish_event, x, y, jiggle=jiggle)
        )
        if blocking:
            self._wait_for_finish(finish_event)

    def mouse_down(self, blocking: bool = False, x: float | None = None, y: float | None = None):
        """Queue action: mouse down on page (moves to x, y first if specified)."""
        finish_event = threading.Event()
        self._action_queue.put(lambda: self._action_mouse_down(finish_event, x, y))
        if blocking:
            self._wait_for_finish(finish_event)

    def mouse_up(self, blocking: bool = False):
        """Queue action: mouse up on page."""
        finish_event = threading.Event()
        self._action_queue.put(lambda: self._action_mouse_up(finish_event))
        if blocking:
            self._wait_for_finish(finish_event)

    def mouse_wheel(self, dx: float, dy: float, blocking: bool = False):
        """Queue action for mouse wheel."""
        finish_event = threading.Event()
        self._action_queue.put(lambda: self._action_mouse_wheel(dx, dy, finish_event))
        if blocking:
            self._wait_for_finish(finish_event)

    def auto_hu(self):
        """ Queue action: Autohu action"""
        self._action_queue.put(self._action_autohu)

    def start_overlay(self):
        """ Queue action: Start showing the overlay"""
        self._last_botleft_text = None
        self._last_guide = None
        self._last_indicators = None
        self._action_queue.put(self._action_start_overlay)

    def stop_overlay(self):
        """ Queue action: Stop showing the overlay"""
        self._action_queue.put(self._action_stop_overlay)

    def overlay_update_guidance(self, guide_str:str, option_subtitle:str, options:list):
        """ Queue action: update text area
        params:
            guide_str(str): AI guide str (recommendation action)
            option_subtitle(str): subtitle for options (display before option list)
            options(list): list of (str, float), indicating action/tile with its probability """
        if self._last_guide == (guide_str, option_subtitle, options):  # skip if same guide
            return
        self._action_queue.put(lambda: self._action_overlay_update_guide(guide_str, option_subtitle, options))

    def overlay_clear_guidance(self):
        """ Queue action: clear overlay text area"""
        if self._last_guide is None:  # skip if already cleared
            return
        self._action_queue.put(self._action_overlay_clear_guide)

    def overlay_update_botleft(self, text:str):
        """ update bot-left corner text area
        params:
            text(str): Text, can have linebreak '\n'. None to clear text
        """
        if text == self._last_botleft_text:     # skip if same text
            return
        self._action_queue.put(lambda: self._action_overlay_update_botleft(text))

    def overlay_update_indicators(self, indicators:list[dict]):
        """ Queue action: draw probability bars, best-tile highlight, and defense badges over hand tiles."""
        if indicators == self._last_indicators:
            return
        self._action_queue.put(lambda: self._action_overlay_update_indicators(indicators))

    def overlay_clear_indicators(self):
        """ Queue action: clear hand tile indicators."""
        if not self._last_indicators:
            return
        self._action_queue.put(self._action_overlay_clear_indicators)


    def screen_shot(self) -> bytes | None:
        """ Take broswer page screenshot and return buff if success, or None if not"""
        if not self.is_page_normal():
            return None
        res_queue = queue.Queue()
        try:
            self._action_queue.put(lambda: self._action_screen_shot(res_queue))
            res:BytesIO = res_queue.get(True,5)
        except queue.Empty:
            return None
        except Exception as e:
            LOGGER.error("Error taking screenshot: %s", e, exc_info=True)
            return None

        if res is None:
            return None
        else:
            return res

    def _render_cursor_marker(self, x: float, y: float, kind: str = "move") -> None:
        """Update the click-through virtual cursor overlay canvas if enabled (never raises)."""
        if not self._cursor_canvas_id or self.page is None or self.page.is_closed():
            return
        if not hasattr(self.page, "evaluate"):
            return
        try:
            ok = self.page.evaluate(
                f"(() => {{ const c = document.getElementById('{self._cursor_canvas_id}'); "
                f"if (!c || !c.__mcCursorUpdate) return false; "
                f"c.__mcCursorUpdate({x:.2f}, {y:.2f}, {json.dumps(kind)}); return true; }})()"
            )
            if ok is False:
                # Page reloaded/replaced DOM -> allow BotManager loop to recreate cursor canvas
                self._cursor_canvas_id = None
        except Exception:  # pylint: disable=broad-exception-caught
            pass

    def _action_start_cursor_overlay(self):
        """Create dedicated click-through canvas for visualizing virtual mouse position & trail."""
        if self.is_cursor_overlay_working() or self.page is None or self.page.is_closed():
            return
        cid = "mc_cur_" + utils.random_str(8)
        js_code = f"""(() => {{
            const canvas = document.createElement('canvas');
            canvas.id = '{cid}';
            canvas.width = {self.width};
            canvas.height = {self.height};
            canvas.style.position = 'fixed';
            canvas.style.left = '0';
            canvas.style.top = '0';
            canvas.style.zIndex = '9999999';
            canvas.style.pointerEvents = 'none';
            document.body.appendChild(canvas);

            const ctx = canvas.getContext('2d');
            const trail = [];
            const ripples = [];
            let cur = null;
            let pressed = false;
            let rafId = null;

            const colors = {{
                idle: '#40C4FF',
                move: '#00E676',
                drag: '#00E676',
                down: '#FFAB40',
                up: '#00E676',
                physical: '#B388FF',
            }};

            function drawFrame(now) {{
                rafId = null;
                ctx.clearRect(0, 0, canvas.width, canvas.height);

                // Drop expired trail points (650ms lifetime) & ripples (380ms lifetime)
                const trailTtl = 650;
                while (trail.length > 0 && now - trail[0].t > trailTtl) trail.shift();
                while (ripples.length > 0 && now - ripples[0].t > 380) ripples.shift();

                // 1. Fading tapered trajectory trail
                if (trail.length >= 2) {{
                    ctx.lineCap = 'round';
                    ctx.lineJoin = 'round';
                    for (let i = 1; i < trail.length; i++) {{
                        const p0 = trail[i - 1];
                        const p1 = trail[i];
                        const age = (now - p1.t) / trailTtl;
                        const alpha = Math.max(0, (1 - age) * 0.72);
                        if (alpha <= 0.01) continue;
                        ctx.beginPath();
                        ctx.moveTo(p0.x, p0.y);
                        ctx.lineTo(p1.x, p1.y);
                        ctx.strokeStyle = p1.kind === 'idle'
                            ? `rgba(64, 196, 255, ${{alpha.toFixed(3)}})`
                            : `rgba(0, 230, 118, ${{alpha.toFixed(3)}})`;
                        ctx.lineWidth = Math.max(1.2, (1 - age) * 3.2);
                        ctx.stroke();
                    }}
                }}

                // 2. Click / press ripples
                for (const r of ripples) {{
                    const p = Math.min(1, (now - r.t) / 380);
                    const rad = 6 + p * 22;
                    const alpha = (1 - p) * 0.85;
                    ctx.beginPath();
                    ctx.arc(r.x, r.y, rad, 0, Math.PI * 2);
                    ctx.strokeStyle = `rgba(255, 171, 64, ${{alpha.toFixed(3)}})`;
                    ctx.lineWidth = 2.2 * (1 - p * 0.5);
                    ctx.stroke();
                }}

                // 3. Current virtual cursor crosshair & glowing dot
                if (cur) {{
                    const col = pressed ? '#FFAB40' : (colors[cur.kind] || '#00E676');
                    const x = cur.x, y = cur.y;
                    ctx.save();
                    // Dark contrast halo so marker stays crisp over bright white tiles
                    ctx.beginPath();
                    ctx.arc(x, y, pressed ? 6.5 : 8.5, 0, Math.PI * 2);
                    ctx.strokeStyle = 'rgba(0, 0, 0, 0.75)';
                    ctx.lineWidth = 3.5;
                    ctx.stroke();

                    ctx.beginPath();
                    ctx.arc(x, y, pressed ? 6.5 : 8.5, 0, Math.PI * 2);
                    ctx.strokeStyle = col;
                    ctx.lineWidth = 2.0;
                    ctx.stroke();

                    // Tiny 4-tick crosshair
                    ctx.strokeStyle = col;
                    ctx.lineWidth = 1.4;
                    const g = pressed ? 9.5 : 11.5;
                    const l = g + 4.5;
                    ctx.beginPath();
                    ctx.moveTo(x - l, y); ctx.lineTo(x - g, y);
                    ctx.moveTo(x + g, y); ctx.lineTo(x + l, y);
                    ctx.moveTo(x, y - l); ctx.lineTo(x, y - g);
                    ctx.moveTo(x, y + g); ctx.lineTo(x, y + l);
                    ctx.stroke();

                    // Center core dot
                    ctx.beginPath();
                    ctx.arc(x, y, 2.6, 0, Math.PI * 2);
                    ctx.fillStyle = col;
                    ctx.fill();
                    ctx.restore();
                }}

                if (trail.length > 1 || ripples.length > 0) {{
                    rafId = requestAnimationFrame(drawFrame);
                }}
            }}

            canvas.__mcCursorUpdate = (x, y, kind) => {{
                const now = performance.now();
                if (kind === 'down') {{
                    pressed = true;
                    ripples.push({{ x, y, t: now }});
                }} else if (kind === 'up') {{
                    pressed = false;
                }}
                cur = {{ x, y, kind }};
                if (kind !== 'up' && kind !== 'physical') {{
                    trail.push({{ x, y, t: now, kind }});
                    if (trail.length > 42) trail.shift();
                }}
                if (rafId === null) {{
                    rafId = requestAnimationFrame(drawFrame);
                }}
            }};
        }})()"""
        try:
            self.page.evaluate(js_code)
            self._cursor_canvas_id = cid
            pos = self.get_mouse_pos()
            if pos is not None:
                self._render_cursor_marker(pos[0], pos[1], "idle")
        except Exception as e:  # pylint: disable=broad-exception-caught
            LOGGER.debug("Failed to start cursor overlay: %s", e)

    def _action_stop_cursor_overlay(self):
        """Remove the virtual mouse cursor visualization canvas."""
        if not self._cursor_canvas_id:
            return
        cid = self._cursor_canvas_id
        self._cursor_canvas_id = None
        if self.page is None or self.page.is_closed():
            return
        try:
            self.page.evaluate(
                f"(() => {{ const c = document.getElementById('{cid}'); if (c) c.remove(); }})()"
            )
        except Exception:  # pylint: disable=broad-exception-caught
            pass

    def _action_mouse_move_point_if_gen(self, x: float, y: float, gen: int) -> None:
        """Emit a single idle cursor point inside BrowserThread only if generation still matches."""
        if self.get_cursor_gen() != gen or self.is_physical_mouse_yielding():
            return
        if self.page is None or self.page.is_closed():
            return
        bounds = CanvasBounds.from_viewport(self.width, self.height)
        pt = bounds.clamp(Pt(x, y))
        self._record_synthetic_move(pt.x, pt.y)
        self.page.mouse.move(x=pt.x, y=pt.y, steps=1)
        self._set_mouse_pos(pt.x, pt.y)
        self._render_cursor_marker(pt.x, pt.y, "idle")

    def _action_mouse_move(
        self,
        x: float,
        y: float,
        steps: int,
        finish_event: threading.Event,
        *,
        duration_ms: int | None = None,
        humanize: bool = True,
        expressive: bool = True,
        is_drag: bool = False,
        cancel_event: threading.Event | None = None,
        profile: CursorProfile | None = None,
    ):
        """Move mouse to (x, y) using humanized trajectory (or raw steps if humanize=False)."""
        try:
            if self.page is None or self.page.is_closed():
                return
            if cancel_event is not None and cancel_event.is_set():
                return

            bounds = CanvasBounds.from_viewport(self.width, self.height)
            target = bounds.clamp(Pt(float(x), float(y)))

            if not humanize:
                self._record_synthetic_move(target.x, target.y)
                self.page.mouse.move(x=target.x, y=target.y, steps=max(1, int(steps)))
                self._set_mouse_pos(target.x, target.y)
                self._render_cursor_marker(target.x, target.y, "drag" if is_drag else "move")
                return

            cur = self.get_mouse_pos()
            if cur is None:
                start = bounds.clamp(
                    Pt(self.width * random.uniform(0.42, 0.58), self.height * random.uniform(0.42, 0.58))
                )
            else:
                start = bounds.clamp(Pt(cur[0], cur[1]))

            if duration_ms is None:
                dur_ms = estimate_approach_ms(
                    start, target, self.width, profile=profile, brisk=not expressive
                )
                if is_drag:
                    dur_ms = int(round(dur_ms * 1.18))
            else:
                dur_ms = max(1, int(duration_ms))

            if is_drag:
                pts = generate_drag(start, target, dur_ms, bounds, profile=profile)
            else:
                pts = generate_approach(
                    start, target, dur_ms, bounds, profile=profile, expressive=expressive
                )

            kind = "drag" if is_drag else "move"

            def _emit(px: float, py: float) -> bool:
                if self.page is None or self.page.is_closed():
                    return False
                self._record_synthetic_move(px, py)
                self.page.mouse.move(x=px, y=py, steps=1)
                self._set_mouse_pos(px, py)
                self._render_cursor_marker(px, py, kind)
                return True

            play_trajectory(
                pts,
                _emit,
                cancel_event=cancel_event,
                should_abort=self._stop_event.is_set,
            )
        finally:
            finish_event.set()

    def _action_mouse_click(
        self,
        delay: float,
        finish_event: threading.Event,
        x: float | None = None,
        y: float | None = None,
        *,
        jiggle: bool = True,
    ):
        """Atomic mouse click at explicit (x, y) with natural hold duration and safe <=1.2px micro-jiggle."""
        try:
            if self.page is None or self.page.is_closed():
                return
            bounds = CanvasBounds.from_viewport(self.width, self.height)
            hold_s = max(0.02, float(delay) / 1000.0)

            click_pt: Pt | None = None
            if x is not None and y is not None:
                click_pt = bounds.clamp(Pt(float(x), float(y)))
                self._record_synthetic_move(click_pt.x, click_pt.y)
                self.page.mouse.move(x=click_pt.x, y=click_pt.y, steps=1)
                self._set_mouse_pos(click_pt.x, click_pt.y)
            else:
                cur = self.get_mouse_pos()
                if cur is not None:
                    click_pt = bounds.clamp(Pt(cur[0], cur[1]))

            self._record_synthetic_button()
            self.page.mouse.down()
            if click_pt is not None:
                self._render_cursor_marker(click_pt.x, click_pt.y, "down")
            try:
                if jiggle and click_pt is not None and hold_s >= 0.045 and random.random() < 0.35:
                    # Stay strictly within MAX_CLICK_JIGGLE_PX (<< 20px Majsoul drag threshold)
                    angle = random.uniform(0.0, math.tau)
                    mag = random.uniform(0.3, MAX_CLICK_JIGGLE_PX)
                    jiggled = bounds.clamp(
                        Pt(click_pt.x + mag * math.cos(angle), click_pt.y + mag * math.sin(angle))
                    )
                    first_half = hold_s * random.uniform(0.35, 0.65)
                    time.sleep(first_half)
                    self._record_synthetic_move(jiggled.x, jiggled.y)
                    self.page.mouse.move(x=jiggled.x, y=jiggled.y, steps=1)
                    self._set_mouse_pos(jiggled.x, jiggled.y)
                    self._render_cursor_marker(jiggled.x, jiggled.y, "drag")
                    time.sleep(max(0.005, hold_s - first_half))
                else:
                    time.sleep(hold_s)
            finally:
                self._record_synthetic_button()
                self.page.mouse.up()
                cur_up = self.get_mouse_pos()
                if cur_up is not None:
                    self._render_cursor_marker(cur_up[0], cur_up[1], "up")
        finally:
            finish_event.set()

    def _action_mouse_down(self, finish_event: threading.Event, x: float | None = None, y: float | None = None):
        """Mouse down on page (re-syncs to explicit x, y if provided)."""
        try:
            if self.page is None or self.page.is_closed():
                return
            if x is not None and y is not None:
                bounds = CanvasBounds.from_viewport(self.width, self.height)
                pt = bounds.clamp(Pt(float(x), float(y)))
                self._record_synthetic_move(pt.x, pt.y)
                self.page.mouse.move(x=pt.x, y=pt.y, steps=1)
                self._set_mouse_pos(pt.x, pt.y)
            self._record_synthetic_button()
            self.page.mouse.down()
            cur = self.get_mouse_pos()
            if cur is not None:
                self._render_cursor_marker(cur[0], cur[1], "down")
        finally:
            finish_event.set()

    def _action_mouse_up(self, finish_event: threading.Event):
        """Mouse up on page."""
        try:
            if self.page is None or self.page.is_closed():
                return
            self._record_synthetic_button()
            self.page.mouse.up()
            cur = self.get_mouse_pos()
            if cur is not None:
                self._render_cursor_marker(cur[0], cur[1], "up")
        finally:
            finish_event.set()

    def _action_mouse_wheel(self, dx: float, dy: float, finish_event: threading.Event):
        try:
            if self.page is None or self.page.is_closed():
                return
            self._record_synthetic_wheel()
            self.page.mouse.wheel(dx, dy)
        finally:
            finish_event.set()

    def _action_autohu(self):
        """ call autohu function in page"""
        self.page.evaluate("() => view.DesktopMgr.Inst.setAutoHule(true)")

    def _action_start_overlay(self):
        """ Display overlay on page. Will ignore if already exist, or page is None"""

        if self.is_overlay_working():   # skip if overlay already working
            return
        self._canvas_id = utils.random_str(8) # random 8-byte alpha-numeric string
        js_code = f"""(() => {{
            // Create a canvas element and add it to the document body
            const canvas = document.createElement('canvas');
            canvas.id = '{self._canvas_id}';
            canvas.width = {self.width}; // Width of the canvas
            canvas.height = {self.height}; // Height of the canvas
            
            // Set styles to ensure the canvas is on top
            canvas.style.position = 'fixed'; // Use 'fixed' or 'absolute' positioning
            canvas.style.left = '0'; // Position at the top-left corner of the viewport
            canvas.style.top = '0';
            canvas.style.zIndex = '9999999'; // High z-index to ensure it is on top
            canvas.style.pointerEvents = 'none'; // Make the canvas click-through
            document.body.appendChild(canvas);            
            }})()"""
        self.page.evaluate(js_code)

    def _action_stop_overlay(self):
        """ Remove overlay from page"""

        if self.is_overlay_working() is False:
            return
        js_code = f"""(() => {{
            const canvas = document.getElementById('{self._canvas_id}');
            if (canvas) {{
                canvas.remove();
            }}
            }})()"""
        self.page.evaluate(js_code)
        self._canvas_id = None
        self._last_botleft_text = None
        self._last_guide = None
        self._last_indicators = None

    def _overlay_text_params(self):
        font_size = int(self.height/45)  # e.g., 22
        line_space = int(self.height/45/2)
        min_box_width = font_size * 15  # Minimum box width
        initial_box_height = line_space * 2 + (font_size + line_space) * 6  # based on number of lines
        box_top = int(self.height * 0.44)  # Distance from the top
        box_left = int(self.width * 0.14)  # Distance from the left
        return (font_size, line_space, min_box_width, initial_box_height, box_top, box_left)

    def _action_overlay_update_guide(self, line1: str, option_title: str, options: list):
        if not self.is_overlay_working():
            return

        font_size, line_space, min_box_width, initial_box_height, box_top, box_left = self._overlay_text_params()
        if options:
            options_data = [
                [opt[0], f"{opt[1]*100:4.0f}%", opt[2] if len(opt) > 2 else ""]
                for opt in options
            ]
        else:
            options_data = []

        js_line1 = json.dumps(line1)
        js_option_title = json.dumps(option_title)
        js_options_data = json.dumps(options_data)

        js_code = f"""
        (() => {{
            const canvas = document.getElementById('{self._canvas_id}');
            if (!canvas || !canvas.getContext) {{
                return;
            }}
            const ctx = canvas.getContext('2d');
            const options = {js_options_data};

            // Measure first line & option rows to determine box width cleanly
            ctx.font = "{font_size * 2}px Arial";
            const firstLineMetrics = ctx.measureText({js_line1});
            let box_width = Math.max(firstLineMetrics.width + {font_size}*2, {min_box_width});

            ctx.font = "{font_size}px Arial";
            const percX = {box_left} + {font_size}*10.5;
            const effX = {box_left} + {font_size}*14.5;
            options.forEach(option => {{
                const [text, perc, eff] = option;
                const rowEnd = eff
                    ? (effX - {box_left}) + ctx.measureText(eff).width + {font_size}
                    : (percX - {box_left}) + ctx.measureText(perc).width + {font_size};
                if (rowEnd > box_width) {{
                    box_width = rowEnd;
                }}
            }});
            const maxAllowedW = Math.max({min_box_width}, {self.width} - {box_left} - {font_size});
            box_width = Math.min(box_width, maxAllowedW);
            let box_height = {initial_box_height}; // Pre-defined box height based on number of lines
            
            // Clear the drawing area
            ctx.clearRect({box_left}, {box_top}, {self.width}-{box_left}, {initial_box_height});            
            // Draw the semi-transparent background box
            ctx.fillStyle = "rgba(0, 0, 0, 0.55)";
            ctx.fillRect({box_left}, {box_top}, box_width, box_height);

            // Reset font to draw the first line
            ctx.font = "{font_size * 2}px Arial";
            ctx.fillStyle = "#FFFFFF";
            ctx.textBaseline = "top";
            ctx.fillText({js_line1}, {box_left} + {font_size}, {box_top} + {line_space} * 2, box_width - {font_size}*2);

            // Adjust y-position for the subtitle and option lines
            let yPos = {box_top} + {font_size * 2} + {line_space} * 4; // Position after the first line
            ctx.font = "{font_size}px Arial"; // Font size for options subtitle and lines
            
            // Draw options subtitle
            ctx.fillText({js_option_title}, {box_left} + {font_size}*2, yPos);
            yPos += {font_size} + {line_space}; // Adjust yPos for option lines

            // Draw each option line (tile, probability, optional efficiency comparison)
            options.forEach(option => {{
                const [text, perc, eff] = option;
                ctx.fillStyle = "#FFFFFF";
                ctx.fillText(text, {box_left} + {font_size}*2, yPos);
                ctx.fillText(perc, percX, yPos);
                if (eff) {{
                    ctx.fillStyle = "#AEE6FF";
                    ctx.fillText(eff, effX, yPos, Math.max(40, box_width - (effX - {box_left}) - {font_size}*0.5));
                }}
                yPos += {font_size} + {line_space};
            }});
        }})();"""
        self.page.evaluate(js_code)
        self._last_guide = (line1, option_title, options)

    def _action_overlay_clear_guide(self):
        """ delete text and the background box"""
        if self.is_overlay_working() is False:
            return
        font_size, line_space, min_box_width, initial_box_height, box_top, box_left = self._overlay_text_params()

        js_code = f"""(() => {{
            const canvas = document.getElementById('{self._canvas_id}');
            if (!canvas || !canvas.getContext) {{
                return;
            }}
            const ctx = canvas.getContext('2d');

            // Clear the drawing area
            ctx.clearRect({box_left}, {box_top}, {self.width}-{box_left}, {initial_box_height});
        }})();"""
        self.page.evaluate(js_code)
        self._last_guide = None

    def _action_overlay_update_botleft(self, text:str=None):
        """Render status + AI agreement rate + recent 5 blunders in the top-right corner
        (below the ? / settings icons, avoiding any overlap with hand tiles)."""
        if self.is_overlay_working() is False:
            return

        font_size = max(12, int(self.height / 54))
        box_top = 0.115
        box_left = 0.72
        box_width = 0.275
        clear_height = 0.50

        js_text = json.dumps(text or "")

        js_code = f"""(() => {{
            const canvas = document.getElementById('{self._canvas_id}');
            if (!canvas || !canvas.getContext) {{
                return;
            }}
            const ctx = canvas.getContext('2d');

            const clearX = canvas.width * {box_left};
            const by = canvas.height * {box_top};
            const maxW = canvas.width * {box_width};
            const boxRight = clearX + maxW;
            const clearH = canvas.height * {clear_height};
            ctx.clearRect(clearX, by, maxW, clearH);

            const text = {js_text};
            if (!text) {{
                return;
            }}

            const lines = text.split('\\n').filter(l => l.length > 0);
            const padX = {font_size} * 0.5;
            const padY = {font_size} * 0.45;
            const lineHeight = {font_size} * 1.32;
            ctx.font = "{font_size}px Arial";

            let contentW = 0;
            lines.forEach(line => {{
                const w = ctx.measureText(line).width;
                if (w > contentW) contentW = w;
            }});
            const bw = Math.min(maxW, contentW + padX * 2);
            const bx = boxRight - bw;
            const bh = Math.min(clearH, padY * 2 + lines.length * lineHeight);

            ctx.fillStyle = "rgba(0, 0, 0, 0.42)";
            ctx.fillRect(bx, by, bw, bh);

            ctx.textBaseline = "top";
            ctx.textAlign = "right";

            lines.forEach((line, index) => {{
                if (line.includes('⚠振听')) {{
                    ctx.fillStyle = "#FF6E6E";
                }} else if (line.startsWith('🀄')) {{
                    ctx.fillStyle = "#69F0AE";
                }} else if (line.startsWith('🧱 终盘')) {{
                    ctx.fillStyle = "#FFAB40";
                }} else if (line.startsWith('⚠')) {{
                    ctx.fillStyle = "#FFD54F";
                }} else {{
                    ctx.fillStyle = "#FFFFFF";
                }}
                ctx.fillText(line, boxRight - padX, by + padY + lineHeight * index, bw - padX * 2);
            }});
            ctx.textAlign = "start";
        }})()"""
        self.page.evaluate(js_code)
        self._last_botleft_text = text

    def _action_overlay_update_indicators(self, indicators:list[dict]):
        """Draw probability bars, optimal tile highlight border, and defense badges above hand tiles."""
        if not self.is_overlay_working():
            return

        js_items = json.dumps(indicators)
        clear_left = int(self.width * 0.115)
        clear_top = int(self.height * 0.68)
        clear_w = int(self.width * 0.85)
        clear_h = int(self.height - clear_top)

        js_code = f"""(() => {{
            const canvas = document.getElementById('{self._canvas_id}');
            if (!canvas || !canvas.getContext) return;
            const ctx = canvas.getContext('2d');
            ctx.clearRect({clear_left}, {clear_top}, {clear_w}, {clear_h});

            const items = {js_items};
            const badgeColors = {{
                genbutsu: '#00E676',
                kabe: '#FFCA28',
                suji: '#29B6F6'
            }};

            items.forEach(item => {{
                const cx = item.x;
                const cy = item.y;
                const tw = item.tile_w;
                const th = item.tile_h;
                const prob = item.prob || 0;
                const isBest = !!item.is_best;
                const tileTop = cy - th * 0.5;
                const tileLeft = cx - tw * 0.5;

                // 1. Highlight box around optimal recommended tile
                if (isBest) {{
                    ctx.save();
                    ctx.strokeStyle = '#00E676';
                    ctx.lineWidth = Math.max(2, tw * 0.07);
                    ctx.shadowColor = '#00E676';
                    ctx.shadowBlur = 8;
                    ctx.strokeRect(tileLeft + 1, tileTop + 1, tw - 2, th - 2);
                    ctx.restore();
                }}

                // 2. Probability bar above tile
                if (prob >= 0.01) {{
                    const maxBarH = th * 0.85;
                    const barH = Math.max(4, maxBarH * Math.min(1, prob));
                    const barW = tw * 0.56;
                    const barX = cx - barW * 0.5;
                    const barBottom = tileTop - th * 0.28;
                    const barY = barBottom - barH;

                    ctx.fillStyle = isBest ? 'rgba(0, 230, 118, 0.88)' : 'rgba(64, 196, 255, 0.72)';
                    ctx.fillRect(barX, barY, barW, barH);

                    const pctText = Math.round(prob * 100) + '%';
                    const fontSize = Math.max(10, Math.round(tw * 0.26));
                    ctx.font = 'bold ' + fontSize + 'px Arial';
                    ctx.textAlign = 'center';
                    ctx.textBaseline = 'bottom';
                    ctx.fillStyle = isBest ? '#00E676' : '#FFFFFF';
                    ctx.fillText(pctText, cx, barY - 2);
                }}

                // 3. Defense safety badge (现 / 壁 / 筋)
                if (item.badge) {{
                    const bSize = Math.max(11, Math.round(tw * 0.28));
                    const pillW = tw * 0.62;
                    const pillH = bSize + 4;
                    const pillX = cx - pillW * 0.5;
                    const pillY = tileTop - pillH - 2;
                    ctx.fillStyle = badgeColors[item.badge_level] || '#90A4AE';
                    ctx.fillRect(pillX, pillY, pillW, pillH);
                    ctx.font = 'bold ' + bSize + 'px Arial';
                    ctx.textAlign = 'center';
                    ctx.textBaseline = 'middle';
                    ctx.fillStyle = '#000000';
                    ctx.fillText(item.badge, cx, pillY + pillH * 0.5 + 0.5);
                }}
            }});
            ctx.textAlign = 'start';
        }})();"""
        self.page.evaluate(js_code)
        self._last_indicators = indicators

    def _action_overlay_clear_indicators(self):
        """Clear the hand tile indicators area."""
        if not self.is_overlay_working():
            return
        clear_left = int(self.width * 0.115)
        clear_top = int(self.height * 0.68)
        clear_w = int(self.width * 0.85)
        clear_h = int(self.height - clear_top)
        js_code = f"""(() => {{
            const canvas = document.getElementById('{self._canvas_id}');
            if (!canvas || !canvas.getContext) return;
            const ctx = canvas.getContext('2d');
            ctx.clearRect({clear_left}, {clear_top}, {clear_w}, {clear_h});
        }})();"""
        self.page.evaluate(js_code)
        self._last_indicators = None


    def _set_overlay_visibility(self, visible: bool):
        """Temporarily hide/show HUD & cursor overlay canvases so visual template matching sees the clean game."""
        ids = [cid for cid in (self._canvas_id, self._cursor_canvas_id) if cid]
        if not ids or self.page is None or self.page.is_closed():
            return
        vis = "visible" if visible else "hidden"
        js_ids = json.dumps(ids)
        try:
            self.page.evaluate(
                f"(() => {{ for (const id of {js_ids}) {{ const c = document.getElementById(id); if (c) c.style.visibility = '{vis}'; }} }})()"
            )
        except Exception:  # pylint: disable=broad-exception-caught
            pass

    def _action_screen_shot(self, res_queue:queue.Queue, time_ms:int=5000):
        """ Take screenshot via CDP Page.captureScreenshot (avoids Playwright viewport
        emulation override that causes a brief DPI shrink/flash on Windows HiDPI screens).
        Temporarily hides the HUD canvas so overlay text never pollutes template matching.
        """
        if self.is_page_normal():
            self._set_overlay_visibility(False)
            try:
                try:
                    if self._cdp_session is None:
                        self._cdp_session = self.context.new_cdp_session(self.page)
                    res = self._cdp_session.send(
                        "Page.captureScreenshot",
                        {"format": "png", "fromSurface": True},
                    )
                    ss_bytes = base64.b64decode(res["data"])
                    res_queue.put(ss_bytes)
                    return
                except Exception as cdp_err:
                    LOGGER.debug("CDP screenshot failed, falling back to page.screenshot: %s", cdp_err)
                    self._cdp_session = None

                try:
                    ss_bytes:BytesIO = self.page.screenshot(timeout=time_ms)
                    res_queue.put(ss_bytes)
                except Exception as e:
                    LOGGER.error("Error taking screenshot: %s", e, exc_info=True)
                    res_queue.put(None)
            finally:
                self._set_overlay_visibility(True)
        else:
            res_queue.put(None)
            LOGGER.debug("Page not loaded, no screenshot")
