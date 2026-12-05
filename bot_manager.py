"""
This file contains the BotManager class, which manages the bot logic, game state, and automation
It also manages the browser and overlay display
The BotManager class is run in a separate thread, and provide interface methods for UI
"""
# pylint: disable=broad-exception-caught
import time
import queue
import threading

from game.browser import GameBrowser
from game.game_state import GameState
from game.automation import Automation, Positions, UiState, JOIN_GAME, END_GAME
import mitm
import proxinject
import liqi
from common.mj_helper import MjaiType, GameInfo, MJAI_TILE_2_UNICODE, ActionUnicode, MJAI_TILES_34, MJAI_AKA_DORAS
from common.mj_analyzer import analyze_discard, evaluate_defense, calc_tenpai_info
from common.log_helper import LOGGER
from common.settings import Settings
from common.lan_str import LanStr
from common import utils
from common.utils import FPSCounter
from bot import Bot, get_bot


_SENSITIVE_LOG_KEYS = frozenset({
    'accesstoken', 'access_token', 'token', 'secret', 'password',
    'randomkey', 'random_key', 'device_id', 'deviceid', 'session_id',
})


def redact_sensitive_data(obj):
    """Return a shallow-copied structure with sensitive auth/device fields masked for safe logging."""
    if isinstance(obj, dict):
        return {
            k: ('***' if str(k).lower() in _SENSITIVE_LOG_KEYS else redact_sensitive_data(v))
            for k, v in obj.items()
        }
    if isinstance(obj, list):
        return [redact_sensitive_data(v) for v in obj]
    return obj


METHODS_TO_IGNORE = [
    liqi.LiqiMethod.checkNetworkDelay,
    liqi.LiqiMethod.heartbeat,
    '.lq.Route.heartbeat',
    liqi.LiqiMethod.loginBeat,
    liqi.LiqiMethod.fetchAccountActivityData,
    liqi.LiqiMethod.fetchServerTime,
]

class BotManager:
    """ Bot logic manager"""
    def __init__(self, setting:Settings) -> None:
        self.st = setting
        self.game_state:GameState = None

        self.liqi_parser = liqi.LiqiProto()
        self.mitm_server:mitm.MitmController = mitm.MitmController()      # no domain restrictions for now
        self.proxy_injector = proxinject.ProxyInjector()
        self.browser = GameBrowser(self.st.browser_width, self.st.browser_height)
        self.automation = Automation(self.browser, self.st)
        self.bot:Bot = None

        self._thread:threading.Thread = None
        self._stop_event = threading.Event()
        self.fps_counter = FPSCounter()

        self.lobby_flow_id:str = None                   # websocket flow Id for lobby
        self.game_flow_id = None                        # websocket flow that corresponds to the game/match
       
        self.bot_need_update:bool = True                # set this True to update bot in main thread
        self.mitm_proxinject_need_update:bool = False    # set this True to update mitm and prox inject in main thread
        self.is_loading_bot:bool = False                # is bot being loaded
        self.main_thread_exception:Exception = None     # Exception that had stopped the main thread
        self.game_exception:Exception = None            # game run time error (but does not break main thread)
        self.last_review_summary:str = None             # post-game AI review summary from last finished match
        
        
    def start(self):
        """ Start bot manager thread"""
        self._thread = threading.Thread(
            target=self._run,
            name="BotThread",
            daemon=True
        )
        self._thread.start()
        
    
    def stop(self, join_thread:bool):
        """ Stop bot manager thread"""
        self._stop_event.set()
        if join_thread:
            self._thread.join()
            
        
    def is_running(self) -> bool:
        """ return True if bot manager thread is running"""
        if self._thread and self._thread.is_alive():
            return True
        else:
            return False
        
                
    def is_in_game(self) -> bool:
        """ return True if the bot is currently in a game """
        if self.game_state:
            return True
        else:
            return False
        
        
    def get_game_info(self) -> GameInfo:
        """ Get gameinfo derived from game_state. can be None"""
        if self.game_state is None:
            return None
        
        return self.game_state.get_game_info()
    
    
    def is_game_syncing(self) -> bool:
        """ is mjai syncing game messages (from disconnection) """
        if self.game_state:
            return self.game_state.is_ms_syncing
        
    
    def get_game_error(self) -> Exception:
        """ return game error msg if any, or none if not  
        These are errors that do not break the main thread, but main impact individual games
        e.g. game state error / ai bot error   
        """  
        return self.game_exception
    
    
    def get_game_client_type(self) -> utils.GameClientType:
        """ return the running game client type. return None if none is running"""
        if self.browser.is_running():
            return utils.GameClientType.PLAYWRIGHT
        elif self.lobby_flow_id or self.game_flow_id:
            return utils.GameClientType.PROXY
        else:
            return None        
        
    def start_browser(self):
        """ Start the browser thread, open browser window """
        ms_url = self.st.ms_url
        if self.mitm_server.is_running():
            self.mitm_server.wait_ready(timeout=3.0)
        proxy = self.mitm_server.proxy_str
        self.browser.start(ms_url, proxy, self.st.browser_width, self.st.browser_height, self.st.enable_chrome_ext)
    
    def is_browser_zoom_off(self):
        """ check browser zoom level, return true if zoomlevel is not 1"""
        if self.browser and self.browser.is_page_normal():
            zoom = self.browser.zoomlevel_check
            if zoom is not None:
                if abs(zoom - 1) > 0.001:
                    return True
        return False
        
    def set_mitm_proxinject_update(self):
        """ mark mitm proxy server and proxy injector for restart"""
        self.mitm_proxinject_need_update = True
        
        
    def set_bot_update(self):
        """ mark bot needs update"""
        self.bot_need_update = True
        
    
    def is_bot_created(self):
        """ return true if self.bot is not None"""
        return self.bot is not None
        

    def is_bot_calculating(self):
        """ return true if bot is calculating"""
        if self.game_state and self.game_state.is_bot_calculating:
            return True
        else:
            return False
        
        
    def get_pending_reaction(self) -> dict:
        """ returns the pending mjai output reaction (which hasn't been acted on)"""
        if self.game_state:
            reaction = self.game_state.get_pending_reaction()                      
            return reaction
        else:   # None
            return None

    def get_display_reaction(self) -> dict | None:
        """Return latest reaction for HUD/GUI display (persists until next recommendation or round end)."""
        if self.game_state:
            return self.game_state.get_display_reaction()
        return None

    def get_coach_status(self) -> str:
        """Return live AI agreement rate and blunder alert string, or empty string."""
        if not getattr(self.st, 'enable_coach_replay', True):
            return ""
        if self.game_state and self.game_state.coach:
            return self.game_state.get_coach_status_line()
        return ""

    def get_last_review_summary(self) -> str | None:
        """Return post-game review summary from the last completed match."""
        if not getattr(self.st, 'enable_coach_replay', True):
            return None
        return self.last_review_summary
        
    
    def enable_overlay(self):
        """ Start the overlay thread"""
        LOGGER.debug("Bot Manager enabling overlay")
        self.st.enable_overlay = True
        
            
    def disable_overlay(self):
        """ disable browser overlay"""
        LOGGER.debug("Bot Manager disabling overlay")
        self.st.enable_overlay = False
        
    
    def update_overlay(self):
        """ update the overlay if conditions are met"""
        if self._update_overlay_conditions_met():
            self._update_overlay_guide()
            self._update_overlay_botleft()
            
        
    def enable_automation(self):
        """ enable automation"""
        LOGGER.debug("Bot Manager enabling automation")
        self.st.enable_automation = True
        self.automation.automate_idle_mouse_move(1.0)
        self.automation.decide_lobby_action()
        
        
    def disable_automation(self):
        """ disable automation"""
        LOGGER.debug("Bot Manager disabling automation")
        self.st.enable_automation = False
        self.automation.stop_previous()
        
        
    def enable_autojoin(self):
        """ enable autojoin"""
        LOGGER.debug("Enabling Auto Join")
        self.st.auto_join_game = True
        self.automation.reset_auto_join_session()
        
        
    def disable_autojoin(self):
        """ disable autojoin"""
        LOGGER.debug("Disabling Auto Join")
        self.st.auto_join_game = False
        self.automation.auto_rest_until = 0.0
        self.automation.auto_guardrail_reason = ""
        # stop any lobby tasks
        if self.automation.is_running_execution():
            name, _d = self.automation.running_task_info()
            if name in (JOIN_GAME, END_GAME):
                self.automation.stop_previous()
        
    def _create_bot(self):
        """ create Bot object based on settings"""
        try:            
            self.is_loading_bot = True
            if self.bot is not None:
                self.bot.close()
                self.bot = None
            self.bot = get_bot(self.st)
            self.game_exception = None
            LOGGER.info("Created bot: %s. Supported Modes: %s", self.bot.name, self.bot.supported_modes)
        except Exception as e:
            LOGGER.warning("Failed to create bot: %s", e, exc_info=True)
            self.bot = None
            self.game_exception = e
        finally:
            self.is_loading_bot = False
        
    def _create_mitm_and_proxinject(self):
        # create mitm and proxinject threads
        # enable proxyinject requires socks5, which disables upstream proxy
        if self.st.enable_proxinject:
            mode = mitm.SOCKS5
            LOGGER.debug("Enabling proxyinject requires socks5, and it disables upstream proxy")
        else:
            mode = mitm.HTTP

        self.mitm_server.start(self.st.mitm_port, mode, self.st.upstream_proxy)
        res = self.mitm_server.install_mitm_cert()
        if not res:
            self.main_thread_exception = utils.MitmCertNotInstalled(self.mitm_server.cert_file)
        
        if self.st.enable_proxinject:
            self.proxy_injector.start(self.st.inject_process_name, "127.0.0.1", self.st.mitm_port)
        

    def _run(self):
        """ Keep running the main loop (blocking)"""
        try:
            self._create_mitm_and_proxinject()
            if self.st.auto_launch_browser:
                self.start_browser()

            while self._stop_event.is_set() is False:   # thread main loop
                # keep processing majsoul game messages forwarded from mitm server
                self.fps_counter.frame()
                self._loop_pre_msg()
                try:                    
                    msg = self.mitm_server.get_message(block=True, timeout=0.05)
                    self._process_msg(msg)                                  
                except queue.Empty:
                    pass
                except Exception as e:
                    LOGGER.error("Error processing msg: %s",e, exc_info=True)
                    self.game_exception = e                    
                self._loop_post_msg()
                                    
            # loop ended, clean up before exit
            self.automation.shutdown()
            if self.bot is not None:
                LOGGER.info("Closing bot")
                self.bot.close()
                self.bot = None
            LOGGER.info("Shutting down browser")
            self.browser.stop(True)                
            LOGGER.info("Shutting down MITM")
            self.mitm_server.stop()
            if self.proxy_injector.is_running():
                LOGGER.info("Shutting down proxy injector")
                self.proxy_injector.stop(True)
            LOGGER.info("Bot manager thread ending.")         
            
        except Exception as e:
            self.main_thread_exception = e
            LOGGER.error("Bot Manager Thread Exception: %s", e, exc_info=True)
            
    
    def _loop_pre_msg(self):
        """ things to do every loop before processing msg"""
        #  update bot if needed
        if self.bot_need_update and self.is_in_game() is False:
            self._create_bot()
            self.bot_need_update = False
            
        # update mitm if needed: when no one is using mitm
        if self.mitm_proxinject_need_update:
            if not (self.browser.is_running()):
                LOGGER.debug("Updating mitm and proxy injector")
                self.proxy_injector.stop(True)
                self.mitm_server.stop()
                self._create_mitm_and_proxinject()
                self.mitm_proxinject_need_update = False
        
                
    def _loop_post_msg(self):
        # things to do in every loop after processing msg
        # check mitm
        if self.mitm_server.is_running() is False:
            self.game_exception = utils.MITMException("MITM server stopped")
        else:   # clear exception
            if isinstance(self.game_exception, utils.MITMException):
                self.game_exception = None
                
        # check overlay & virtual cursor visualization
        if self.browser and self.browser.is_page_normal():
            if self.st.enable_overlay:
                if self.browser.is_overlay_working() is False:
                    LOGGER.debug("Bot manager attempting turning on browser overlay")
                    self.browser.start_overlay()
                    # self._update_overlay_guide()
            else:
                if self.browser.is_overlay_working():
                    LOGGER.debug("Bot manager turning off browser overlay")
                    self.browser.stop_overlay()

            if getattr(self.st, 'enable_cursor_overlay', True):
                if not self.browser.is_cursor_overlay_working():
                    self.browser.start_cursor_overlay()
            else:
                if self.browser.is_cursor_overlay_working():
                    self.browser.stop_cursor_overlay()
        
        self.automation.automate_retry_pending(self.game_state)            # retry failed automation
        
        if not self.game_exception:     # skip on game error
            self.automation.decide_lobby_action()
            
        
    def _process_msg(self, msg:mitm.WSMessage):
        """ process websocket message from mitm server"""
        
        if msg.type == mitm.WsType.START:
            LOGGER.debug("Websocket Flow started: %s", msg.flow_id)
            
        elif msg.type == mitm.WsType.END:
            LOGGER.debug("Websocket Flow ended: %s", msg.flow_id)
            if msg.flow_id == self.game_flow_id:
                LOGGER.info("Game flow ended. processing end game")
                self._process_end_game()
                self.game_flow_id = None
            if msg.flow_id == self.lobby_flow_id:
                # lobby flow ended
                LOGGER.info("Lobby flow ended.")
                self.lobby_flow_id = None
                self.automation.on_exit_lobby()
                
        elif msg.type == mitm.WsType.MESSAGE:
            # process ws message
            try:
                liqimsg = self.liqi_parser.parse(msg.content)
            except Exception as e:
                LOGGER.warning("Failed to parse liqi msg: %s\nError: %s", msg.content, e)
                return
            liqi_id = liqimsg.get("id")
            liqi_type = liqimsg.get('type')
            liqi_method = liqimsg.get('method')
            # liqi_data = liqimsg['data']
            # liqi_datalen = len(liqimsg['data'])
            
            if liqi_method in METHODS_TO_IGNORE:
                ...
            
            elif (liqi_type, liqi_method) == (liqi.MsgType.RES, liqi.LiqiMethod.oauth2Login):
                # lobby login msg (redact sensitive tokens from log)
                acct_id = liqimsg.get("data", {}).get("accountId")
                if self.lobby_flow_id is not None and self.lobby_flow_id != msg.flow_id:
                    LOGGER.info(
                        "Replacing stale lobby flow %s with new login flow %s (accountId=%s)",
                        self.lobby_flow_id, msg.flow_id, acct_id,
                    )
                else:
                    LOGGER.info("Lobby login done. accountId=%s, lobby flow ID = %s", acct_id, msg.flow_id)
                self.lobby_flow_id = msg.flow_id
                self.automation.on_lobby_login(liqimsg)
            
            elif (liqi_type, liqi_method) == (liqi.MsgType.REQ, liqi.LiqiMethod.authGame):
                # Game Start request msg: found game flow, initialize game state
                if self.game_flow_id is None:
                    LOGGER.info("authGame msg: %s", redact_sensitive_data(liqimsg))
                    LOGGER.info("Game Started. Game Flow ID=%s", msg.flow_id)
                    self.game_flow_id = msg.flow_id
                    self.game_state = GameState(
                        self.bot,
                        enable_coach_replay=getattr(self.st, 'enable_coach_replay', True),
                    )    # create game state with bot
                    self.game_state.input(liqimsg)      # authGame -> mjai:start_game, no reaction
                    self.game_exception = None
                    self.automation.on_enter_game()
                else:
                    LOGGER.warning("Game flow %s already started. ignoring new game flow %s", self.game_flow_id, msg.flow_id)
                
            elif msg.flow_id == self.game_flow_id:
                # Game Flow Message (in-Game message)
                # Feed msg to game_state for processing with AI bot
                LOGGER.debug('Game msg: %s', str(liqimsg))
                reaction = self.game_state.input(liqimsg)
                if reaction:
                    self._do_automation(reaction)
                else:
                    self._process_idle_automation(liqimsg)
                # if self.game_state.is_game_ended:
                #     self._process_end_game()
            
            elif msg.flow_id == self.lobby_flow_id:
                LOGGER.debug(
                    'Lobby msg(suppressed): id=%s, type=%s, method=%s, len=%d',
                    liqi_id, liqi_type, liqi_method, len(str(liqimsg)))

            else:
                LOGGER.debug('Other msg (ignored): %s', redact_sensitive_data(liqimsg))
                
    def _process_idle_automation(self, liqimsg:dict):
        """ do some idle action based on liqi msg"""
        liqi_method = liqimsg['method']
        if liqi_method == liqi.LiqiMethod.NotifyGameBroadcast:  # reply to emoji
        # {'id': -1, 'type': <MsgType.Notify: 1>, 'method': '.lq.NotifyGameBroadcast',
        # 'data': {'seat': 2, 'content': '{"emo":7}'}}
            if liqimsg["data"]["seat"] != self.game_state.seat: # not self
                self.automation.automate_send_emoji()
        else:           # move mouse around randomly
            self.automation.automate_idle_mouse_move(0.05)
        
    def _process_end_game(self):
        # End game processes
        # self.game_flow_id = None
        if self.game_state and self.game_state.coach:
            if getattr(self.st, 'enable_coach_replay', True) and self.game_state.coach.last_saved_paths is None:
                try:
                    self.game_state.coach.save_replay_and_review(
                        self.game_state.game_mode, self.game_state.seat
                    )
                except Exception as e:
                    LOGGER.warning("Failed to save replay on end game: %s", e)
            self.last_review_summary = (
                self.game_state.coach.last_review_summary
                or self.game_state.coach.build_review_summary()
            )
        if self.game_state and self.game_state.is_game_ended:
            self.automation.record_match_result(
                self.game_state.last_game_rank,
                self.game_state.last_game_player_count,
            )
        self.game_state = None
        if self.browser:    # fix for corner case
            self.browser.overlay_clear_guidance()
            self.browser.overlay_clear_indicators()
        self.game_exception = None
        self.automation.on_end_game()
            
    
    def _update_overlay_conditions_met(self) -> bool:
        if not self.st.enable_overlay:
            return False
        if self.browser is None:
            return False
        if self.browser.is_page_normal() is False:
            return False
        return True
    
        
    def _update_overlay_guide(self):
        # Update overlay guide (persists until next recommendation or round end)
        # and hand tile probability/defense indicators
        display_reaction = self.get_display_reaction()
        pending_reaction = self.get_pending_reaction()
        gi = self.get_game_info()

        if display_reaction:
            guide, options = build_annotated_guide(
                display_reaction, pending_reaction, gi, 3, self.st.lan()
            )
            self.browser.overlay_update_guidance(guide, self.st.lan().OPTIONS_TITLE, options)
        else:
            self.browser.overlay_clear_guidance()

        if getattr(self.st, 'enable_hud_indicators', True) and gi and gi.my_tehai and (pending_reaction or gi.riichi_safe_sets):
            indicators = build_hand_indicators(
                pending_reaction, gi, self.automation.to_client_coords, self.automation.scaler
            )
            if indicators:
                self.browser.overlay_update_indicators(indicators)
            else:
                self.browser.overlay_clear_indicators()
        else:
            self.browser.overlay_clear_indicators()
            
        
    def _update_overlay_botleft(self):
        # update overlay bottom left text        
        # maj copilot
        text = '😸' + self.st.lan().APP_TITLE

        # Model
        model_text = '🤖'
        if self.is_bot_created():
            model_text += self.st.lan().MODEL + ": " + self.st.model_type
        else:
            model_text += self.st.lan().MODEL_NOT_LOADED
        
        # autoplay
        if self.st.enable_automation:
            autoplay_text = '✅' + self.st.lan().AUTOPLAY + ': ' + self.st.lan().ON
        else:
            autoplay_text = '⬛' + self.st.lan().AUTOPLAY + ': ' + self.st.lan().OFF
        if self.automation.is_running_execution():
            autoplay_text += "🖱️⏳"

        # line 4
        if self.main_thread_exception:
            line = '❌' + self.st.lan().MAIN_THREAD_ERROR
        elif self.game_exception:
            line = '❌' + self.st.lan().GAME_ERROR
        elif self.is_browser_zoom_off():
            line = '❌' + self.st.lan().CHECK_ZOOM
        elif self.is_game_syncing():
            line = '⏳'+ self.st.lan().SYNCING
        elif self.is_bot_calculating():
            line = '⏳'+ self.st.lan().CALCULATING
        elif self.is_in_game():
            line = '▶️' + self.st.lan().GAME_RUNNING
        else:
            line = '🟢' + self.st.lan().READY_FOR_GAME            
        
        lines = [text, model_text, autoplay_text, line]
        gi = self.get_game_info()
        wall_line = format_wall_status(gi)
        if wall_line:
            lines.append(wall_line)
        tenpai_line, _is_furiten = format_persistent_tenpai_status(gi)
        if tenpai_line:
            lines.append(tenpai_line)
        guardrail_line = self.automation.get_guardrail_status()
        if guardrail_line:
            lines.append(guardrail_line)
        coach_line = self.get_coach_status()
        if coach_line:
            lines.append(coach_line)
        self.browser.overlay_update_botleft('\n'.join(lines))

    
    def _do_automation(self, reaction:dict):
        # auto play given mjai reaction        
        if not reaction:    # no reaction given
            return False
        
        try:
            self.automation.automate_action(reaction, self.game_state)
        except Exception as e:
            LOGGER.error("Failed to automate action for %s: %s", reaction['type'], e, exc_info=True)


def mjai_reaction_2_guide(reaction:dict, max_options:int=3, lan_str:LanStr=LanStr()) -> tuple[str, list]:
    """ Convert mjai reaction message to language specific AI guide 
    params:
        reaction(dict): reaction (output) message from mjai bot
        max_options(int): number of options to display. 0 to display no options
        lan_str(LanString): language specific string constants
        
    return:
        (action_str, options): action_str is the recommended action
        options is a list of options (str, float), each option being a tuple of tile str and a percentage number 
        
        sample output for Chinese:
        ("立直,切[西]", [("[西]", 0.9111111), ("立直", 0.077777), ("[一索]", 0.0055555)])        
        """
                
    if reaction is None:
        raise ValueError("Input reaction is None")
    re_type = reaction['type']
    
    def get_tile_str(mjai_tile:str):    # unicode + language specific name
        return MJAI_TILE_2_UNICODE[mjai_tile] + lan_str.mjai2str(mjai_tile)
    pai = reaction.get('pai', None)
    if pai:
        tile_str =  get_tile_str(pai)
    
    if re_type == MjaiType.DAHAI:
        action_str = f"{lan_str.DISCARD}{tile_str}"
    elif re_type == MjaiType.NONE:
        action_str = ActionUnicode.PASS + lan_str.PASS
    elif re_type == MjaiType.PON:
        action_str = f"{ActionUnicode.PON}{lan_str.PON}{tile_str}"
    elif re_type == MjaiType.CHI:
        comsumed = reaction['consumed']
        comsumed_strs = [f"{get_tile_str(x)}" for x in comsumed]
        action_str = f"{ActionUnicode.CHI}{lan_str.CHI}{tile_str}({''.join(comsumed_strs)})"         
    elif re_type == MjaiType.KAKAN:
        action_str = f"{ActionUnicode.KAN}{lan_str.KAN}{tile_str}({lan_str.KAKAN})"
    elif re_type == MjaiType.DAIMINKAN:
        action_str = f"{ActionUnicode.KAN}{lan_str.KAN}{tile_str}({lan_str.DAIMINKAN})"
    elif re_type == MjaiType.ANKAN:
        tile_str = get_tile_str(reaction['consumed'][1])
        action_str = f"{ActionUnicode.KAN}{lan_str.KAN}{tile_str}({lan_str.ANKAN})"
    elif re_type == MjaiType.REACH: # attach reach dahai options
        reach_dahai_reaction = reaction['reach_dahai']
        dahai_action_str, _dahai_options = mjai_reaction_2_guide(reach_dahai_reaction, 0, lan_str)
        action_str = f"{ActionUnicode.REACH}{lan_str.RIICHI}," + dahai_action_str
    elif re_type == MjaiType.HORA:
        if reaction['actor'] == reaction['target']:
            action_str = f"{ActionUnicode.AGARI}{lan_str.AGARI}({lan_str.TSUMO})"
        else:
            action_str = f"{ActionUnicode.AGARI}{lan_str.AGARI}({lan_str.RON})"
    elif re_type == MjaiType.RYUKYOKU:
        action_str = f"{ActionUnicode.RYUKYOKU}{lan_str.RYUKYOKU}"
    elif re_type == MjaiType.NUKIDORA:
        action_str = f"{lan_str.NUKIDORA}{MJAI_TILE_2_UNICODE['N']}"
    else:
        action_str = lan_str.mjai2str(re_type)
    
    options = []
    if max_options > 0 and 'meta_options' in reaction:
        # process options. display top options with their weights
        meta_options = reaction['meta_options'][:max_options]
        if meta_options:
            for (code, q) in meta_options:      # code is in MJAI_MASK_LIST                
                if code in MJAI_TILES_34 or code in MJAI_AKA_DORAS:
                    # if it is a tile
                    name_str = get_tile_str(code)
                elif code == MjaiType.NUKIDORA:
                    name_str = lan_str.mjai2str(code) + MJAI_TILE_2_UNICODE['N']
                else:
                    name_str = lan_str.mjai2str(code)                
                options.append((name_str, q))
        
    return (action_str, options)


def _format_tenpai_waits(ukeire_tiles: list[tuple[str, int]], max_waits: int = 5) -> str:
    """Format waiting tiles and remaining counts for tenpai display."""
    if not ukeire_tiles:
        return "枯"
    shown = ukeire_tiles[:max_waits]
    parts = [f"{MJAI_TILE_2_UNICODE.get(t, '')}{t}({cnt})" for t, cnt in shown]
    if len(ukeire_tiles) > max_waits:
        parts.append("…")
    return " ".join(parts)


def format_efficiency_hint(reaction: dict | None, gi: GameInfo | None) -> str:
    """Format shanten, ukeire, and tenpai wait details for a recommended discard."""
    if not reaction or not gi or not gi.my_tehai:
        return ""
    target_pai = None
    re_type = reaction.get('type')
    if re_type == MjaiType.DAHAI:
        target_pai = reaction.get('pai')
    elif re_type == MjaiType.REACH and 'reach_dahai' in reaction:
        target_pai = reaction['reach_dahai'].get('pai')
    if not target_pai:
        return ""

    full_hand = [t for t in gi.my_tehai if t != '?']
    if gi.my_tsumohai and gi.my_tsumohai != '?':
        full_hand.append(gi.my_tsumohai)
    is_3p = getattr(gi, 'is_3p', False)
    eff = analyze_discard(full_hand, target_pai, gi.visible_counts, is_3p=is_3p)
    if not eff:
        return ""
    shanten = eff['shanten']
    if shanten < 0:
        return "[和牌]"
    if shanten == 0:
        waits_str = _format_tenpai_waits(eff['ukeire_tiles'], max_waits=5)
        return f"[听牌 {waits_str} 进张{eff['ukeire_total']}枚]"
    return f"[{shanten}向听 进张{eff['ukeire_total']}枚]"


def annotate_options_efficiency(
    reaction: dict | None,
    options: list[tuple[str, float]],
    gi: GameInfo | None,
) -> list[tuple[str, float, str]]:
    """Attach per-option shanten / ukeire / tenpai comparison tags to Top-N options."""
    if not options:
        return []
    if not reaction or not gi or not gi.my_tehai:
        return [(name, prob, "") for name, prob in options]

    meta_options = reaction.get('meta_options') or []
    full_hand = [t for t in gi.my_tehai if t != '?']
    if gi.my_tsumohai and gi.my_tsumohai != '?':
        full_hand.append(gi.my_tsumohai)
    is_3p = getattr(gi, 'is_3p', False)

    annotated: list[tuple[str, float, str]] = []
    for idx, (name_str, prob) in enumerate(options):
        eff_tag = ""
        if idx < len(meta_options):
            code = meta_options[idx][0]
            if code in MJAI_TILES_34 or code in MJAI_AKA_DORAS:
                eff = analyze_discard(full_hand, code, gi.visible_counts, is_3p=is_3p)
                if eff:
                    sh = eff['shanten']
                    if sh < 0:
                        eff_tag = "和牌"
                    elif sh == 0:
                        waits_str = _format_tenpai_waits(eff['ukeire_tiles'], max_waits=3)
                        eff_tag = f"听 {waits_str} 共{eff['ukeire_total']}枚"
                    else:
                        eff_tag = f"{sh}向 {eff['ukeire_total']}枚"
        annotated.append((name_str, prob, eff_tag))
    return annotated


_GUIDE_CACHE: dict[tuple, tuple[str, list]] = {}
_GUIDE_CACHE_MAX = 32


def _reaction_cache_token(reaction: dict | None, max_options: int) -> tuple | None:
    if reaction is None:
        return None
    reach_pai = reaction.get('reach_dahai', {}).get('pai') if isinstance(reaction.get('reach_dahai'), dict) else None
    meta = tuple((k, round(float(v), 4)) for k, v in (reaction.get('meta_options') or [])[:max_options])
    consumed = tuple(reaction.get('consumed') or ())
    return (
        reaction.get('type'),
        reaction.get('pai'),
        reaction.get('actor'),
        reaction.get('target'),
        consumed,
        reach_pai,
        meta,
    )


def build_annotated_guide(
    display_reaction: dict,
    pending_reaction: dict | None,
    gi: GameInfo | None,
    max_options: int = 3,
    lan_str: LanStr = LanStr(),
) -> tuple[str, list]:
    """Build (guide_str, annotated_options) with caching across 50ms GUI/HUD polls."""
    cache_key = (
        _reaction_cache_token(display_reaction, max_options),
        _reaction_cache_token(pending_reaction, max_options),
        tuple(gi.my_tehai) if gi and gi.my_tehai else None,
        gi.my_tsumohai if gi else None,
        tuple(gi.visible_counts) if gi else None,
        getattr(gi, 'is_3p', False) if gi else False,
        max_options,
        type(lan_str),
    )
    cached = _GUIDE_CACHE.get(cache_key)
    if cached is not None:
        return cached

    guide, options = mjai_reaction_2_guide(display_reaction, max_options, lan_str)
    if pending_reaction and gi and gi.my_tehai:
        full_hand = [t for t in gi.my_tehai if t != '?']
        if gi.my_tsumohai and gi.my_tsumohai != '?':
            full_hand.append(gi.my_tsumohai)
        is_3p = getattr(gi, 'is_3p', False)
        per_tile_eff: dict[str, dict | None] = {}

        def _get_eff(tile: str) -> dict | None:
            if tile not in per_tile_eff:
                per_tile_eff[tile] = analyze_discard(full_hand, tile, gi.visible_counts, is_3p=is_3p)
            return per_tile_eff[tile]

        # Header efficiency hint for recommended discard
        target_pai = None
        re_type = pending_reaction.get('type')
        if re_type == MjaiType.DAHAI:
            target_pai = pending_reaction.get('pai')
        elif re_type == MjaiType.REACH and 'reach_dahai' in pending_reaction:
            target_pai = pending_reaction['reach_dahai'].get('pai')
        if target_pai:
            eff = _get_eff(target_pai)
            if eff:
                shanten = eff['shanten']
                if shanten < 0:
                    eff_str = "[和牌]"
                elif shanten == 0:
                    waits_str = _format_tenpai_waits(eff['ukeire_tiles'], max_waits=5)
                    eff_str = f"[听牌 {waits_str} 进张{eff['ukeire_total']}枚]"
                else:
                    eff_str = f"[{shanten}向听 进张{eff['ukeire_total']}枚]"
                guide = f"{guide}  {eff_str}"

        # Per-option efficiency tags (reusing cached discard analysis)
        meta_options = pending_reaction.get('meta_options') or []
        annotated: list[tuple[str, float, str]] = []
        for idx, (name_str, prob) in enumerate(options):
            eff_tag = ""
            if idx < len(meta_options):
                code = meta_options[idx][0]
                if code in MJAI_TILES_34 or code in MJAI_AKA_DORAS:
                    eff = _get_eff(code)
                    if eff:
                        sh = eff['shanten']
                        if sh < 0:
                            eff_tag = "和牌"
                        elif sh == 0:
                            waits_str = _format_tenpai_waits(eff['ukeire_tiles'], max_waits=3)
                            eff_tag = f"听 {waits_str} 共{eff['ukeire_total']}枚"
                        else:
                            eff_tag = f"{sh}向 {eff['ukeire_total']}枚"
            annotated.append((name_str, prob, eff_tag))
        options = annotated

    result = (guide, options)
    if len(_GUIDE_CACHE) >= _GUIDE_CACHE_MAX:
        _GUIDE_CACHE.clear()
    _GUIDE_CACHE[cache_key] = result
    return result


_TENPAI_CACHE: dict[tuple, tuple[str, bool]] = {}
_TENPAI_CACHE_MAX = 64


def format_wall_status(gi: GameInfo | None) -> str:
    """Format live wall remaining count string, highlighting late-round endgame."""
    if not gi or gi.tiles_left is None:
        return ""
    if gi.tiles_left <= 16:
        return f"🧱 终盘余牌: {gi.tiles_left}枚"
    return f"🧱 余牌: {gi.tiles_left}枚"


def format_persistent_tenpai_status(gi: GameInfo | None, max_waits: int = 7) -> tuple[str, bool]:
    """Return persistent (tenpai_line, is_furiten) whenever current resting hand is tenpai.

    Stays visible across opponents' turns and after riichi, updating live as visible counts change.
    """
    if not gi or not gi.my_tehai:
        return "", False
    tehai = [t for t in gi.my_tehai if t != '?']
    if not tehai or len(tehai) % 3 != 1:
        return "", False

    vis_tuple = tuple(gi.visible_counts) if gi.visible_counts else ()
    furiten_set = frozenset(getattr(gi, 'furiten_tiles', ()) or ())
    is_3p = getattr(gi, 'is_3p', False)
    cache_key = (tuple(tehai), vis_tuple, furiten_set, is_3p, max_waits)
    cached = _TENPAI_CACHE.get(cache_key)
    if cached is not None:
        return cached

    info = calc_tenpai_info(
        tehai,
        gi.visible_counts if gi.visible_counts else None,
        furiten_tiles=set(furiten_set),
        is_3p=is_3p,
    )
    if not info or not info['waits']:
        result = ("", False)
    else:
        waits = info['waits']
        shown = waits[:max_waits]
        parts = [f"{MJAI_TILE_2_UNICODE.get(t, '')}{t}({cnt})" for t, cnt in shown]
        if len(waits) > max_waits:
            parts.append("…")
        waits_str = " ".join(parts)
        furiten_tag = " | ⚠振听" if info['is_furiten'] else ""
        line = f"🀄 听牌: {waits_str} 共{info['total_rem']}枚{furiten_tag}"
        result = (line, bool(info['is_furiten']))

    if len(_TENPAI_CACHE) >= _TENPAI_CACHE_MAX:
        _TENPAI_CACHE.clear()
    _TENPAI_CACHE[cache_key] = result
    return result


def build_hand_indicators(
    reaction: dict | None,
    gi: GameInfo,
    to_client_coords,
    scaler: float,
) -> list[dict]:
    """Build per-tile overlay indicator dicts (probability bar, best highlight, defense badge)."""
    if not gi or not gi.my_tehai:
        return []

    prob_map: dict[str, float] = {}
    best_pai: str | None = None
    if reaction:
        meta_options = reaction.get('meta_options') or []
        for code, q in meta_options:
            if code in MJAI_TILES_34 or code in MJAI_AKA_DORAS:
                prob_map[code] = float(q)
        re_type = reaction.get('type')
        if re_type == MjaiType.DAHAI:
            best_pai = reaction.get('pai')
        elif re_type == MjaiType.REACH and 'reach_dahai' in reaction:
            best_pai = reaction['reach_dahai'].get('pai')
            # For reach, use reach_dahai meta_options if available
            rd_meta = reaction['reach_dahai'].get('meta_options') or []
            for code, q in rd_meta:
                if code in MJAI_TILES_34 or code in MJAI_AKA_DORAS:
                    prob_map[code] = float(q)

    full_hand = [t for t in gi.my_tehai if t != '?']
    if gi.my_tsumohai and gi.my_tsumohai != '?':
        full_hand.append(gi.my_tsumohai)

    is_3p = getattr(gi, 'is_3p', False)
    defense_map = evaluate_defense(full_hand, gi.riichi_safe_sets, gi.visible_counts, is_3p=is_3p) if gi.riichi_safe_sets else {}

    tile_w = 0.78 * scaler
    tile_h = 1.15 * scaler
    indicators: list[dict] = []

    # Hand tiles (sorted tehai)
    valid_tehai = [t for t in gi.my_tehai if t != '?']
    for idx, tile in enumerate(valid_tehai):
        if idx >= len(Positions.TEHAI_X):
            break
        cx, cy = to_client_coords(Positions.TEHAI_X[idx], Positions.TEHAI_Y)
        prob = prob_map.get(tile, 0.0)
        is_best = (best_pai == tile)
        badge_level, badge = defense_map.get(tile, (None, None))
        if prob >= 0.01 or is_best or badge:
            indicators.append({
                'tile': tile,
                'x': round(cx, 1),
                'y': round(cy, 1),
                'tile_w': round(tile_w, 1),
                'tile_h': round(tile_h, 1),
                'prob': round(prob, 4),
                'is_best': is_best,
                'badge': badge,
                'badge_level': badge_level,
            })

    # Drawn tile (tsumohai)
    if gi.my_tsumohai and gi.my_tsumohai != '?' and len(valid_tehai) < len(Positions.TEHAI_X):
        tsumo_x = Positions.TEHAI_X[len(valid_tehai)]
        if not (gi.is_first_round and gi.jikaze == 'E'):
            tsumo_x += Positions.TRUMO_SPACE
        cx, cy = to_client_coords(tsumo_x, Positions.TEHAI_Y)
        prob = prob_map.get(gi.my_tsumohai, 0.0)
        is_best = (best_pai == gi.my_tsumohai)
        badge_level, badge = defense_map.get(gi.my_tsumohai, (None, None))
        if prob >= 0.01 or is_best or badge:
            indicators.append({
                'tile': gi.my_tsumohai,
                'x': round(cx, 1),
                'y': round(cy, 1),
                'tile_w': round(tile_w, 1),
                'tile_h': round(tile_h, 1),
                'prob': round(prob, 4),
                'is_best': is_best,
                'badge': badge,
                'badge_level': badge_level,
            })

    return indicators
