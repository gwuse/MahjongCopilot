"""
Main GUI implementation for Mahjong Copilot
The GUI is a desktop app based on tkinter library
GUI functions: controlling browser settings, displaying AI guidance info, game status
"""

import os
import tkinter as tk
from tkinter import ttk, messagebox

from bot_manager import (
    BotManager,
    build_annotated_guide,
    format_persistent_tenpai_status,
    format_wall_status,
)
from common.utils import Folder, GameMode, GAME_MODES, GameClientType
from common.utils import UiState, sub_file, sub_folder, error_to_str
from common.log_helper import LOGGER, LogHelper
from common.settings import Settings
from common.mj_helper import GameInfo, MJAI_TILE_2_UNICODE
from updater import Updater, UpdateStatus
from .utils import GUI_STYLE
from .settings_window import SettingsWindow
from .help_window import HelpWindow
from .widgets import *  # pylint: disable=wildcard-import, unused-wildcard-import


class MainGUI(tk.Tk):
    """ Main GUI Window"""
    def __init__(self, setting:Settings, bot_manager:BotManager):
        super().__init__()
        self.bot_manager = bot_manager
        self.st = setting
        self.updater = Updater(
            self.st.update_url,
            allow_upstream_update=getattr(self.st, 'allow_upstream_update', False),
        )
        self.after_idle(self.updater.load_help)
        self.after_idle(self.updater.check_update)        # check update when idle
        
        icon = tk.PhotoImage(file=sub_file(Folder.RES,'icon.png'))
        self.iconphoto(True, icon)
        self.protocol("WM_DELETE_WINDOW", self._on_exit)        # confirmation before close window  
        size = (680, 620)      
        self.geometry(f"{size[0]}x{size[1]}")
        self.minsize(650, 560)
        self._topmost_enabled = False
        self._last_hand_key = None
        self._last_options_key = None
        # Styling
        scaling_factor = self.winfo_fpixels('1i') / 96
        GUI_STYLE.set_dpi_scaling(scaling_factor)
        style = ttk.Style(self)
        GUI_STYLE.set_style_normal(style)
        # icon resources:
        self.icon_green = sub_file(Folder.RES,'green.png')
        self.icon_red = sub_file(Folder.RES,'red.png')
        self.icon_yellow = sub_file(Folder.RES,'yellow.png')
        self.icon_gray =sub_file(Folder.RES,'gray.png')
        self.icon_ready = sub_file(Folder.RES,'ready.png')

        # create window widgets
        self._create_widgets()

        self.bot_manager.start()        # start the main program
        self.gui_update_delay = 50      # in ms
        self._update_gui_info()         # start updating gui info
        

    def _create_widgets(self):
        """ Create all widgets in the main window"""
        # Main window properties
        self.title(self.st.lan().APP_TITLE)        
        
        # container for grid control
        self.grid_frame = tk.Frame(self)
        self.grid_frame.pack(fill=tk.BOTH, expand=True)
        self.grid_frame.grid_columnconfigure(0, weight=1)
        grid_args = {'column':0, 'sticky': tk.EW, 'padx': 5, 'pady': 2}
        
        # === toolbar frame (row 0) ===
        cur_row = 0
        tb_ht = 70
        pack_args = {'side':tk.LEFT, 'padx':4, 'pady':4}
        self.toolbar = ToolBar(self.grid_frame, tb_ht)
        self.toolbar.grid(row=cur_row, **grid_args)
        self.grid_frame.grid_rowconfigure(cur_row, weight=0)
        
        # start game button
        self.toolbar.add_sep()
        self.btn_start_browser = self.toolbar.add_button(
            self.st.lan().START_BROWSER, 'majsoul.png', self._on_btn_start_browser_clicked)               
        # buttons on toolbar
        self.toolbar.add_sep()
        self.toolbar.add_button(self.st.lan().SETTINGS, 'settings.png', self._on_btn_settings_clicked)
        self.toolbar.add_button(self.st.lan().OPEN_LOG_FILE, 'log.png', self._on_btn_log_clicked)
        self.btn_help = self.toolbar.add_button(self.st.lan().HELP, 'help.png', self._on_btn_help_clicked)
        self.toolbar.add_sep()
        self.toolbar.add_button(self.st.lan().EXIT, 'exit.png', self._on_exit)
        
        # === 2nd toolbar ===
        cur_row += 1
        self.tb2 = ToolBar(self.grid_frame, tb_ht)
        self.tb2.grid(row=cur_row, **grid_args)
        sw_ft_sz = 10
        self.tb2.add_sep()
        # Switches
        self.switch_overlay = ToggleSwitch(
            self.tb2, self.st.lan().WEB_OVERLAY, tb_ht, font_size=sw_ft_sz, command=self._on_switch_hud_clicked)
        self.switch_overlay.pack(**pack_args)
        self.tb2.add_sep()
        self.switch_autoplay = ToggleSwitch(
            self.tb2, self.st.lan().AUTOPLAY, tb_ht, font_size=sw_ft_sz, command=self._on_switch_autoplay_clicked)
        self.switch_autoplay.pack(**pack_args)
        # auto join
        self.tb2.add_sep()
        self.switch_autojoin = ToggleSwitch(
            self.tb2, self.st.lan().AUTO_JOIN_GAME, tb_ht, font_size=sw_ft_sz, command=self._on_switch_autojoin_clicked)
        self.switch_autojoin.pack(**pack_args)
        # combo boxrd for auto join level and mode
        _frame = tk.Frame(self.tb2)
        _frame.pack(**pack_args)
        self.auto_join_level_var = tk.StringVar(value=self.st.lan().GAME_LEVELS[self.st.auto_join_level])
        options = self.st.lan().GAME_LEVELS
        combo_autojoin_level = ttk.Combobox(_frame, textvariable=self.auto_join_level_var, values=options, state="readonly", width=8)
        combo_autojoin_level.grid(row=0, column=0, padx=3, pady=3)   
        combo_autojoin_level.bind("<<ComboboxSelected>>", self._on_autojoin_level_selected)        
        mode_idx = GAME_MODES.index(self.st.auto_join_mode)
        self.auto_join_mode_var = tk.StringVar(value=self.st.lan().GAME_MODES[mode_idx])
        options = self.st.lan().GAME_MODES
        combo_autojoin_mode = ttk.Combobox(_frame, textvariable=self.auto_join_mode_var, values=options, state="readonly", width=8)
        combo_autojoin_mode.grid(row=1, column=0, padx=3, pady=3)
        combo_autojoin_mode.bind("<<ComboboxSelected>>", self._on_autojoin_mode_selected)
        # timer
        self.timer = Timer(self.tb2, tb_ht, sw_ft_sz, self.st.lan().AUTO_JOIN_TIMER)
        self.timer.set_callback(self.bot_manager.disable_autojoin)        # stop autojoin when time is up
        self.timer.pack(**pack_args)
        self.tb2.add_sep()

        # === 3rd quick-control bar (presets, quick randomization level, replays folder, pin-top) ===
        cur_row += 1
        self.quick_bar = ttk.Frame(self.grid_frame)
        self.quick_bar.grid(row=cur_row, **grid_args)
        self.grid_frame.grid_rowconfigure(cur_row, weight=0)

        ttk.Label(self.quick_bar, text=self.st.lan().PRESET_LABEL + ":").pack(side=tk.LEFT, padx=(4, 2), pady=2)
        self.preset_var = tk.StringVar(value=self.st.lan().PRESETS[0])
        self.combo_preset = ttk.Combobox(
            self.quick_bar, textvariable=self.preset_var,
            values=self.st.lan().PRESETS, state="readonly", width=13,
        )
        self.combo_preset.pack(side=tk.LEFT, padx=(0, 8), pady=2)
        self.combo_preset.bind("<<ComboboxSelected>>", self._on_preset_selected)

        ttk.Label(self.quick_bar, text=self.st.lan().QUICK_RANDOM + ":").pack(side=tk.LEFT, padx=(2, 2), pady=2)
        self._quick_rc_options = ['0 (Off)', '1', '2', '3', '4', '5 (Top3)']
        self.quick_random_var = tk.StringVar(value=self._format_quick_rc(self.st.ai_randomize_choice))
        self.combo_quick_random = ttk.Combobox(
            self.quick_bar, textvariable=self.quick_random_var,
            values=self._quick_rc_options, state="readonly", width=10,
        )
        self.combo_quick_random.pack(side=tk.LEFT, padx=(0, 8), pady=2)
        self.combo_quick_random.bind("<<ComboboxSelected>>", self._on_quick_random_selected)

        ttk.Button(
            self.quick_bar, text=self.st.lan().OPEN_REPLAYS,
            command=self._on_btn_replays_clicked, width=10,
        ).pack(side=tk.LEFT, padx=(0, 8), pady=2)

        self.topmost_var = tk.BooleanVar(value=getattr(self, '_topmost_enabled', False))
        ttk.Checkbutton(
            self.quick_bar,
            text=self.st.lan().WINDOW_TOPMOST,
            variable=self.topmost_var,
            command=self._on_topmost_toggled,
        ).pack(side=tk.RIGHT, padx=(4, 6), pady=2)

        # === Persistent Tenpai / Wall / Guardrail status banner ===
        cur_row += 1
        self.tenpai_banner = tk.Frame(
            self.grid_frame, bg="#EEF3F8", highlightbackground="#D0DAE5", highlightthickness=1
        )
        self.tenpai_banner.grid(row=cur_row, **grid_args)
        self.grid_frame.grid_rowconfigure(cur_row, weight=0)

        self.tenpai_var = tk.StringVar(value="")
        self.lbl_tenpai = tk.Label(
            self.tenpai_banner, textvariable=self.tenpai_var,
            font=GUI_STYLE.font_normal("Segoe UI Emoji", 11),
            bg="#EEF3F8", fg="#1B5E20", anchor=tk.W, justify=tk.LEFT, padx=8, pady=3,
        )
        self.lbl_tenpai.pack(side=tk.LEFT, fill=tk.X, expand=True)

        self.wall_var = tk.StringVar(value="")
        self.lbl_wall = tk.Label(
            self.tenpai_banner, textvariable=self.wall_var,
            font=GUI_STYLE.font_normal("Segoe UI Emoji", 10),
            bg="#EEF3F8", fg="#37474F", anchor=tk.E, padx=8, pady=3,
        )
        self.lbl_wall.pack(side=tk.RIGHT)

        # === AI guidance card ===
        cur_row += 1
        ai_header = ttk.Frame(self.grid_frame)
        ai_header.grid(row=cur_row, **grid_args)
        self.grid_frame.grid_rowconfigure(cur_row, weight=0)
        ttk.Label(ai_header, text=self.st.lan().AI_OUTPUT).pack(side=tk.LEFT)
        self.guardrail_var = tk.StringVar(value="")
        self.lbl_guardrail = tk.Label(
            ai_header, textvariable=self.guardrail_var,
            font=GUI_STYLE.font_normal("Segoe UI Emoji", 9),
            fg="#B71C1C", anchor=tk.E,
        )
        self.lbl_guardrail.pack(side=tk.RIGHT, padx=(8, 2))

        cur_row += 1
        self.ai_card = tk.Frame(
            self.grid_frame, bg="#FFFFFF",
            highlightbackground="#D0DAE5", highlightthickness=1, padx=10, pady=8,
        )
        self.ai_card.grid(row=cur_row, column=0, sticky=tk.NSEW, padx=5, pady=2)
        self.grid_frame.grid_rowconfigure(cur_row, weight=1)

        self.ai_main_var = tk.StringVar(value="")
        self.lbl_ai_main = tk.Label(
            self.ai_card, textvariable=self.ai_main_var,
            font=GUI_STYLE.font_normal("Segoe UI Emoji", 17),
            bg="#FFFFFF", fg="#0D3B66", anchor=tk.W, justify=tk.LEFT, wraplength=620,
        )
        self.lbl_ai_main.pack(fill=tk.X, pady=(0, 6))

        # Top-3 visual probability bar rows
        self.options_frame = tk.Frame(self.ai_card, bg="#FFFFFF")
        self.options_frame.pack(fill=tk.X, pady=(0, 6))
        self._opt_rows = []
        for _ in range(3):
            row_f = tk.Frame(self.options_frame, bg="#FFFFFF")
            row_f.pack(fill=tk.X, pady=2)
            lbl_name = tk.Label(
                row_f, text="", width=11, anchor=tk.W,
                font=GUI_STYLE.font_normal("Segoe UI Emoji", 12),
                bg="#FFFFFF", fg="#263238",
            )
            lbl_name.pack(side=tk.LEFT)
            bar_canvas = tk.Canvas(
                row_f, width=150, height=16, bg="#ECEFF1",
                highlightthickness=0, bd=0,
            )
            bar_canvas.pack(side=tk.LEFT, padx=(4, 8))
            lbl_pct = tk.Label(
                row_f, text="", width=5, anchor=tk.E,
                font=GUI_STYLE.font_normal("Segoe UI", 11),
                bg="#FFFFFF", fg="#37474F",
            )
            lbl_pct.pack(side=tk.LEFT)
            lbl_eff = tk.Label(
                row_f, text="", anchor=tk.W,
                font=GUI_STYLE.font_normal("Segoe UI Emoji", 10),
                bg="#FFFFFF", fg="#0277BD",
            )
            lbl_eff.pack(side=tk.LEFT, padx=(8, 0), fill=tk.X, expand=True)
            self._opt_rows.append((row_f, lbl_name, bar_canvas, lbl_pct, lbl_eff))

        # Coach / post-game review text area
        self.coach_var = tk.StringVar(value="")
        self.lbl_coach = tk.Label(
            self.ai_card, textvariable=self.coach_var,
            font=GUI_STYLE.font_normal("Segoe UI Emoji", 10),
            bg="#FFFFFF", fg="#B45309", anchor=tk.NW, justify=tk.LEFT, wraplength=620,
        )
        self.lbl_coach.pack(fill=tk.BOTH, expand=True, pady=(2, 0))

        # === game info (color-coded hand card) ===
        cur_row += 1
        _label = ttk.Label(self.grid_frame, text=self.st.lan().GAME_INFO)
        _label.grid(row=cur_row, **grid_args)
        self.grid_frame.grid_rowconfigure(cur_row, weight=0)
        cur_row += 1
        self.hand_card = tk.Frame(
            self.grid_frame, bg="#FFFFFF",
            highlightbackground="#D0DAE5", highlightthickness=1, padx=8, pady=4,
        )
        self.hand_card.grid(row=cur_row, **grid_args)
        self.grid_frame.grid_rowconfigure(cur_row, weight=0)
        self.text_gameinfo = tk.Text(
            self.hand_card,
            height=1, bd=0, highlightthickness=0, bg="#FFFFFF",
            font=GUI_STYLE.font_normal("Segoe UI Emoji", 21),
            cursor="arrow", state=tk.DISABLED, wrap=tk.NONE,
        )
        self.text_gameinfo.pack(fill=tk.X, expand=True)
        self.text_gameinfo.tag_configure("man", foreground="#C62828")
        self.text_gameinfo.tag_configure("pin", foreground="#1565C0")
        self.text_gameinfo.tag_configure("sou", foreground="#2E7D32")
        self.text_gameinfo.tag_configure("honor", foreground="#37474F")
        self.text_gameinfo.tag_configure("sep", foreground="#90A4AE")
        self.text_gameinfo.tag_configure("tsumo", background="#FFF8E1")
        self._last_hand_key = None
        self._last_options_key = None
        
        # === Model info ===
        cur_row += 1
        self.model_bar = StatusBar(self.grid_frame, 2)
        self.model_bar.grid(row=cur_row, column=0, sticky='ew', padx=1, pady=1)
        self.grid_frame.grid_rowconfigure(cur_row, weight=0)
        
        # === status bar ===
        cur_row += 1
        self.status_bar = StatusBar(self.grid_frame, 3)
        self.status_bar.grid(row=cur_row, column=0, sticky='ew', padx=1, pady=1)
        self.grid_frame.grid_rowconfigure(cur_row, weight=0)
    
    def report_callback_exception(self, exc, val, tb):
        """ override exception handling: write to log"""
        LOGGER.error("GUI uncaught exception: %s", exc, exc_info=True)
        # super().report_callback_exception(exc, val, tb)
    
    def _on_autojoin_level_selected(self, _event):
        new_value = self.auto_join_level_var.get()    # convert to index
        self.st.auto_join_level = self.st.lan().GAME_LEVELS.index(new_value)
        
        
    def _on_autojoin_mode_selected(self, _event):
        new_mode = self.auto_join_mode_var.get()  # convert to string
        new_mode = self.st.lan().GAME_MODES.index(new_mode)
        new_mode = GAME_MODES[new_mode]
        self.st.auto_join_mode = new_mode
        

    def _on_btn_start_browser_clicked(self):
        self.btn_start_browser.config(state=tk.DISABLED)
        self.bot_manager.start_browser()
        

    def _on_switch_hud_clicked(self):
        self.switch_overlay.switch_mid()
        if not self.st.enable_overlay:
            self.bot_manager.enable_overlay()
        else:
            self.bot_manager.disable_overlay()
            
            
    def _on_switch_autoplay_clicked(self):
        self.switch_autoplay.switch_mid()
        if self.st.enable_automation:
            self.bot_manager.disable_automation()
        else:
            self.bot_manager.enable_automation()
            

    def _on_switch_autojoin_clicked(self):
        self.switch_autojoin.switch_mid()
        if self.st.auto_join_game:
            self.bot_manager.disable_autojoin()
        else:
            self.bot_manager.enable_autojoin()
            

    def _format_quick_rc(self, level:int) -> str:
        if level <= 0:
            return self._quick_rc_options[0]
        if level >= 5:
            return self._quick_rc_options[-1]
        return str(level)

    def _on_quick_random_selected(self, _event):
        new_level = int(self.quick_random_var.get().split(' ')[0])
        self.st.ai_randomize_choice = new_level
        self.st.save_json()
        self.preset_var.set(self.st.lan().PRESETS[0])
        LOGGER.info("Quick-switched ai_randomize_choice to %d", new_level)

    def _on_preset_selected(self, _event):
        presets = self.st.lan().PRESETS
        sel = self.preset_var.get()
        if sel not in presets:
            return
        idx = presets.index(sel)
        if idx == 1:  # Manual Study
            self.st.enable_hud_indicators = True
            self.st.enable_coach_replay = True
            self.bot_manager.enable_overlay()
            self.bot_manager.disable_automation()
            self.bot_manager.disable_autojoin()
        elif idx == 2:  # Human Autoplay
            self.st.enable_hud_indicators = True
            self.st.enable_coach_replay = True
            self.st.ai_randomize_choice = 1
            self.st.auto_random_move = True
            self.st.auto_idle_move = True
            self.st.delay_random_lower = 0.5
            self.st.delay_random_upper = 1.3
            self.bot_manager.enable_overlay()
            self.bot_manager.enable_automation()
        elif idx == 3:  # Fast Pure AI
            self.st.ai_randomize_choice = 0
            self.st.auto_random_move = False
            self.st.auto_idle_move = False
            self.st.delay_random_lower = 0.2
            self.st.delay_random_upper = 0.6
            self.bot_manager.enable_automation()
        else:
            return
        self.quick_random_var.set(self._format_quick_rc(self.st.ai_randomize_choice))
        self.st.save_json()
        LOGGER.info("Applied mode preset: %s", sel)

    def _on_btn_replays_clicked(self):
        replay_dir = sub_folder(Folder.REPLAY)
        replay_dir.mkdir(parents=True, exist_ok=True)
        os.startfile(str(replay_dir))

    def _on_topmost_toggled(self):
        self._topmost_enabled = bool(self.topmost_var.get())
        self.attributes('-topmost', self._topmost_enabled)

    def _update_option_bars(self, options: list):
        """Render Top-3 horizontal probability bars and efficiency tags."""
        opts_key = tuple(
            (opt[0], round(float(opt[1]), 3), opt[2] if len(opt) > 2 else "")
            for opt in (options or [])[:3]
        )
        if opts_key == self._last_options_key:
            return
        self._last_options_key = opts_key

        for idx, (_row_f, lbl_name, bar_canvas, lbl_pct, lbl_eff) in enumerate(self._opt_rows):
            bar_canvas.delete("all")
            if idx < len(opts_key):
                tile_str, weight, eff_tag = opts_key[idx]
                lbl_name.configure(text=tile_str)
                pct_val = max(0.0, min(1.0, weight))
                bar_w = int(round(150 * pct_val))
                fill_color = "#2E7D32" if idx == 0 else "#42A5F5"
                if bar_w > 0:
                    bar_canvas.create_rectangle(0, 0, bar_w, 16, fill=fill_color, width=0)
                lbl_pct.configure(text=f"{weight*100:4.0f}%")
                lbl_eff.configure(text=f"[{eff_tag}]" if eff_tag else "")
            else:
                lbl_name.configure(text="")
                lbl_pct.configure(text="")
                lbl_eff.configure(text="")

    @staticmethod
    def _tile_color_tag(tile: str) -> str:
        if len(tile) >= 2:
            suit = tile[1]
            if suit == 'm':
                return "man"
            if suit == 'p':
                return "pin"
            if suit == 's':
                return "sou"
        return "honor"

    def _update_hand_display(self, gi: GameInfo | None):
        """Render color-coded hand tiles + highlighted drawn tile without flicker."""
        hand_key = (tuple(gi.my_tehai), gi.my_tsumohai) if (gi and gi.my_tehai) else None
        if hand_key == self._last_hand_key:
            return
        self._last_hand_key = hand_key

        self.text_gameinfo.configure(state=tk.NORMAL)
        self.text_gameinfo.delete("1.0", tk.END)
        if hand_key is not None:
            tehai, tsumohai = hand_key
            for t in tehai:
                glyph = MJAI_TILE_2_UNICODE.get(t, t)
                self.text_gameinfo.insert(tk.END, glyph, (self._tile_color_tag(t),))
            if tsumohai:
                self.text_gameinfo.insert(tk.END, "  + ", ("sep",))
                glyph = MJAI_TILE_2_UNICODE.get(tsumohai, tsumohai)
                self.text_gameinfo.insert(tk.END, glyph, (self._tile_color_tag(tsumohai), "tsumo"))
        self.text_gameinfo.configure(state=tk.DISABLED)

    def _on_btn_log_clicked(self):
        # LOGGER.debug('Open log')
        os.startfile(LogHelper.log_file_name)
        

    def _on_btn_settings_clicked(self):
        # open settings dialog (modal/blocking)
        settings_window = SettingsWindow(self, self.st)
        settings_window.transient(self)
        settings_window.grab_set()
        self.wait_window(settings_window)
        
        if settings_window.exit_save:
            self.quick_random_var.set(self._format_quick_rc(self.st.ai_randomize_choice))
            self.preset_var.set(self.st.lan().PRESETS[0])
            if settings_window.model_updated:
                self.bot_manager.set_bot_update()
            if settings_window.gui_need_reload:
                self.reload_gui()
            if getattr(settings_window, 'mitm_proxinject_updated', False):
                self.bot_manager.set_mitm_proxinject_update()
            if getattr(settings_window, 'updater_updated', False):
                self.updater.allow_upstream_update = getattr(self.st, 'allow_upstream_update', False)
                self.updater.check_update()
            

    def _on_btn_help_clicked(self):
        # open help dialog        
        help_win = HelpWindow(self, self.st, self.updater)
        help_win.transient(self)
        help_win.grab_set()
        
    
    def _on_exit(self):
        # Exit the app
        # pop up that confirm if the user really wants to quit
        if messagebox.askokcancel(self.st.lan().EXIT, self.st.lan().EIXT_CONFIRM, parent=self):
            try:
                LOGGER.info("Exiting GUI and program")
                self.status_bar.update_column(2, self.st.lan().EXIT + "ing...", self.icon_yellow)
                self.update_idletasks()
                self.st.save_json()
                self.bot_manager.stop(True)
            except: #pylint:disable=bare-except
                pass
            self.quit()
            
            
    def reload_gui(self):
        """ Clear UI compontes and rebuid widgets"""       
        for widget in self.winfo_children():
            widget.destroy()
        self._create_widgets()
        

    def _update_gui_info(self):
        """ Update GUI widgets status with latest info from bot manager"""
        try:
            self._update_gui_info_inner()
        except Exception as e:
            LOGGER.error("Error updating GUI: %s", e, exc_info=True)
        self.after(self.gui_update_delay, self._update_gui_info)
            
    def _update_gui_info_inner(self):
        """ Update GUI widgets status with latest info from bot manager"""
        # start browser button state
        if not self.bot_manager.browser.is_running():
            if self.bot_manager.get_game_client_type() == GameClientType.PROXY:
                self.btn_start_browser.config(state=tk.DISABLED)    # disable when proxy client running
            else:
                self.btn_start_browser.config(state=tk.NORMAL)
        else:
            self.btn_start_browser.config(state=tk.DISABLED)

        # help button
        if self.updater.update_status in (
            UpdateStatus.NEW_VERSION,
            UpdateStatus.DOWNLOADING,
            UpdateStatus.UNZIPPING,
            UpdateStatus.PREPARED
        ):
            self.toolbar.set_img(self.btn_help, 'help_update.png')
        else:
            self.toolbar.set_img(self.btn_help, 'help.png')
        
        # update switch states
        sw_list = [
            (self.switch_overlay, lambda: self.st.enable_overlay),
            (self.switch_autoplay, lambda: self.st.enable_automation),
            (self.switch_autojoin, lambda: self.st.auto_join_game)
        ]
        for sw, func in sw_list:
            if func():
                sw.switch_on()
            else:
                sw.switch_off()

        # Update guardrail status
        if hasattr(self, 'guardrail_var'):
            self.guardrail_var.set(self.bot_manager.automation.get_guardrail_status())

        # Update persistent tenpai + furiten + live wall banner
        gi:GameInfo = self.bot_manager.get_game_info()
        tenpai_line, is_furiten = format_persistent_tenpai_status(gi)
        wall_line = format_wall_status(gi)
        self.tenpai_var.set(tenpai_line)
        self.wall_var.set(wall_line)
        if is_furiten:
            banner_bg, banner_fg = "#FFEBEE", "#C62828"
        elif tenpai_line:
            banner_bg, banner_fg = "#E8F5E9", "#1B5E20"
        else:
            banner_bg, banner_fg = "#EEF3F8", "#37474F"
        self.tenpai_banner.configure(bg=banner_bg)
        self.lbl_tenpai.configure(bg=banner_bg, fg=banner_fg)
        wall_fg = "#E65100" if (gi and gi.tiles_left is not None and gi.tiles_left <= 16) else "#37474F"
        self.lbl_wall.configure(bg=banner_bg, fg=wall_fg)

        # Update AI guide card from Reaction (persists until next recommendation or round end)
        display_reaction = self.bot_manager.get_display_reaction()
        pending_reaction = self.bot_manager.get_pending_reaction()
        if display_reaction:
            ai_guide_str, options = build_annotated_guide(
                display_reaction, pending_reaction, gi, 3, self.st.lan()
            )
            self.ai_main_var.set(ai_guide_str)
            self._update_option_bars(options)
            self.coach_var.set(self.bot_manager.get_coach_status())
        elif not self.bot_manager.is_in_game() and self.bot_manager.get_last_review_summary():
            self.ai_main_var.set("")
            self._update_option_bars([])
            self.coach_var.set(self.bot_manager.get_last_review_summary())
        else:
            self.ai_main_var.set("")
            self._update_option_bars([])
            self.coach_var.set(self.bot_manager.get_coach_status())

        # update game info: color-coded tehai + tsumohai
        self._update_hand_display(gi)

        # bot/model info
        if self.bot_manager.is_bot_created():
            mode_strs = []
            for m in GameMode:
                if m in self.bot_manager.bot.supported_modes:
                    mode_strs.append('✔' + m.value)
                else:
                    mode_strs.append('✖' + m.value)
            mode_str = ' | '.join(mode_strs)
            text = f"{self.st.lan().MODEL}: {self.st.model_type} ({mode_str})"
            self.model_bar.update_column(0, text, self.icon_green)
            if self.bot_manager.is_game_syncing():
                self.model_bar.update_column(1, '⌛ ' + self.st.lan().SYNCING)
            elif self.bot_manager.is_bot_calculating():
                self.model_bar.update_column(1, '⌛ ' + self.st.lan().CALCULATING)
            else:
                self.model_bar.update_column(1, 'ℹ️' + self.bot_manager.bot.info_str)
        else:   # bot is not ready
            if self.bot_manager.is_loading_bot:
                text = self.st.lan().MODEL_LOADING
                icon = self.icon_yellow
            else:
                text = self.st.lan().MODEL_NOT_LOADED
                icon = self.icon_red
            self.model_bar.update_column(0, text, icon)
            self.model_bar.update_column(1, '')

        # Status bar
        # main thread
        fps_disp = min([999, self.bot_manager.fps_counter.fps])
        fps_str = f"({fps_disp:3.0f})"
        if self.bot_manager.is_running():       # main thread
            self.status_bar.update_column(0, self.st.lan().MAIN_THREAD + fps_str, self.icon_green)
        else:
            self.status_bar.update_column(0, self.st.lan().MAIN_THREAD + fps_str, self.icon_red)        

        # client/browser
        client_type = self.bot_manager.get_game_client_type()
        if client_type == GameClientType.PLAYWRIGHT:
            fps_disp = min(999, self.bot_manager.browser.fps_counter.fps)
            fps_str = f"({fps_disp:3.0f})"
            status_str = self.st.lan().BROWSER+fps_str
            if self.bot_manager.browser.is_running():
                icon = self.icon_green
            else:
                icon = self.icon_gray
        elif client_type == GameClientType.PROXY:
            status_str = self.st.lan().PROXY_CLIENT
            icon = self.icon_green
        else:
            status_str = self.st.lan().GAME_NOT_RUNNING
            icon = self.icon_ready
        self.status_bar.update_column(1, status_str, icon)
            
        # status (last col)
        status_str, icon = self._get_status_text_icon(gi)
        self.status_bar.update_column(2, status_str, icon)
        
        ### update overlay
        self.bot_manager.update_overlay()

    def _get_status_text_icon(self, gi:GameInfo) -> tuple[str, str]:
        # Get text and icon for status bar last column, based on bot running info
        # show info as : thread error > game error > game status
        bot_exception = self.bot_manager.main_thread_exception
        if bot_exception:
            return error_to_str(bot_exception, self.st.lan()), self.icon_red
        else:   # no exception in bot manager
            pass
        
        game_error:Exception = self.bot_manager.get_game_error()
        if game_error:
            return error_to_str(game_error, self.st.lan()), self.icon_red
        if self.bot_manager.is_browser_zoom_off():
            return self.st.lan().BROWSER_ZOOM_OFF, self.icon_red        
            
        if self.bot_manager.is_in_game():
            info_str = self.st.lan().GAME_RUNNING
            if self.bot_manager.is_game_syncing():
                info_str += " - " + self.st.lan().SYNCING
                return info_str, self.icon_green
            else:   # game in progress
                if gi and gi.bakaze:
                    info_str += ' '.join([
                        "", "-",
                        f"{self.st.lan().mjai2str(gi.bakaze)}",
                        f"{gi.kyoku} {self.st.lan().KYOKU}",
                        f"{gi.honba} {self.st.lan().HONBA}",
                    ])
                else:
                    info_str += " - " + self.st.lan().GAME_STARTING
                return info_str, self.icon_green
        else:
            state_dict = {
                UiState.MAIN_MENU: self.st.lan().MAIN_MENU,
                UiState.GAME_ENDING: self.st.lan().GAME_ENDING,
                UiState.NOT_RUNNING: self.st.lan().GAME_NOT_RUNNING,
            }
            info_str = self.st.lan().READY_FOR_GAME + " - " + state_dict.get(self.bot_manager.automation.ui_state, "")
            return info_str, self.icon_ready
