""" Game Broswer class for controlling maj-soul web client operations"""
import base64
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

class GameBrowser:
    """ Wrapper for Playwright browser controlling maj-soul operations
    Browser runs in a thread, and actions are queued to be processed by the thread"""

    def __init__(self, width:int, height:int):
        """ Set browser with viewport size (width, height)"""
        self.width = width
        self.height = height
        self._action_queue = queue.Queue()       # thread safe queue for actions
        self._stop_event = threading.Event()    # set this event to stop processing actions
        self._browser_thread = None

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

        # overlay info
        self._canvas_id = None              # for overlay
        self._last_botleft_text = None
        self._last_guide = None
        self._last_indicators = None
        self._mouse_pos: tuple[float, float] | None = None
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
        if height is not None:
            self.height = height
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
        with sync_playwright() as playwright:
            if enable_chrome_ext:
                try:
                    # Initilize browser
                    chromium = playwright.chromium
                    self.context = chromium.launch_persistent_context(
                        user_data_dir=utils.sub_folder(Folder.BROWSER_DATA),
                        headless=False,
                        viewport={'width': self.width, 'height': self.height},
                        proxy=proxy_object,
                        ignore_default_args=["--enable-automation"],
                        args=[
                            "--noerrdialogs",
                            "--no-sandbox",
                            disable_extensions_except_args,
                            load_extension_args
                        ]
                    )
                except Exception as e:
                    LOGGER.error('Error launching the browser: %s', e, exc_info=True)
                    return
            else:
                try:
                    # Initilize browser
                    chromium = playwright.chromium
                    self.context = chromium.launch_persistent_context(
                        user_data_dir=utils.sub_folder(Folder.BROWSER_DATA),
                        headless=False,
                        viewport={'width': self.width, 'height': self.height},
                        proxy=proxy_object,
                        ignore_default_args=["--enable-automation"],
                        args=["--noerrdialogs", "--no-sandbox"]
                    )
                except Exception as e:
                    LOGGER.error('Error launching the browser: %s', e, exc_info=True)
                    return

            try:
                # Reuse persistent context's initial page to avoid leaving a stray blank tab
                self.page = self.context.pages[0] if self.context.pages else self.context.new_page()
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
                            self._cdp_session = None
                            self._last_update_time = 0
                        else:
                            LOGGER.info("All browser pages closed. exiting browser thread.")
                            break

                    if time.time() - self._last_update_time > 1:
                        try:
                            title = self.page.title()
                            self._page_title = title if title else (self._page_title or "Majsoul")
                            # check zoom level
                            self.zoomlevel_check = self.page.evaluate("() => window.devicePixelRatio")
                            self._last_update_time = time.time()
                        except TargetClosedError:
                            if self.page.is_closed():
                                continue
                            raise
                        except Exception as nav_e:
                            # Transient error during page navigation/redirect; do NOT kill browser thread
                            LOGGER.debug("Transient page check error (ignoring): %s", nav_e)
                            self._last_update_time = time.time()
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

    def mouse_move(self, x:int, y:int, steps:int=5, blocking:bool=False):
        """ Queue action: mouse move to (x,y) on viewport
        if block, wait until action is done"""
        finish_event = threading.Event()
        self._action_queue.put(lambda: self._action_mouse_move(x, y, steps, finish_event))
        if blocking:
            finish_event.wait()

    def mouse_click(self, delay:float=80, blocking:bool=False, x:float|None=None, y:float|None=None):
        """ Queue action: mouse click at (x,y) on viewport (or current pos if x/y None).
        if blocking, wait until action is done"""
        finish_event = threading.Event()
        self._action_queue.put(lambda: self._action_mouse_click(delay, finish_event, x, y))
        if blocking:
            finish_event.wait()

    def mouse_down(self, blocking:bool=False, x:float|None=None, y:float|None=None):
        """ Queue action: mouse down on page (moves to x,y first if specified)"""
        finish_event = threading.Event()
        self._action_queue.put(lambda: self._action_mouse_down(finish_event, x, y))
        if blocking:
            finish_event.wait()

    def mouse_up(self,blocking:bool=False):
        """ Queue action: mouse up on page"""
        finish_event = threading.Event()
        self._action_queue.put(lambda: self._action_mouse_up(finish_event))
        if blocking:
            finish_event.wait()

    def mouse_wheel(self, dx:float, dy:float, blocking:bool=False):
        """ Queue action for mouse wheel"""
        finish_event = threading.Event()
        self._action_queue.put(lambda: self._action_mouse_wheel(dx, dy, finish_event))
        if blocking:
            finish_event.wait()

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

    def _action_mouse_move(self, x:int, y:int, steps:int, finish_event:threading.Event):
        """ move mouse to (x,y) with steps, and set finish_event when done"""
        self.page.mouse.move(x=x, y=y, steps=steps)
        finish_event.set()

    def _action_mouse_click(self, delay:float, finish_event:threading.Event, x:float|None=None, y:float|None=None):
        """ Atomic mouse click at explicit (x, y) so physical cursor inside window cannot hijack clicks."""
        if x is not None and y is not None:
            self.page.mouse.click(x=x, y=y, delay=delay)
        else:
            self.page.mouse.down()
            time.sleep(delay/1000)
            self.page.mouse.up()
        finish_event.set()

    def _action_mouse_down(self, finish_event:threading.Event, x:float|None=None, y:float|None=None):
        """ mouse down on page (re-syncs to explicit x,y if provided)"""
        if x is not None and y is not None:
            self.page.mouse.move(x=x, y=y, steps=1)
        self.page.mouse.down()
        finish_event.set()

    def _action_mouse_up(self, finish_event:threading.Event):
        """ mouse up on page"""
        self.page.mouse.up()
        finish_event.set()

    def _action_mouse_wheel(self, dx:float, dy:float, finish_event:threading.Event):
        self.page.mouse.wheel(dx, dy)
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
        """Temporarily hide/show the HUD overlay canvas so visual template matching sees the clean game."""
        if not self.is_overlay_working():
            return
        vis = "visible" if visible else "hidden"
        try:
            self.page.evaluate(
                f"(() => {{ const c = document.getElementById('{self._canvas_id}'); if (c) c.style.visibility = '{vis}'; }})()"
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
