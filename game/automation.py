""" Game automation classes and algorithm"""
# Design: generate action steps based on mjai action (Automation)
# action steps are individual steps like delay, mouse click, etc. (ActionStep and derivatives)
# Screen positions are in 16x9 resolution, and are translated to client resolution in execution
# Then execute the steps in thread (AutomationTask). It calls the executor (browser for now) to carry out the actions.
# for in-game actions, verify on every ActionStep if the action has expired, and cancel execution if needed
# for example, Majsoul before you finish "Chi", another player may "Pon"/"Ron"/..., which cancels your "Chi" action

from dataclasses import dataclass, field
import math
import time
import random
import threading
from typing import Callable, Iterable, Iterator

from common.mj_helper import MjaiType, MSType, MJAI_TILES_19, MJAI_TILES_28, MJAI_TILES_SORTED
from common.mj_helper import sort_mjai_tiles, cvt_ms2mjai
from common.log_helper import LOGGER
from common.settings import Settings
from common.utils import UiState, GAME_MODES

from .img_proc import ImgTemp, ScreenState, GameVisual
from .browser import GameBrowser
from .cursor import (
    CursorPhase,
    CursorProfile,
    IdleCursorActor,
    Pt,
    estimate_approach_ms,
    gaussian_jitter,
    sample_hold_ms,
    sample_hover_ms,
    sample_right_skewed_ms,
)
from .game_state import GameInfo, GameState


class Positions:
    """ Screen coordinates constants. in 16 x 9 resolution"""
    TEHAI_X = [
        2.23125,    3.021875,   3.8125,     4.603125,   5.39375,    6.184375,   6.975,
        7.765625,   8.55625,    9.346875,   10.1375,    10.928125,  11.71875,   12.509375]
    TEHAI_Y = 8.3625
    TRUMO_SPACE = 0.246875
    BUTTONS:list[tuple] = [
        (10.875, 7),        # 0 (None)
        (8.6375, 7),        # 1
        (6.4   , 7),        # 2
        (10.875, 5.9),      # 3
        (8.6375, 5.9),      # 4
        (6.4   , 5.9),      # 5
        (10.875, 4.8),      # Not used
        (8.6375, 4.8),      # Not used
        (6.4   , 4.8),      # Not used
    ]
    """ button layout:
    5   4   3
    2   1   0
    where action with higher priority takes lower position
    None is always at 0
    """

    CANDIDATES:list[tuple] = [
        (3.6625,  6.3),         # 
        (4.49625, 6.3),
        (5.33 ,   6.3),
        (6.16375, 6.3),
        (6.9975,  6.3),
        (7.83125, 6.3),         # 5 mid
        (8.665,   6.3),
        (9.49875, 6.3),
        (10.3325, 6.3),
        (11.16625,6.3),
        (12,      6.3),
    ]
    """ chi/pon/daiminkan candidates (combinations) positions
    index = (-(len/2)+idx+0.5)*2+5 """
    
    CANDIDATES_KAN:list[tuple] = [
        (4.325,   6.3),         #
        (5.4915,  6.3),
        (6.6583,  6.3),
        (7.825,   6.3),         # 3 mid
        (8.9917,  6.3),
        (10.1583, 6.3),
        (11.325,  6.3),
    ]
    """ kakan/ankan candidates (combinations) positions
    idx_kan = int((-(len/2)+idx+0.5)*2+3)"""
    
    EMOJI_BUTTON = (15.675, 4.9625)
    EMOJIS = [
        (12.4, 3.5), (13.65, 3.5), (14.8, 3.5),    # 1 2 3
        (12.4, 5.0), (13.65, 5.0), (14.8, 5.0),    # 4 5 6
        (12.4, 6.5), (13.65, 6.5), (14.8, 6.5),    # 7 8 9
    ]
    """ emoji positions
    0 1 2
    3 4 5
    6 7 8"""
    
    
    GAMEOVER = [
        (14.52, 8.28),    # Gold OK button 终局金色确认按钮
        (8.00, 5.80),     # Safe neutral area for reward popup 获得奖励安全区域
    ]
    GAMEOVER_CONFIRM = (14.52, 8.28)        # Bottom-right gold '确认' button
    ROUND_CONFIRM = (14.60, 8.32)           # Bottom-right blue '(N) 确认' button
    GAMEOVER_REWARD_SAFE = (8.00, 5.80)     # Center safe area to dismiss '获得奖励'
    SUBPAGE_BACK = (0.72, 0.65)             # Top-left shield Back arrow (shop/gacha/warehouse)
    MODAL_SETTINGS_CLOSE = (12.68, 1.46)    # Top-right X on Settings modal
    MODAL_ACTIVITY_DISMISS = (0.35, 4.50)   # Safe far-left outside margin of Activity modal

    MENUS = [
        (11.5, 2.75),   # Ranked 段位场
    ]
    
    LEVELS = [
        (11.5, 3.375),  # Bronze 铜之间
        (11.5, 4.825),  # Silver 银之间
        (11.5, 6.15),   # Gold 金之间
        (11.5, 5.425),  # Jade 玉之间    滚轮    
        (11.5, 6.825),  # Throne 王座之间  滚轮
    ]
    
    MODES = [
        (11.6, 3.325), # 4E 四人东
        (11.6, 4.675), # 4S 四人南
        (11.6, 6.1),   # 3E 三人东
        (11.6, 7.35),  # 3S 三人南
    ]



MJAI_2_MS_TYPE = {
    MjaiType.NONE: MSType.none,
    
    MjaiType.CHI: MSType.chi,
    MjaiType.PON: MSType.pon,
    MjaiType.DAIMINKAN: MSType.daiminkan,
    MjaiType.HORA: MSType.hora,        # MJAI hora might also be mapped to zimo

    MjaiType.ANKAN: MSType.ankan,
    MjaiType.KAKAN: MSType.kakan,
    MjaiType.REACH: MSType.reach,
    MjaiType.RYUKYOKU: MSType.ryukyoku,
    MjaiType.NUKIDORA: MSType.nukidora,
}
""" Map mjai type to Majsoul operation type """

ACTION_PIORITY = [
    0,  # none      #
    99, # Discard   # There is no discard button. Make it off the chart and positioned last in the operation list
    4,  # Chi       # Opponent Discard
    3,  # Pon       # Opponent Discard
    3,  # Ankan     # Self Discard      # If Ankan and Kakan are both available, use only kakan.
    2,  # Daiminkan # Opponent Discard
    3,  # Kakan     # Self Discard
    2,  # Reach     # Self Discard
    1,  # Zimo      # Self Discard
    1,  # Rong      # Opponent Discard
    5,  # Ryukyoku  # Self Discard
    4,  # Nukidora  # Self Discard
]
""" Priority of the actions when allocated to buttons in Majsoul
None is always the lowest, at bottom-right corner"""

def cvt_type_mjai_2_ms(mjai_type:str, gi:GameInfo) -> MSType:
    """ Convert mjai type str to MSType enum"""
    if gi.my_tsumohai and mjai_type == MjaiType.HORA:
        return MSType.zimo
    else:
        return MJAI_2_MS_TYPE[mjai_type]
    
@dataclass
class ActionStep:
    """ representing an atomic action step like single click/move/wheel/etc."""
    ignore_step_change:bool = field(default=False, init=False)
    
@dataclass
class ActionStepMove(ActionStep):
    """ Move mouse to x,y (client res) using humanized trajectory"""
    x:float
    y:float
    steps:int = field(default=5)    # legacy fallback steps when humanize=False
    duration_ms:int|None = field(default=None)
    expressive:bool = field(default=True)
    is_drag:bool = field(default=False)
    
@dataclass
class ActionStepClick(ActionStep):
    """ Click mouse left at explicit (x, y) if provided, else current position"""
    delay:float = field(default=80) # delay before button down/up
    x:float|None = field(default=None)
    y:float|None = field(default=None)

@dataclass
class ActionStepMouseDown(ActionStep):
    """ Mouse down action (moves to x, y first if provided)"""
    x:float|None = field(default=None)
    y:float|None = field(default=None)
    
@dataclass
class ActionStepMouseUp(ActionStep):
    """ Mouse up action"""

@dataclass
class ActionStepWheel(ActionStep):
    """ Mouse wheel action"""
    dx:float
    dy:float

@dataclass
class ActionStepDelay(ActionStep):
    """ Delay action"""
    delay:float
        
class AutomationTask:
    """ Managing automation task and its thread
    an automation task corresponds to performing a bot reaction on game client (e.g. click dahai on web client)"""
    def __init__(
        self,
        br:GameBrowser,
        name:str,
        desc:str="",
        cursor_actor:IdleCursorActor|None=None,
        cursor_profile:CursorProfile|None=None,
        on_finish:Callable[[], None]|None=None,
    ):
        """
        params:
            br(GameBrowser): browser object
            name(str): name for the thread and task
            desc(str): description of the task, for logging and readability
            cursor_actor(IdleCursorActor): optional background idle cursor to preempt on mouse steps
            cursor_profile(CursorProfile): optional session motor profile
            on_finish(Callable): optional callback invoked in finally when task ends"""
        self.name = name
        self.desc = desc
        self.executor = br
        self._cursor_actor = cursor_actor
        self._cursor_profile = cursor_profile
        self._on_finish = on_finish
        self._preempted:bool = False
        self._mouse_is_down:bool = False
        self._stop_event = threading.Event()        # set event to stop running
        self.last_exe_time:float = -1               # timestamp for the last actionstep execution
        
        self._thread:threading.Thread = None        
        
    def stop(self, jointhread:bool=False):
        """ stop the thread"""
        if self._thread:
            self._stop_event.set()
            if jointhread:
                self._thread.join()
    
    def is_running(self):
        """ return true if thread is running"""
        if self._thread and self._thread.is_alive():
            return True
        else:
            return False

    def _ensure_cursor_preempted(self):
        """Preempt background idle wandering right before active mouse input begins."""
        if not self._preempted and self._cursor_actor is not None:
            self._cursor_actor.preempt()
            self._preempted = True
        
    def run_step(self, step:ActionStep):
        """ run single action step"""
        if isinstance(step, ActionStepDelay):
            self._stop_event.wait(step.delay)
        elif isinstance(step, ActionStepMove):
            self._ensure_cursor_preempted()
            if getattr(self.executor, "SUPPORTS_HUMAN_CURSOR", False):
                self.executor.mouse_move(
                    step.x,
                    step.y,
                    step.steps,
                    True,
                    duration_ms=step.duration_ms,
                    humanize=True,
                    expressive=step.expressive,
                    is_drag=step.is_drag,
                    cancel_event=self._stop_event,
                    profile=self._cursor_profile,
                )
            else:
                self.executor.mouse_move(step.x, step.y, step.steps, True)
        elif isinstance(step, ActionStepClick):
            self._ensure_cursor_preempted()
            if step.x is not None and step.y is not None:
                self.executor.mouse_click(step.delay, True, step.x, step.y)
            else:
                self.executor.mouse_down(True)
                time.sleep(step.delay/1000) # sleep here instead of in browser thread
                self.executor.mouse_up(True)
        elif isinstance(step, ActionStepMouseDown):
            self._ensure_cursor_preempted()
            self.executor.mouse_down(True, step.x, step.y)
            self._mouse_is_down = True
        elif isinstance(step, ActionStepMouseUp):
            self._ensure_cursor_preempted()
            self.executor.mouse_up(True)
            self._mouse_is_down = False
        elif isinstance(step, ActionStepWheel):
            self._ensure_cursor_preempted()
            self.executor.mouse_wheel(step.dx, step.dy, True)
        else:
            raise NotImplementedError(f"Execution not implemented for step type {type(step)}")
        self.last_exe_time = time.time()
        
    def start_action_steps(self, action_steps:Iterable[ActionStep], game_state:GameState = None):
        """ start running action list/iterator in a thread"""
        if self.is_running():
            return
            
        def task():
            if game_state:
                op_step = game_state.last_op_step
            else:
                op_step = None
            msg = f"Start executing task: {self.name}, {self.desc}"
            LOGGER.debug(msg)
            try:
                for step in action_steps:
                    if self._stop_event.is_set():
                        LOGGER.debug("Cancel executing %s. Stop event set", self.name)
                        return
                    if game_state:
                        # check step change
                        # operation step change indicates there is new liqi operation, and old action has expired
                        new_step = game_state.last_op_step
                        if op_step != new_step and not step.ignore_step_change:
                            LOGGER.debug("Cancel executing %s due to step change(%d -> %d)", self.name, op_step, new_step)
                            return
                    self.run_step(step)
                    if self._stop_event.is_set():
                        LOGGER.debug("Cancel executing %s after step. Stop event set", self.name)
                        return
                LOGGER.debug("Finished executing task: %s", self.name)
            finally:
                if self._mouse_is_down:
                    try:
                        self.executor.mouse_up(True)
                    except Exception:  # pylint: disable=broad-exception-caught
                        pass
                    self._mouse_is_down = False
                if self._preempted and self._cursor_actor is not None:
                    self._cursor_actor.release()
                    self._preempted = False
                if self._on_finish is not None:
                    try:
                        self._on_finish()
                    except Exception:  # pylint: disable=broad-exception-caught
                        pass
                if hasattr(action_steps, 'close'):
                    try:
                        action_steps.close()
                    except Exception:  # pylint: disable=broad-exception-caught
                        pass
        
        self._thread = threading.Thread(
            target=task,
            name = self.name,
            daemon=True
        )
        self._thread.start()

END_GAME = "Auto_EndGame"
JOIN_GAME = "Auto_JoinGame"

class Automation:
    """ Convert mjai reaction messages to browser actions, automating the AI actions on Majsoul.
    Screen positions are calculated using pre-defined constants in 16x9 resolution,
    and are translated to client resolution before execution"""
    def __init__(self, browser: GameBrowser, setting:Settings):
        if browser is None:
            raise ValueError("Browser is None")
        self.executor = browser
        self.st = setting
        self.g_v = GameVisual(browser)
        
        self._task:AutomationTask = None        # the task thread        
        self.ui_state:UiState = UiState.NOT_RUNNING   # Where game UI is at. initially not running 
        
        self.last_emoji_time:float = 0.0        # timestamp of last emoji sent   
        self._next_lobby_delay:float = self._roll_lobby_retry_delay()
        # Auto-join risk-control session counters
        self.auto_games_played:int = 0
        self.auto_bad_streak:int = 0
        self.auto_guardrail_reason:str = ""
        self.auto_rest_until:float = 0.0
        self._pending_long_rest:bool = False

        # Humanized motor profile and preemptible background idle cursor actor
        self.cursor_profile = CursorProfile.random_session_profile()
        self.cursor_actor: IdleCursorActor | None = None
        if getattr(self.executor, "SUPPORTS_HUMAN_CURSOR", False):
            self.cursor_actor = IdleCursorActor(
                browser=self.executor,
                should_wander=self._should_idle_wander,
                to_client_coords=self.to_client_coords,
                profile=self.cursor_profile,
            )

    def _should_idle_wander(self) -> bool:
        """Idle cursor only wanders in-game when autoplay and auto_idle_move are both enabled."""
        return (
            self.ui_state == UiState.IN_GAME
            and bool(getattr(self.st, 'enable_automation', False))
            and bool(getattr(self.st, 'auto_idle_move', False))
            and self.executor.is_page_normal()
        )

    def _ensure_cursor_actor_started(self) -> None:
        if self.cursor_actor is not None and not self.cursor_actor.is_running():
            self.cursor_actor.start()

    def set_idle_phase(self, phase: CursorPhase) -> None:
        """Update idle cursor turn phase (OWN vs OTHER)."""
        if self.cursor_actor is not None:
            self.cursor_actor.set_phase(phase)

    def shutdown(self) -> None:
        """Stop active automation tasks and shut down background idle cursor actor."""
        self.stop_previous()
        if self.cursor_actor is not None:
            self.cursor_actor.stop()

    def reset_auto_join_session(self) -> None:
        """Reset risk-control counters when user enables auto-join."""
        self.auto_games_played = 0
        self.auto_bad_streak = 0
        self.auto_guardrail_reason = ""
        self.auto_rest_until = 0.0
        self._pending_long_rest = False

    def record_match_result(self, rank:int | None, player_count:int | None) -> str | None:
        """Update auto-join risk-control state at match end. Returns stop reason if triggered."""
        if not getattr(self.st, 'auto_join_game', False):
            return None
        self.auto_games_played += 1
        if rank is not None and player_count is not None and player_count >= 2:
            if rank == player_count:
                self.auto_bad_streak += 1
            else:
                self.auto_bad_streak = 0

        max_games = getattr(self.st, 'auto_join_max_games', 0)
        if max_games > 0 and self.auto_games_played >= max_games:
            self.st.auto_join_game = False
            self.auto_guardrail_reason = f"已达最大续局数 ({self.auto_games_played}/{max_games})"
            LOGGER.info("Auto-join guardrail triggered: %s", self.auto_guardrail_reason)
            return self.auto_guardrail_reason

        max_bad = getattr(self.st, 'auto_join_stop_bad_streak', 0)
        if max_bad > 0 and self.auto_bad_streak >= max_bad:
            self.st.auto_join_game = False
            self.auto_guardrail_reason = f"连吃末位止损 ({self.auto_bad_streak}局)"
            LOGGER.info("Auto-join guardrail triggered: %s", self.auto_guardrail_reason)
            return self.auto_guardrail_reason

        rest_every = getattr(self.st, 'auto_join_rest_every', 0)
        if rest_every > 0 and self.auto_games_played % rest_every == 0:
            self._pending_long_rest = True
            LOGGER.info("Auto-join guardrail scheduled periodic rest after %d games", self.auto_games_played)
        return None

    def get_long_rest_seconds(self) -> float:
        """Return randomized long-rest duration in seconds."""
        low = getattr(self.st, 'auto_join_rest_minutes_lower', 2.0)
        high = getattr(self.st, 'auto_join_rest_minutes_upper', 5.0)
        if high < low:
            high = low
        return random.uniform(low, high) * 60.0

    def get_guardrail_status(self) -> str:
        """Return short guardrail status line for HUD / GUI, or empty string."""
        if self.auto_guardrail_reason:
            return f"🛑 风控停机: {self.auto_guardrail_reason}"
        now = time.time()
        if self.auto_rest_until > now:
            rem = int(self.auto_rest_until - now)
            return f"☕ 局间休息: {rem // 60}m{rem % 60:02d}s"
        if getattr(self.st, 'auto_join_game', False):
            parts = []
            max_g = getattr(self.st, 'auto_join_max_games', 0)
            if max_g > 0:
                parts.append(f"局数 {self.auto_games_played}/{max_g}")
            max_bad = getattr(self.st, 'auto_join_stop_bad_streak', 0)
            if max_bad > 0:
                parts.append(f"连末 {self.auto_bad_streak}/{max_bad}")
            rest_every = getattr(self.st, 'auto_join_rest_every', 0)
            if rest_every > 0:
                rem_g = rest_every - (self.auto_games_played % rest_every)
                parts.append(f"{rem_g}局后休息")
            if parts:
                return "🛡 " + " | ".join(parts)
        return ""

    def _roll_lobby_retry_delay(self) -> float:
        """Return a randomized lobby retry interval around auto_retry_interval."""
        base = getattr(self.st, 'auto_retry_interval', 1.5)
        return base * random.uniform(0.85, 1.6)

    def get_next_game_delay(self) -> float:
        """Return randomized countdown delay (seconds) before joining the next match."""
        low = getattr(self.st, 'auto_join_delay_lower', 2.0)
        high = getattr(self.st, 'auto_join_delay_upper', 6.0)
        if high < low:
            high = low
        return random.uniform(low, high)
    
    def is_running_execution(self):
        """ if task is still running"""
        if self._task and self._task.is_running():
            return True
        else:
            return False
    
    def running_task_info(self) -> tuple[str, str]:
        """ return the running task's (name, desc). None if N/A"""
        if self._task and self._task.is_running():
            return (self._task.name, self._task.desc)
        else:
            return None
        
    def stop_previous(self):
        """ stop previous task execution if it is still running"""
        if self.is_running_execution():
            LOGGER.info("Stopping previous action: %s", self._task.name)
            self._task.stop()
            self._task = None
        self.auto_rest_until = 0.0
            
    def can_automate(self, cancel_on_running:bool=False, limit_state:UiState=None) -> bool:
        """return True if automation conditions met """
        if not self.st.enable_automation: # automation not enabled
            return False
        if not self.executor.is_page_normal():  # browser is not running
            return False
        if cancel_on_running and self.is_running_execution():   # cancel if previous task is running
            return False
        if limit_state and self.ui_state != limit_state:        # cancel if current state != limit_state
            return False       
            
        return True
        
    @staticmethod
    def calc_decision_entropy(meta_options:list | None) -> float:
        """Calculate normalized Shannon entropy in [0.0, 1.0] from AI meta_options.

        0.0 means completely obvious (e.g. 100% single choice);
        ~0.63 means 50/50 two-way split; 1.0 means 3+ way tie.
        """
        if not meta_options or len(meta_options) <= 1:
            return 0.0
        probs = [float(p) for _k, p in meta_options if p > 0]
        if len(probs) <= 1:
            return 0.0
        total = sum(probs)
        if total <= 0:
            return 0.0
        entropy = 0.0
        for p in probs:
            q = p / total
            if q > 0:
                entropy -= q * math.log(q)
        return min(1.0, max(0.0, entropy / math.log(3.0)))

    @staticmethod
    def sample_right_skewed(lower:float, upper:float, difficulty:float=0.0) -> float:
        """Sample a human-like right-skewed delay within [lower, upper], shifted by difficulty."""
        lower = max(0.0, float(lower))
        upper = max(lower, float(upper))
        if upper <= lower:
            return lower
        # Log-normal mapped smoothly into (0, 1): right-skewed when mu < 0, shifts upward with difficulty
        mu = -0.45 + 0.70 * max(0.0, min(1.0, difficulty))
        z = random.lognormvariate(mu, 0.50)
        frac = z / (1.0 + z)
        return lower + frac * (upper - lower)

    def get_delay(self, mjai_action:dict, gi:GameInfo, subtract:float=0.0):
        """Return human-like action delay using right-skewed distribution & decision entropy."""
        mjai_type = mjai_action['type']
        entropy = self.calc_decision_entropy(mjai_action.get('meta_options'))
        delay = self.sample_right_skewed(
            self.st.delay_random_lower, self.st.delay_random_upper, difficulty=entropy
        )
        if mjai_type == MjaiType.DAHAI:
            # Post-riichi forced tsumogiri: brisk natural release without extra thinking penalty
            if gi.self_reached and entropy <= 0.15:
                delay = min(delay, random.uniform(0.25, 0.70))
            else:
                # extra time for first round and East
                if gi.is_first_round and gi.jikaze == 'E':
                    delay += random.uniform(4.0, 5.0)

                extra_time:float = 0.0
                # Difficulty-driven thinking bonus (obvious 99% cut -> ~0s; close 50/50 -> longer pause)
                if entropy > 0.15:
                    extra_time += entropy * random.lognormvariate(0.0, 0.35) * 1.15

                # Tile complexity contribution (19/tsumogiri < 28 < middle tiles)
                pai = mjai_action['pai']
                if pai in MJAI_TILES_19 or pai == gi.my_tsumohai:
                    extra_time += 0.0
                elif pai in MJAI_TILES_28:
                    extra_time += random.uniform(0.2, 0.35)
                else:
                    extra_time += random.uniform(0.45, 0.75)

                if gi.n_other_reach() > 0:    # extra time for other reach
                    extra_time += random.uniform(0.25, 0.45) * gi.n_other_reach()
                extra_time = min(extra_time, 3.2)   # cap extra time to fit comfortably in 5s base timer
                delay += extra_time

        elif mjai_type == MjaiType.REACH:
            delay += random.uniform(0.7, 1.1)
        elif mjai_type == MjaiType.HORA:
            delay += 0.0
        elif mjai_type == MjaiType.NUKIDORA:
            delay += 0.0
        elif mjai_type == MjaiType.NONE:    # pass/skip: crisp unless genuinely close decision
            if entropy > 0.25:
                delay += entropy * random.uniform(0.20, 0.55)
        elif mjai_type == MjaiType.RYUKYOKU: # more time for RYUKYOKU
            if gi.jikaze == 'E':
                delay += 1.5
            delay += 2.0
        else:       # chi/pon/kan
            delay += 0.3
            if entropy > 0.2:
                delay += entropy * random.uniform(0.20, 0.65)

        subtract = max(0, subtract - 0.5)
        delay = max(0, delay - subtract)    # minimal delay = 0
        return delay
     
        
    def automate_action(self, mjai_action:dict, game_state:GameState) -> bool:
        """ execute action given by the mjai message
        params:
            mjai_action(dict): mjai output action msg
            game_state(GameState): game state object
        Returns:
            bool: True means automation kicks off. False means not automating."""
        if not self.can_automate():
            return False
        if game_state is None or mjai_action is None:
            return False          
        
        self.stop_previous()
        gi = game_state.get_game_info()
        assert gi is not None, "Game info is None"
        op_step = game_state.last_op_step
        mjai_type = mjai_action['type']        
        
        if self.st.ai_randomize_choice:     # randomize choice
            mjai_action = self.randomize_action(mjai_action, gi) 
        # Dahai action
        if  mjai_type == MjaiType.DAHAI:       
            if gi.self_reached:
                # already in reach state. no need to automate dahai
                LOGGER.info("Skip automating dahai, already in REACH")
                game_state.last_reaction_pending = False        # cancel pending state so i won't be retried
                return False             
            more_steps:list[ActionStep] = self.steps_action_dahai(mjai_action, gi)
        
        # "button" action
        elif mjai_type in [MjaiType.NONE, MjaiType.CHI, MjaiType.PON, MjaiType.DAIMINKAN, MjaiType.ANKAN,
            MjaiType.KAKAN, MjaiType.HORA, MjaiType.REACH, MjaiType.RYUKYOKU, MjaiType.NUKIDORA]:
            liqi_operation = game_state.last_operation
            more_steps:list[ActionStep] = self.steps_button_action(mjai_action, gi, liqi_operation)
        
        else:
            LOGGER.error("No automation for unrecognized mjai type: %s", mjai_type)
            return False
        
        delay = self.get_delay(mjai_action, gi, game_state.last_reaction_time)  # total target delay
        # Estimate initial approach travel time and deduct it from think delay so
        # think + approach + click matches the delay model's target duration.
        approach_sec = self._estimate_initial_approach_sec(more_steps)
        think_delay = max(0.0, delay - approach_sec)

        self._ensure_cursor_actor_started()
        self.set_idle_phase(CursorPhase.OWN)

        action_steps:list[ActionStep] = [ActionStepDelay(think_delay)]
        action_steps.extend(more_steps)
        pai = mjai_action.get('pai',"")  
        calc_time = game_state.last_reaction_time
        desc = (
            f"Automating action {mjai_type} {pai}"
            f" (step={op_step},"
            f" calc_time={calc_time:.2f}s, think={think_delay:.2f}s, approach~{approach_sec:.2f}s,"
            f" total_delay={calc_time+delay:.2f}s)"
        )
        task_holder: list[AutomationTask] = []

        def _on_finish():
            # Only reset phase back to OTHER if no newer task has superseded this one
            if task_holder and self._task is task_holder[0]:
                self.set_idle_phase(CursorPhase.OTHER)

        task = AutomationTask(
            self.executor,
            f"Auto_{mjai_type}_{pai}",
            desc,
            cursor_actor=self.cursor_actor,
            cursor_profile=self.cursor_profile,
            on_finish=_on_finish,
        )
        task_holder.append(task)
        self._task = task
        self._task.start_action_steps(action_steps, game_state)
        return True

    def _estimate_initial_approach_sec(self, steps: list[ActionStep]) -> float:
        """Estimate approach travel time (seconds) to the first move target in `steps`."""
        first_move = next((s for s in steps if isinstance(s, ActionStepMove)), None)
        if first_move is None:
            return 0.0
        cur = self.executor.get_mouse_pos() if hasattr(self.executor, "get_mouse_pos") else None
        if cur is None:
            start = Pt(self.executor.width * 0.5, self.executor.height * 0.5)
        else:
            start = Pt(cur[0], cur[1])
        brisk = not bool(getattr(self.st, 'auto_random_move', False))
        ms = estimate_approach_ms(
            start,
            Pt(first_move.x, first_move.y),
            self.executor.width,
            profile=self.cursor_profile,
            brisk=brisk,
        )
        return ms / 1000.0
    
    def randomize_action(self, action:dict, gi:GameInfo) -> dict:
        """ Randomize AI choice among top 3 tile options.
        Strength n (0..5):
            0: strictly follow top-1 AI recommendation (no randomization)
            1..4: smoothly interpolate via power = (5 - n) / 2.0
                  (n=1 -> power 2.0, n=3 -> exact AI probability, n=4 -> flatter)
            5: completely uniform random among the top 3 tile options
        """
        n = self.st.ai_randomize_choice
        if n <= 0:
            return action
        mjai_type = action['type']
        if mjai_type == MjaiType.DAHAI:
            orig_pai = action['pai']
            options = action.get('meta_options')
            if not options:
                return action
            # get dahai options (tile only) from top 3
            top_ops:list = [(k,v) for k,v in options[:3] if k in MJAI_TILES_SORTED]
            if not top_ops:
                return action
            if n >= 5:
                # Completely uniform random among top 3 candidates
                uniform_p = 1.0 / len(top_ops)
                top_ops_powered = [(k, uniform_p) for k, _v in top_ops]
            else:
                power = (5 - n) / 2.0
                sum_probs = sum([v**power for _k, v in top_ops])
                if sum_probs <= 0:
                    return action
                top_ops_powered = [(k, v**power / sum_probs) for k, v in top_ops]
            
            # 1. Calculate cumulative probabilities
            cumulative_probs = [top_ops_powered[0][1]]
            for i in range(1, len(top_ops_powered)):
                cumulative_probs.append(cumulative_probs[-1] + top_ops_powered[i][1])

            # 2. Pick an option based on a random number
            rand_prob = random.random()  # Random float: 0.0 <= x < 1.0
            chosen_pai = orig_pai  # Default in case no option is selected, for safety
            prob = top_ops_powered[0][1]
            orig_prob = top_ops[0][1]
            for i, cum_prob in enumerate(cumulative_probs):
                if rand_prob < cum_prob:
                    chosen_pai = top_ops_powered[i][0]  # This is the selected key based on probability
                    prob = top_ops_powered[i][1]        # the probability
                    orig_prob = top_ops[i][1]
                    break
                
            if chosen_pai == orig_pai:  # return original action if no change
                change_str = f"{action['pai']} Unchanged"
            else:
                change_str = f"{action['pai']} -> {chosen_pai}"
            
            # generate new action for changed tile (preserve meta_options for entropy delay)
            tsumogiri = chosen_pai == gi.my_tsumohai
            new_action = {
                'type': MjaiType.DAHAI,
                'actor': action['actor'],
                'pai': chosen_pai,
                'tsumogiri': tsumogiri,
                'meta_options': options,
            }
            msg = f"Randomized dahai: {change_str} ([{n}] {orig_prob*100:.1f}% -> {prob*100:.1f}%)"
            LOGGER.debug(msg)
            return new_action
        # other MJAI types
        else:
            return action

    
    def last_exec_time(self) -> float:
        """ return the time of last action execution. return -1 if N/A"""
        if self._task:
            return self._task.last_exe_time
        else:
            return -1
        
    def automate_retry_pending(self, game_state:GameState):
        """ retry pending action from game state"""
        if not self.can_automate(True, UiState.IN_GAME):
            return
        if time.time() - self.last_exec_time() < self.st.auto_retry_interval:
            # interval not reached, cancel
            return False
        if game_state is None:
            return False
        pend_action = game_state.get_pending_reaction()
        if pend_action is None:
            return
        LOGGER.info("Retry automating pending reaction: %s", pend_action['type'])
        self.automate_action(pend_action, game_state)        
                
    
    def automate_send_emoji(self):
        """ Send emoji given chance
        """
        if not self.can_automate(True, UiState.IN_GAME):
            return
        if time.time() - self.last_emoji_time < self.st.auto_emoji_intervel:  # prevent spamming
            return
        roll = random.random()
        if roll > self.st.auto_reply_emoji_rate:   # send when roll < rate
            return

        
        idx = random.randint(0, 8)
        ex, ey = self.to_client_coords(*self.jitter_target(*Positions.EMOJI_BUTTON, 0.06, 0.06))
        expressive = bool(getattr(self.st, 'auto_random_move', False))
        steps = [
            ActionStepDelay(random.uniform(1.5, 3.0)),
            ActionStepMove(ex, ey, expressive=expressive),
            ActionStepDelay(sample_hover_ms(self.cursor_profile, brisk=not expressive) / 1000.0),
            ActionStepClick(sample_hold_ms(self.cursor_profile), ex, ey),
        ]
        mx, my = self.to_client_coords(*self.jitter_target(*Positions.EMOJIS[idx], 0.15, 0.15))
        steps.append(ActionStepMove(mx, my, expressive=expressive))
        steps.append(ActionStepDelay(sample_hover_ms(self.cursor_profile, brisk=not expressive) / 1000.0))
        steps.append(ActionStepClick(sample_hold_ms(self.cursor_profile), mx, my))
        self._task = AutomationTask(
            self.executor,
            f"SendEmoji{idx}",
            f"Send emoji {idx}",
            cursor_actor=self.cursor_actor,
            cursor_profile=self.cursor_profile,
        )
        self._task.start_action_steps(steps, None)
        self.last_emoji_time = time.time()
    
    def automate_idle_mouse_move(self, prob:float):
        """Ensure continuous phase-aware idle cursor actor is running during opponents' turns."""
        _ = prob  # kept for backwards-compatible signature; pacing is driven by IdleCursorActor
        if not self.can_automate(False, UiState.IN_GAME):
            return False
        if not getattr(self.st, 'auto_idle_move', False):
            return False
        self._ensure_cursor_actor_started()
        if not self.is_running_execution():
            self.set_idle_phase(CursorPhase.OTHER)
        return True
        
    
    def steps_action_dahai(self, mjai_action:dict, gi:GameInfo) -> list[ActionStep]:
        """ generate steps for dahai (discard tile) action
        params:
            mjai_action(dict): mjai output action msg
            gi(GameInfo): game info object
        """
        
        dahai = mjai_action['pai']
        tsumogiri = mjai_action['tsumogiri']
        if tsumogiri:   # tsumogiri: discard right most
            dahai_count = len([tile for tile in gi.my_tehai if tile != '?'])
            assert dahai == gi.my_tsumohai, f"tsumogiri but dahai {dahai} != game tsumohai {gi.my_tsumohai}"
            # Majsoul on East first round: 14-tile tehai + no tsumohai
            if gi.is_first_round and gi.jikaze == 'E':
                x = Positions.TEHAI_X[dahai_count]
                y = Positions.TEHAI_Y
            else:
                x = Positions.TEHAI_X[dahai_count] + Positions.TRUMO_SPACE
                y = Positions.TEHAI_Y
        else:       # tedashi: find the index and discard
            idx = gi.my_tehai.index(dahai)
            x, y = Positions.TEHAI_X[idx], Positions.TEHAI_Y

        # Apply safe truncated-Gaussian click-position offset inside the tile (tile size ~0.78 x 1.15)
        jx, jy = self.jitter_target(x, y, 0.14, 0.20)
        steps = self.steps_randomized_move(jx, jy, allow_pre_glance=True)
        tx, ty = self.to_client_coords(jx, jy)
        # drag or click to dahai
        if self.st.auto_dahai_drag:
            steps += self.steps_mouse_drag_to_center(tx, ty)
        else:
            steps += self.steps_mouse_click(tx, ty)
            # Natural post-discard relaxation: drift off the hand row most of the time so tiles aren't stuck hovered;
            # when continuous idle wandering is active, occasionally rest naturally and let IdleCursorActor take over.
            if not getattr(self.st, 'auto_idle_move', False) or random.random() < 0.65:
                steps += self.steps_move_to_center(True)
        return steps
    
    
    
    def _process_oplist_for_kan(self, mstype_from_mjai, op_list:list) -> list:
        """ Process operation list for kan, and return the new op list"""
        # ankan and kakan use one Kan button, and candidates are merged = [kakan, ankan]
        # determine the kan type used by mjai        
        kan_combs:list[str] = []
        idx_to_keep = None
        idx_to_del = None
        for idx, op in enumerate(op_list):
            op_type = op['type']
            if op_type in (MSType.kakan, MSType.ankan):
                if op_type== MSType.kakan:
                    kan_combs = op['combination'] + kan_combs
                elif op_type == MSType.ankan:
                    kan_combs = kan_combs + op['combination']
                if op_type == mstype_from_mjai:
                    idx_to_keep = idx
                else:
                    idx_to_del = idx
        
        # merge kan combinations into the used kan type, delete the other type from operation list
        if idx_to_keep is None:
            LOGGER.error("No matching type %s found in op list: %s", mstype_from_mjai, op_list)
            return op_list
        op_list[idx_to_keep]['combination'] = kan_combs
        if idx_to_del is not None:
            op_list.pop(idx_to_del)
        return op_list        

    
    def steps_button_action(self, mjai_action:dict, gi:GameInfo, liqi_operation:dict) -> list[ActionStep]:
        """Generate action steps for button actions (chi, pon, kan, etc.)"""       
        if 'operationList' not in liqi_operation:   # no liqi operations provided - no buttons to click
            return []
        
        op_list:list = liqi_operation['operationList']
        op_list = op_list.copy()
        op_list.append({'type': 0})                             # add None/Pass button
        op_list.sort(key=lambda x: ACTION_PIORITY[x['type']])   # sort operation list by priority
        
        mjai_type = mjai_action['type']
        mstype_from_mjai = cvt_type_mjai_2_ms(mjai_type, gi)
        
        if mstype_from_mjai in [MSType.ankan, MSType.kakan]:
            op_list = self._process_oplist_for_kan(mstype_from_mjai, op_list)
        
        # Find the button coords and click (None, Chii, Pon, etc.)
        steps = []
        the_op = None
        for idx, op in enumerate(op_list):
            if op['type'] == mstype_from_mjai:
                x, y = Positions.BUTTONS[idx]
                steps += self.steps_randomized_move_click(x, y, jitter_x=0.25, jitter_y=0.12)
                the_op = op
                break
        if the_op is None:  # something's wrong
            LOGGER.error("for mjai %s liqi msg has no op list. Op list: %s", mjai_type, op_list)            
            return steps

        # Reach: process subsequent reach dahai action
        if mstype_from_mjai == MSType.reach:            
            reach_dahai = mjai_action['reach_dahai']
            delay = self.get_delay(reach_dahai, gi)
            steps.append(ActionStepDelay(delay))
            dahai_steps = self.steps_action_dahai(reach_dahai, gi)
            steps += dahai_steps
            return steps

        # chi / pon / kan: click candidate (choose from options)
        elif mstype_from_mjai in [MSType.chi, MSType.pon, MSType.daiminkan, MSType.kakan, MSType.ankan]:            
            # e.g. {'type': 'chi', 'actor': 3, 'target': 2, 'pai': '4m', 'consumed': ['3m', '5mr'], ...}"""
            mjai_consumed = mjai_action['consumed']
            mjai_consumed = sort_mjai_tiles(mjai_consumed)
            if 'combination' in the_op:
                combs = the_op['combination']
            else:
                combs = []
                
            if len(combs) == 1:     # no need to click. return directly
                return steps
            elif len(combs) == 0:   # something is wrong. no combination offered in liqi msg
                LOGGER.warning("mjai type %s, but no combination in liqi operation list", mjai_type)
                return steps
            for idx, comb in enumerate(combs):
                # for more than one candidate group, click on the matching group
                consumed_liqi = [cvt_ms2mjai(t) for t in comb.split('|')]
                consumed_liqi = sort_mjai_tiles(consumed_liqi) # convert to mjai tile format for comparison
                if mjai_consumed == consumed_liqi:  # match. This is the combination to click on
                    delay = len(combs) * (0.5 + random.random())
                    steps.append(ActionStepDelay(delay))
                    if mstype_from_mjai in [MSType.chi, MSType.pon, MSType.daiminkan]:
                        # well, pon/daiminkan only has 1 combination, wouldn't need choosing
                        candidate_idx = int((-(len(combs)/2)+idx+0.5)*2+5)
                        x, y = Positions.CANDIDATES[candidate_idx]
                        steps += self.steps_randomized_move_click(x, y, jitter_x=0.12, jitter_y=0.14)
                    elif mstype_from_mjai in [MSType.ankan, MSType.kakan]:
                        candidate_idx = int((-(len(combs)/2)+idx+0.5)*2+3)
                        x, y = Positions.CANDIDATES_KAN[candidate_idx]
                        steps += self.steps_randomized_move_click(x, y, jitter_x=0.12, jitter_y=0.14)
                    return steps
        
        # other mjai types: no additional clicks
        else:       
            return steps
    
    @property
    def scaler(self):
        """ scaler for 16x9 -> game resolution (fits inside viewport while preserving 16:9 aspect ratio)"""
        return min(self.executor.width / 16.0, self.executor.height / 9.0)

    def to_client_coords(self, x:float, y:float) -> tuple[float, float]:
        """ Convert 16x9 logical coordinates to client viewport pixel coordinates (handles letterboxing)."""
        scale = self.scaler
        offset_x = (self.executor.width - 16.0 * scale) / 2.0
        offset_y = (self.executor.height - 9.0 * scale) / 2.0
        return (offset_x + x * scale, offset_y + y * scale)
    
    @staticmethod
    def jitter_target(x:float, y:float, dx:float=0.18, dy:float=0.10) -> tuple[float, float]:
        """Return target (x, y) with a safe truncated-Gaussian offset in 16x9 logical coordinates."""
        return gaussian_jitter(x, y, dx, dy)

    def steps_randomized_move(
        self, x:float, y:float, *, allow_pre_glance:bool=False
    ) -> list[ActionStep]:
        """Generate humanized mouse approach steps to target (x, y) in 16x9 resolution.

        Replaces legacy full-screen 3-point zigzag with smooth curved minimum-jerk trajectory;
        when `auto_random_move` and `allow_pre_glance` are enabled, occasionally adds a subtle
        nearby pre-aim glance (like comparing adjacent tiles) before landing on target.
        """
        steps: list[ActionStep] = []
        expressive = bool(getattr(self.st, 'auto_random_move', False))
        if expressive and allow_pre_glance and random.random() < 0.28:
            # Subtle nearby hesitation glance (within ~1.8 logical units, clamped safely inside table)
            gx = max(1.8, min(14.0, x + random.choice((-1.0, 1.0)) * random.uniform(0.7, 1.9)))
            gy = max(5.8, min(8.6, y + random.uniform(-0.45, 0.25)))
            cx, cy = self.to_client_coords(gx, gy)
            steps.append(ActionStepMove(cx, cy, expressive=True))
            steps.append(ActionStepDelay(sample_right_skewed_ms(60, 165) / 1000.0))

        tx, ty = self.to_client_coords(x, y)
        steps.append(ActionStepMove(tx, ty, expressive=expressive))
        return steps
    
    def steps_randomized_move_click(
        self, x:float, y:float, jitter_x:float=0.22, jitter_y:float=0.12
    ) -> list[ActionStep]:
        """Move and atomically click at target (x, y) with safe Gaussian offset and natural timing."""
        jx, jy = self.jitter_target(x, y, jitter_x, jitter_y)
        expressive = bool(getattr(self.st, 'auto_random_move', False))
        steps = self.steps_randomized_move(jx, jy)
        steps.append(ActionStepDelay(sample_hover_ms(self.cursor_profile, brisk=not expressive) / 1000.0))
        tx, ty = self.to_client_coords(jx, jy)
        steps.append(ActionStepClick(sample_hold_ms(self.cursor_profile), tx, ty))
        return steps
    
    def steps_mouse_click(self, tx:float|None=None, ty:float|None=None) -> list[ActionStep]:
        """Generate natural hover-dwell + click steps."""
        expressive = bool(getattr(self.st, 'auto_random_move', False))
        steps: list[ActionStep] = []
        steps.append(ActionStepDelay(sample_hover_ms(self.cursor_profile, brisk=not expressive) / 1000.0))
        steps.append(ActionStepClick(sample_hold_ms(self.cursor_profile), tx, ty))
        return steps
    
    def steps_mouse_drag_to_center(self, tx:float|None=None, ty:float|None=None) -> list[ActionStep]:
        """Steps for smoothly dragging a tile to the table center (for dahai)."""
        steps: list[ActionStep] = []
        steps.append(ActionStepDelay(sample_right_skewed_ms(40, 110) / 1000.0))
        steps.append(ActionStepMouseDown(tx, ty))
        steps.append(ActionStepDelay(sample_right_skewed_ms(30, 80) / 1000.0))
        steps += self.steps_move_to_center(False, is_drag=True)
        steps.append(ActionStepDelay(sample_right_skewed_ms(35, 95) / 1000.0))
        steps.append(ActionStepMouseUp())
        return steps
    
    def steps_move_to_center(
        self, ignore_step_change:bool=False, *, is_drag:bool=False
    ) -> list[ActionStep]: 
        """Generate humanized steps for moving/dragging the mouse into the central table area."""
        steps: list[ActionStep] = []
        if not is_drag:
            delay_step = ActionStepDelay(sample_right_skewed_ms(90, 240) / 1000.0)
            delay_step.ignore_step_change = ignore_step_change
            steps.append(delay_step)
        
        xmid, ymid = gaussian_jitter(8.0, 4.7, 3.2, 1.8, x_bounds=(4.2, 11.8), y_bounds=(2.4, 6.6))
        cx, cy = self.to_client_coords(xmid, ymid)
        move_step = ActionStepMove(
            cx,
            cy,
            expressive=bool(getattr(self.st, 'auto_random_move', False)),
            is_drag=is_drag,
        )
        move_step.ignore_step_change = ignore_step_change
        steps.append(move_step)
        return steps
    
    def steps_random_wheels(self, total_dx:float, total_dy:float) -> list[ActionStep]:
        """ list of steps for mouse wheel
        params:
            total_dx, total_dy: total distance to wheel move"""
        # break the wheel action into several steps
        steps = []
        times = random.randint(4, 6)
        for _i in range(times):
            dx = total_dx / times
            dy = total_dy / times
            steps.append(ActionStepWheel(dx, dy))
            steps.append(ActionStepDelay(random.uniform(0.05, 0.10)))
        return steps

    def on_lobby_login(self, _liqimsg:dict):
        """ lobby login handler"""
        if self.ui_state != UiState.IN_GAME:
            self.stop_previous()
            self.ui_state = UiState.MAIN_MENU
            self.set_idle_phase(CursorPhase.OTHER)

    def on_enter_game(self):
        """ enter game handler"""
        self.stop_previous()
        self.auto_guardrail_reason = ""
        self.ui_state = UiState.IN_GAME
        self._ensure_cursor_actor_started()
        self.set_idle_phase(CursorPhase.OTHER)

    def on_end_game(self):
        """ end game handler"""
        self.stop_previous()
        if self.ui_state != UiState.NOT_RUNNING:
            self.ui_state = UiState.GAME_ENDING
        self.set_idle_phase(CursorPhase.OTHER)
        # if auto next. go to lobby, then next
        
    def on_exit_lobby(self):
        """ exit lobby handler"""
        if self.ui_state != UiState.IN_GAME:
            self.stop_previous()
            self.ui_state = UiState.NOT_RUNNING
            self.set_idle_phase(CursorPhase.OTHER)
   
    def automate_end_game(self):
        """Automate Game end go back to menu"""  
        if not self.can_automate():
            return False
        if self.st.auto_join_game is False:
            return False
        self.stop_previous()

        self._task = AutomationTask(
            self.executor,
            END_GAME,
            "Going back to main menu from game ending",
            cursor_actor=self.cursor_actor,
            cursor_profile=self.cursor_profile,
        )
        self._task.start_action_steps(self._end_game_iter(), None)
        return True
        
    def _safe_click_if_state(
        self,
        expected_state: ScreenState,
        x: float,
        y: float,
        jitter_x: float = 0.25,
        jitter_y: float = 0.12,
    ) -> Iterator[ActionStep]:
        """Move to jittered target, re-verify screen state right before clicking, then atomic click."""
        jx, jy = self.jitter_target(x, y, jitter_x, jitter_y)
        for step in self.steps_randomized_move(jx, jy):
            yield step
        yield ActionStepDelay(random.uniform(0.18, 0.32))
        cur_state, _ncc, _mad = self.g_v.detect_screen_state()
        if cur_state != expected_state:
            # Hovering the mouse over the target button (e.g. gold '确认' / '←' / '×') triggers
            # Majsoul's hover glow/scale animation, which can make that single ROI drop to UNKNOWN.
            # Only abort if the screen actually transitioned into another recognized state (e.g. MAIN_MENU).
            if cur_state != ScreenState.UNKNOWN:
                LOGGER.debug(
                    "Screen state changed mid-move (%s -> %s), skipping click at (%.2f, %.2f)",
                    expected_state.name, cur_state.name, jx, jy,
                )
                if cur_state == ScreenState.MAIN_MENU:
                    self.ui_state = UiState.MAIN_MENU
                return
            LOGGER.debug(
                "Mid-move re-check returned UNKNOWN while hovering %s; proceeding with click",
                expected_state.name,
            )
        tx, ty = self.to_client_coords(jx, jy)
        yield ActionStepClick(sample_hold_ms(self.cursor_profile), tx, ty)

    def _end_game_iter(self) -> Iterator[ActionStep]:
        """Single-screenshot multi-state machine for exiting end-game screens back to Main Menu."""
        unknown_streak = 0
        while True:
            yield ActionStepDelay(random.uniform(1.4, 2.2))

            state, ncc, mad = self.g_v.detect_screen_state()
            LOGGER.debug("EndGame state=%s (ncc=%.3f, mad=%.1f)", state.name, ncc, mad)

            if state in (ScreenState.MAIN_MENU, ScreenState.RANKED_LEVELS, ScreenState.RANKED_MODES):
                self.ui_state = UiState.MAIN_MENU
                break
            if state == ScreenState.MATCHMAKING:
                self.ui_state = UiState.MAIN_MENU
                break

            if state == ScreenState.GAMEOVER_CONFIRM:
                unknown_streak = 0
                yield from self._safe_click_if_state(
                    ScreenState.GAMEOVER_CONFIRM, *Positions.GAMEOVER_CONFIRM, jitter_x=0.35, jitter_y=0.12
                )
            elif state == ScreenState.ROUND_CONFIRM:
                unknown_streak = 0
                yield from self._safe_click_if_state(
                    ScreenState.ROUND_CONFIRM, *Positions.ROUND_CONFIRM, jitter_x=0.25, jitter_y=0.10
                )
            elif state == ScreenState.GAMEOVER_REWARD:
                unknown_streak = 0
                for step in self.steps_randomized_move_click(*Positions.GAMEOVER_REWARD_SAFE, jitter_x=0.60, jitter_y=0.40):
                    yield step
            elif state == ScreenState.MODAL_SETTINGS:
                unknown_streak = 0
                yield from self._safe_click_if_state(
                    ScreenState.MODAL_SETTINGS, *Positions.MODAL_SETTINGS_CLOSE, jitter_x=0.06, jitter_y=0.06
                )
            elif state == ScreenState.MODAL_ACTIVITY:
                unknown_streak = 0
                yield from self._safe_click_if_state(
                    ScreenState.MODAL_ACTIVITY, *Positions.MODAL_ACTIVITY_DISMISS, jitter_x=0.08, jitter_y=0.40
                )
            elif state == ScreenState.SUBPAGE_BACK:
                unknown_streak = 0
                yield from self._safe_click_if_state(
                    ScreenState.SUBPAGE_BACK, *Positions.SUBPAGE_BACK, jitter_x=0.08, jitter_y=0.08
                )
            else:
                # UNKNOWN: never blindly click bottom-right (which overlaps Shop/Gacha on Main Menu!)
                unknown_streak += 1
                if unknown_streak in (3, 6):
                    LOGGER.debug("EndGame UNKNOWN x%d, clicking safe neutral area", unknown_streak)
                    for step in self.steps_randomized_move_click(*Positions.GAMEOVER_REWARD_SAFE, jitter_x=0.60, jitter_y=0.40):
                        yield step
                elif unknown_streak >= 10:
                    LOGGER.warning("EndGame remained UNKNOWN for %d checks, pausing end-game loop", unknown_streak)
                    return

    def automate_join_game(self):
        """ Automate join next game """
        if not self.can_automate():
            return False
        if self.st.auto_join_game is False:
            return False
        self.stop_previous()
        desc = f"Joining game (level={self.st.auto_join_level}, mode={self.st.auto_join_mode})"
        self._task = AutomationTask(
            self.executor,
            JOIN_GAME,
            desc,
            cursor_actor=self.cursor_actor,
            cursor_profile=self.cursor_profile,
        )
        self._task.start_action_steps(self._join_game_iter(), None)
        return True
    
    def _join_game_iter(self) -> Iterator[ActionStep]:
        """Closed-loop single-screenshot multi-state machine for joining the next ranked match."""
        # Phase 1: Wait until in a ready lobby state (self-healing modals / accidental subpages)
        unknown_wait = 0
        while True:
            state, ncc, mad = self.g_v.detect_screen_state()
            LOGGER.debug("JoinGame wait state=%s (ncc=%.3f, mad=%.1f)", state.name, ncc, mad)
            if state == ScreenState.MATCHMAKING:
                LOGGER.info("Already in matchmaking queue, skipping join clicks.")
                return
            if state in (ScreenState.MAIN_MENU, ScreenState.RANKED_LEVELS, ScreenState.RANKED_MODES):
                self.ui_state = UiState.MAIN_MENU
                break
            if state == ScreenState.MODAL_SETTINGS:
                yield from self._safe_click_if_state(
                    ScreenState.MODAL_SETTINGS, *Positions.MODAL_SETTINGS_CLOSE, jitter_x=0.06, jitter_y=0.06
                )
            elif state == ScreenState.MODAL_ACTIVITY:
                yield from self._safe_click_if_state(
                    ScreenState.MODAL_ACTIVITY, *Positions.MODAL_ACTIVITY_DISMISS, jitter_x=0.08, jitter_y=0.40
                )
            elif state == ScreenState.SUBPAGE_BACK:
                yield from self._safe_click_if_state(
                    ScreenState.SUBPAGE_BACK, *Positions.SUBPAGE_BACK, jitter_x=0.08, jitter_y=0.08
                )
            elif state == ScreenState.GAMEOVER_CONFIRM:
                yield from self._safe_click_if_state(
                    ScreenState.GAMEOVER_CONFIRM, *Positions.GAMEOVER_CONFIRM, jitter_x=0.35, jitter_y=0.12
                )
            elif state == ScreenState.GAMEOVER_REWARD:
                for step in self.steps_randomized_move_click(*Positions.GAMEOVER_REWARD_SAFE, jitter_x=0.60, jitter_y=0.40):
                    yield step
            elif state == ScreenState.ROUND_CONFIRM:
                yield from self._safe_click_if_state(
                    ScreenState.ROUND_CONFIRM, *Positions.ROUND_CONFIRM, jitter_x=0.25, jitter_y=0.10
                )
            else:
                unknown_wait += 1
                if unknown_wait >= 12:
                    LOGGER.debug("JoinGame wait timed out on UNKNOWN screen, yielding back")
                    return
            yield ActionStepDelay(random.uniform(0.6, 1.4))

        # Phase 2: Periodic long rest guardrail if scheduled after completing N matches
        if self._pending_long_rest:
            self._pending_long_rest = False
            rest_sec = self.get_long_rest_seconds()
            rest_until = time.time() + rest_sec
            self.auto_rest_until = rest_until
            LOGGER.info("Guardrail periodic rest: waiting %.1fs before joining next game...", rest_sec)
            try:
                yield ActionStepDelay(rest_sec)
            finally:
                if self.auto_rest_until == rest_until:
                    self.auto_rest_until = 0.0
            if getattr(self.st, 'auto_join_game', True) is False:
                LOGGER.info("Auto-join disabled during periodic rest, aborting join")
                return

        # Randomized cooldown countdown before queueing the next match
        next_delay = self.get_next_game_delay()
        LOGGER.info("Waiting %.2fs before joining next game...", next_delay)
        yield ActionStepDelay(next_delay)

        if getattr(self.st, 'auto_join_game', True) is False:
            LOGGER.info("Auto-join disabled during join countdown, aborting join")
            return

        # Phase 3: Closed-loop step-by-step navigation (verify each screen before clicking!)
        state, _ncc, _mad = self.g_v.detect_screen_state()
        if state == ScreenState.MATCHMAKING:
            LOGGER.info("Already in matchmaking queue after countdown.")
            return
        if state not in (ScreenState.MAIN_MENU, ScreenState.RANKED_LEVELS, ScreenState.RANKED_MODES):
            LOGGER.debug("Left lobby during join countdown (state=%s), aborting join click", state.name)
            return

        # Step A: MAIN_MENU -> click Ranked
        if state == ScreenState.MAIN_MENU:
            for step in self.steps_randomized_move_click(*Positions.MENUS[0], jitter_x=0.45, jitter_y=0.18):
                yield step
            yield ActionStepDelay(random.uniform(0.8, 1.5))
            state, _ncc, _mad = self.g_v.detect_screen_state()
            if state == ScreenState.MATCHMAKING:
                return
            if state not in (ScreenState.RANKED_LEVELS, ScreenState.RANKED_MODES):
                LOGGER.debug("Expected RANKED_LEVELS after clicking Ranked, got %s; aborting", state.name)
                return

        # Step B: RANKED_LEVELS -> scroll if Jade/Throne, then click level
        if state == ScreenState.RANKED_LEVELS:
            if self.st.auto_join_level >= 3:  # jade/throne requires mouse wheel
                wx, wy = self.jitter_target(*Positions.LEVELS[1], 0.35, 0.15)
                for step in self.steps_randomized_move(wx, wy):
                    yield step
                yield ActionStepDelay(random.uniform(0.5, 0.9))
                for step in self.steps_random_wheels(0, 1000):
                    yield step
                yield ActionStepDelay(random.uniform(0.5, 1.0))
            for step in self.steps_randomized_move_click(
                *Positions.LEVELS[self.st.auto_join_level], jitter_x=0.45, jitter_y=0.16
            ):
                yield step
            yield ActionStepDelay(random.uniform(0.8, 1.5))
            state, _ncc, _mad = self.g_v.detect_screen_state()
            if state == ScreenState.MATCHMAKING:
                return
            if state != ScreenState.RANKED_MODES:
                LOGGER.debug("Expected RANKED_MODES after clicking level, got %s; aborting", state.name)
                return

        # Step C: RANKED_MODES -> click mode and verify MATCHMAKING
        if state == ScreenState.RANKED_MODES:
            mode_idx = GAME_MODES.index(self.st.auto_join_mode)
            for step in self.steps_randomized_move_click(
                *Positions.MODES[mode_idx], jitter_x=0.45, jitter_y=0.16
            ):
                yield step
            yield ActionStepDelay(random.uniform(1.0, 1.8))
            final_state, _ncc, _mad = self.g_v.detect_screen_state()
            if final_state == ScreenState.MATCHMAKING:
                LOGGER.info("Confirmed matchmaking queue active.")
            # Brief cooldown while entering matchmaking queue so decide_lobby_action won't re-trigger immediately
            yield ActionStepDelay(random.uniform(3.0, 4.5))
    
    def decide_lobby_action(self):
        """ decide what "lobby action" to execute based on current state."""
        if not self.can_automate(True):
            return
        if self._task:      # Cancel if randomized interval not reached
            if time.time() - self._task.last_exe_time < self._next_lobby_delay:                
                return False
            
        if self.ui_state == UiState.NOT_RUNNING:
            pass
        elif self.ui_state == UiState.MAIN_MENU:
            self._next_lobby_delay = self._roll_lobby_retry_delay()
            self.automate_join_game()
        elif self.ui_state == UiState.IN_GAME:
            pass
        elif self.ui_state == UiState.GAME_ENDING:
            self._next_lobby_delay = self._roll_lobby_retry_delay()
            self.automate_end_game()
        else:
            LOGGER.error("Unknow UI state:%s", self.ui_state)
