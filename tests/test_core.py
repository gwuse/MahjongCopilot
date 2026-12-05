"""Unit tests for core MahjongCopilot modules.

Runs with stdlib unittest (`python -m unittest discover -s tests`) even when
optional runtime dependencies (numpy, playwright, mitmproxy, protobuf, PIL, etc.)
are not installed in the active Python environment.
"""

import hashlib
import json
import math
import os
import sys
import tempfile
import types
import unittest
import zipfile
from unittest import mock


def _ensure_optional_stubs():
    """Install lightweight stubs for optional third-party deps if unavailable."""
    if 'numpy' not in sys.modules:
        try:
            import numpy  # noqa: F401
        except ImportError:
            np_mod = types.ModuleType('numpy')

            class _FInfo:
                eps = sys.float_info.epsilon

            class _FakeArray(list):
                @property
                def size(self):
                    return len(self)

                def __truediv__(self, other):
                    return _FakeArray([x / other for x in self])

                def __itruediv__(self, other):
                    return _FakeArray([x / other for x in self])

                def __sub__(self, other):
                    return _FakeArray([x - other for x in self])

            np_mod.finfo = lambda _t: _FInfo()
            np_mod.abs = abs
            np_mod.array = lambda arr, dtype=float: _FakeArray([dtype(x) for x in arr])
            np_mod.max = max
            np_mod.exp = lambda arr: _FakeArray([math.exp(x) for x in arr])
            np_mod.sum = sum
            sys.modules['numpy'] = np_mod

    for mod_name in (
        'requests',
        'requests.exceptions',
        'cryptography',
        'cryptography.x509',
        'cryptography.hazmat',
        'cryptography.hazmat.backends',
        'google',
        'google.protobuf',
        'google.protobuf.json_format',
        'PIL',
        'playwright',
        'playwright._impl',
        'playwright._impl._errors',
        'playwright.sync_api',
        'torch',
        'torch.nn',
        'torch.nn.functional',
        'torch.nn.utils',
        'torch.nn.utils.rnn',
        'torch.distributions',
        'mitmproxy',
        'mitmproxy.http',
        'mitmproxy.options',
        'mitmproxy.tools',
        'mitmproxy.tools.dump',
    ):
        if mod_name not in sys.modules:
            try:
                __import__(mod_name)
            except ImportError:
                sys.modules[mod_name] = types.ModuleType(mod_name)

    # Populate minimal attributes expected at import time by project modules
    req_exc = sys.modules['requests.exceptions']
    if not hasattr(req_exc, 'ConnectionError'):
        req_exc.ConnectionError = type('ConnectionError', (Exception,), {})
    if not hasattr(req_exc, 'ReadTimeout'):
        req_exc.ReadTimeout = type('ReadTimeout', (Exception,), {})
    if not hasattr(sys.modules['requests'], 'exceptions'):
        sys.modules['requests'].exceptions = req_exc
    if not hasattr(sys.modules['requests'], 'RequestException'):
        sys.modules['requests'].RequestException = type('RequestException', (Exception,), {})
    if not hasattr(sys.modules['requests'], 'Response'):
        sys.modules['requests'].Response = object

    crypto_backends = sys.modules['cryptography.hazmat.backends']
    if not hasattr(crypto_backends, 'default_backend'):
        crypto_backends.default_backend = lambda: None
    if not hasattr(sys.modules['cryptography'], 'x509'):
        sys.modules['cryptography'].x509 = sys.modules['cryptography.x509']

    pb_jf = sys.modules['google.protobuf.json_format']
    if not hasattr(pb_jf, 'MessageToDict'):
        pb_jf.MessageToDict = lambda obj, **kwargs: {}
    if not hasattr(pb_jf, 'ParseDict'):
        pb_jf.ParseDict = lambda d, obj: obj

    if 'liqi_proto' not in sys.modules:
        try:
            import liqi_proto.liqi_pb2  # noqa: F401
        except Exception:
            pkg = types.ModuleType('liqi_proto')
            pb2 = types.ModuleType('liqi_proto.liqi_pb2')
            pkg.liqi_pb2 = pb2
            sys.modules['liqi_proto'] = pkg
            sys.modules['liqi_proto.liqi_pb2'] = pb2

    pil = sys.modules['PIL']
    if not hasattr(pil, 'Image'):
        try:
            import PIL.Image  # noqa: F401
            import PIL.ImageChops  # noqa: F401
            import PIL.ImageStat  # noqa: F401
        except ImportError:
            class _DummyImage:
                Image = object
            pil.Image = _DummyImage
            pil.ImageChops = object
            pil.ImageStat = object

    pw_err = sys.modules['playwright._impl._errors']
    if not hasattr(pw_err, 'TargetClosedError'):
        pw_err.TargetClosedError = type('TargetClosedError', (Exception,), {})
    pw_sync = sys.modules['playwright.sync_api']
    for attr in ('sync_playwright', 'BrowserContext', 'Page'):
        if not hasattr(pw_sync, attr):
            setattr(pw_sync, attr, object)

    torch_mod = sys.modules['torch']
    if not hasattr(torch_mod, 'Tensor'):
        torch_mod.Tensor = object
    if not hasattr(torch_mod, 'nn'):
        torch_mod.nn = sys.modules['torch.nn']
    if not hasattr(torch_mod.nn, 'Module'):
        torch_mod.nn.Module = object
    if not hasattr(torch_mod.nn, 'functional'):
        torch_mod.nn.functional = sys.modules['torch.nn.functional']
    if not hasattr(torch_mod.nn, 'ReLU'):
        torch_mod.nn.__getattr__ = lambda _name: object
    torch_rnn = sys.modules['torch.nn.utils.rnn']
    for attr in ('pack_padded_sequence', 'pad_sequence'):
        if not hasattr(torch_rnn, attr):
            setattr(torch_rnn, attr, lambda *a, **kw: None)
    torch_dist = sys.modules['torch.distributions']
    for attr in ('Normal', 'Categorical'):
        if not hasattr(torch_dist, attr):
            setattr(torch_dist, attr, object)

    if not hasattr(sys.modules['mitmproxy.http'], 'HTTPFlow'):
        sys.modules['mitmproxy.http'].HTTPFlow = object
    if not hasattr(sys.modules['mitmproxy.tools.dump'], 'DumpMaster'):
        sys.modules['mitmproxy.tools.dump'].DumpMaster = object
    if not hasattr(sys.modules['mitmproxy'], 'options'):
        sys.modules['mitmproxy'].options = sys.modules['mitmproxy.options']

    if 'libriichi' not in sys.modules:
        try:
            import libriichi  # noqa: F401
        except Exception:
            lr = types.ModuleType('libriichi')
            lr.consts = types.SimpleNamespace(
                OBS_SHAPE=(1012, 34),
                ACTION_SPACE=46,
                GRP_SIZE=7,
                ORACLE_OBS_SHAPE=(1012, 34),
            )
            sys.modules['libriichi'] = lr


_ensure_optional_stubs()

# Now import project modules under test
import liqi  # noqa: E402
from common import mj_helper  # noqa: E402
from common import mj_analyzer  # noqa: E402
from common.utils import GameMode  # noqa: E402
from bot.bot import Bot, BotMjai  # noqa: E402
from bot_manager import (  # noqa: E402
    build_hand_indicators,
    format_efficiency_hint,
    annotate_options_efficiency,
    mjai_reaction_2_guide,
    build_annotated_guide,
    format_persistent_tenpai_status,
    format_wall_status,
    redact_sensitive_data,
)
from game.coach import GameCoach  # noqa: E402
from game.game_state import GameState  # noqa: E402
from game.automation import Automation, AutomationTask, ActionStepClick, ActionStepMove, ActionStepDelay, Positions  # noqa: E402
from game.img_proc import ScreenState  # noqa: E402
from updater import Updater, UpdateStatus  # noqa: E402


class DummyBot(Bot):
    """Minimal mock Bot for testing GameState without neural network weights."""
    def __init__(self, react_return=None):
        super().__init__("DummyBot")
        self.react_calls = []
        self.batch_calls = []
        self.react_return = react_return
        self.raise_on_react = False

    @property
    def supported_modes(self):
        return [GameMode.MJ4P, GameMode.MJ3P]

    def _init_bot_impl(self, mode=GameMode.MJ4P):
        self.mode = mode

    def react(self, input_msg):
        self.react_calls.append(input_msg)
        if self.raise_on_react:
            raise RuntimeError("boom")
        return self.react_return

    def react_batch(self, input_list):
        self.batch_calls.append(list(input_list))
        if self.raise_on_react:
            raise RuntimeError("boom")
        return self.react_return


class TestLiqiCodec(unittest.TestCase):
    def test_xor_encode_decode_roundtrip(self):
        payload = b"hello majsoul protobuf payload 12345"
        encoded = liqi.encode(payload)
        self.assertNotEqual(encoded, payload)
        self.assertEqual(liqi.decode(encoded), payload)

    def test_varint_roundtrip(self):
        for val in (0, 1, 127, 128, 300, 16384, 2**28 - 1):
            encoded = liqi.toVarint(val)
            decoded, end_pos = liqi.parseVarint(encoded, 0)
            self.assertEqual(decoded, val)
            self.assertEqual(end_pos, len(encoded))

    def test_protobuf_block_roundtrip(self):
        blocks = [
            {'id': 1, 'type': 'string', 'data': b'.lq.FastTest.authGame'},
            {'id': 2, 'type': 'varint', 'data': 42},
        ]
        raw = liqi.toProtobuf(blocks)
        parsed = liqi.fromProtobuf(raw)
        self.assertEqual(len(parsed), 2)
        self.assertEqual(parsed[0]['id'], 1)
        self.assertEqual(parsed[0]['data'], b'.lq.FastTest.authGame')
        self.assertEqual(parsed[1]['id'], 2)
        self.assertEqual(parsed[1]['data'], 42)


class TestMjHelper(unittest.TestCase):
    def test_tile_conversion(self):
        self.assertEqual(mj_helper.cvt_ms2mjai('0m'), '5mr')
        self.assertEqual(mj_helper.cvt_ms2mjai('7z'), 'C')
        self.assertEqual(mj_helper.cvt_ms2mjai('3p'), '3p')
        self.assertEqual(mj_helper.cvt_mjai2ms('5pr'), '0p')
        self.assertEqual(mj_helper.cvt_mjai2ms('E'), '1z')

    def test_sort_mjai_tiles(self):
        tiles = ['C', '5m', '5mr', '1m', 'E']
        self.assertEqual(mj_helper.sort_mjai_tiles(tiles), ['1m', '5mr', '5m', 'E', 'C'])

    def test_meta_to_options(self):
        # Enable bits 0 ('1m') and 27 ('E')
        mask_bits = (1 << 0) | (1 << 27)
        meta = {'q_values': [1.0, 3.0], 'mask_bits': mask_bits}
        opts = mj_helper.meta_to_options(meta, is_3p=False)
        self.assertEqual(opts[0][0], 'E')
        self.assertEqual(opts[1][0], '1m')
        self.assertAlmostEqual(opts[0][1] + opts[1][1], 1.0, places=6)


class TestGameState(unittest.TestCase):
    def _start_4p_game(self, bot, seat_index=0):
        gs = GameState(bot)
        gs.input({
            'type': liqi.MsgType.REQ,
            'method': liqi.LiqiMethod.authGame,
            'data': {'accountId': 100 + seat_index},
        })
        gs.input({
            'type': liqi.MsgType.RES,
            'method': liqi.LiqiMethod.authGame,
            'data': {
                'gameConfig': {'meta': {'modeId': 12}},
                'seatList': [100, 101, 102, 103],
            },
        })
        return gs

    def test_new_round_east_and_snapshot_isolation(self):
        bot = DummyBot(react_return={'type': mj_helper.MjaiType.DAHAI, 'actor': 0, 'pai': '9s', 'tsumogiri': True})
        gs = self._start_4p_game(bot, seat_index=0)
        gs.input({
            'type': liqi.MsgType.NOTIFY,
            'method': liqi.LiqiMethod.ActionPrototype,
            'data': {
                'step': 1,
                'name': liqi.LiqiAction.NewRound,
                'data': {
                    'chang': 0,
                    'ju': 0,
                    'ben': 0,
                    'liqibang': 0,
                    'doras': ['1m'],
                    'scores': [25000, 25000, 25000, 25000],
                    'tiles': ['1m', '2m', '3m', '4m', '5m', '6m', '7m', '8m', '9m', '1p', '2p', '3p', '8s', '9s'],
                    'operation': {'seat': 0, 'operationList': [{'type': 1}]},
                },
            },
        })
        gi = gs.get_game_info()
        self.assertEqual(len(gi.my_tehai), 13)
        self.assertEqual(gi.my_tsumohai, '9s')
        # Mutating returned snapshot must not mutate internal state
        gi.my_tehai.append('C')
        self.assertEqual(len(gs.get_game_info().my_tehai), 13)

    def test_hule_exact_match(self):
        bot = DummyBot()
        gs = self._start_4p_game(bot)
        # Ensure substring like 'Hule' does not accidentally match 'ActionHule'
        res = gs.input({
            'type': liqi.MsgType.NOTIFY,
            'method': liqi.LiqiMethod.ActionPrototype,
            'data': {'step': 2, 'name': 'Hule', 'data': {}},
        })
        self.assertIsNone(res)

    def test_is_bot_calculating_resets_on_exception(self):
        bot = DummyBot()
        gs = self._start_4p_game(bot)
        with self.assertRaises(RuntimeError):
            gs.input({
                'type': liqi.MsgType.NOTIFY,
                'method': liqi.LiqiMethod.authGame,
                'data': {},
            })
        self.assertFalse(gs.is_bot_calculating)

    def test_sync_game_uses_batch_and_resets_flag(self):
        bot = DummyBot(react_return={'type': mj_helper.MjaiType.DAHAI, 'actor': 0, 'pai': '9s', 'tsumogiri': True})
        gs = self._start_4p_game(bot, seat_index=0)
        bot.react_calls.clear()
        bot.batch_calls.clear()

        fake_sync_msgs = [
            {
                'type': liqi.MsgType.NOTIFY,
                'method': liqi.LiqiMethod.ActionPrototype,
                'data': {
                    'step': 1,
                    'name': liqi.LiqiAction.NewRound,
                    'data': {
                        'chang': 0, 'ju': 0, 'ben': 0, 'liqibang': 0,
                        'doras': ['1m'], 'scores': [25000, 25000, 25000, 25000],
                        'tiles': ['1m', '2m', '3m', '4m', '5m', '6m', '7m', '8m', '9m', '1p', '2p', '3p', '8s', '9s'],
                        'operation': {'seat': 0, 'operationList': [{'type': 1}]},
                    },
                },
            },
            {
                'type': liqi.MsgType.NOTIFY,
                'method': liqi.LiqiMethod.ActionPrototype,
                'data': {
                    'step': 2,
                    'name': liqi.LiqiAction.DiscardTile,
                    'data': {'seat': 0, 'tile': '9s', 'moqie': True, 'isLiqi': False},
                },
            },
        ]
        with mock.patch.object(liqi.LiqiProto, 'parse_syncGame', return_value=fake_sync_msgs):
            gs.ms_sync_game({'gameRestore': {'actions': []}})

        self.assertFalse(gs.is_ms_syncing)
        # All sync events should be flushed in a single batch call
        self.assertEqual(len(bot.batch_calls), 1)
        self.assertEqual(len(bot.react_calls), 0)

    def test_display_reaction_persists_until_next_or_end_kyoku(self):
        rec_a = {'type': mj_helper.MjaiType.DAHAI, 'actor': 0, 'pai': '9s', 'tsumogiri': True}
        bot = DummyBot(react_return=rec_a)
        gs = self._start_4p_game(bot, seat_index=0)

        # Turn 1: AI outputs rec_a
        gs.input({
            'type': liqi.MsgType.NOTIFY,
            'method': liqi.LiqiMethod.ActionPrototype,
            'data': {
                'step': 1,
                'name': liqi.LiqiAction.NewRound,
                'data': {
                    'chang': 0, 'ju': 0, 'ben': 0, 'liqibang': 0,
                    'doras': ['1m'], 'scores': [25000, 25000, 25000, 25000],
                    'tiles': ['1m', '2m', '3m', '4m', '5m', '6m', '7m', '8m', '9m', '1p', '2p', '3p', '8s', '9s'],
                    'operation': {'seat': 0, 'operationList': [{'type': 1}]},
                },
            },
        })
        self.assertEqual(gs.get_pending_reaction(), rec_a)
        self.assertEqual(gs.get_display_reaction(), rec_a)

        # Subsequent action with no new AI reaction: pending clears, display persists!
        bot.react_return = None
        gs.input({
            'type': liqi.MsgType.NOTIFY,
            'method': liqi.LiqiMethod.ActionPrototype,
            'data': {
                'step': 2,
                'name': liqi.LiqiAction.DiscardTile,
                'data': {'seat': 0, 'tile': '9s', 'moqie': True, 'isLiqi': False},
            },
        })
        self.assertIsNone(gs.get_pending_reaction())
        self.assertEqual(gs.get_display_reaction(), rec_a)

        # Next AI recommendation replaces display_reaction
        rec_b = {'type': mj_helper.MjaiType.DAHAI, 'actor': 0, 'pai': '8s', 'tsumogiri': False}
        bot.react_return = rec_b
        gs.input({
            'type': liqi.MsgType.NOTIFY,
            'method': liqi.LiqiMethod.ActionPrototype,
            'data': {
                'step': 3,
                'name': liqi.LiqiAction.DealTile,
                'data': {'seat': 0, 'tile': '1z', 'operation': {'seat': 0, 'operationList': [{'type': 1}]}},
            },
        })
        self.assertEqual(gs.get_pending_reaction(), rec_b)
        self.assertEqual(gs.get_display_reaction(), rec_b)

        # End of round clears display_reaction
        gs.input({
            'type': liqi.MsgType.NOTIFY,
            'method': liqi.LiqiMethod.ActionPrototype,
            'data': {'step': 4, 'name': liqi.LiqiAction.NoTile, 'data': {}},
        })
        self.assertIsNone(gs.get_pending_reaction())
        self.assertIsNone(gs.get_display_reaction())


class TestBotMjaiClone(unittest.TestCase):
    def test_reach_preview_uses_clone_when_available(self):
        class _FakeLibBot:
            def __init__(self):
                self.received = []

            def clone(self):
                c = _FakeLibBot()
                c.received = list(self.received)
                return c

            def react(self, msg_str):
                msg = json.loads(msg_str)
                self.received.append(msg)
                if msg['type'] == mj_helper.MjaiType.TSUMO:
                    return json.dumps({'type': mj_helper.MjaiType.REACH, 'actor': 0})
                if msg['type'] == mj_helper.MjaiType.REACH:
                    return json.dumps({'type': mj_helper.MjaiType.DAHAI, 'actor': 0, 'pai': '1m', 'tsumogiri': False})
                return None

        bot = BotMjai("Test")
        bot.seat = 0
        bot.mjai_bot = _FakeLibBot()

        reaction = bot.react({'type': mj_helper.MjaiType.TSUMO, 'actor': 0, 'pai': '1m'})
        self.assertEqual(reaction['type'], mj_helper.MjaiType.REACH)
        self.assertEqual(reaction['reach_dahai']['pai'], '1m')
        # Because clone() was used, the real bot must NOT have mutated state or set ignore flag
        self.assertFalse(bot.ignore_next_turn_self_reach)
        self.assertEqual(len(bot.mjai_bot.received), 1)


class TestAutomation(unittest.TestCase):
    def _make_automation(self, width, height):
        fake_browser = types.SimpleNamespace(width=width, height=height, is_page_normal=lambda: True)
        fake_settings = types.SimpleNamespace(
            ai_randomize_choice=1,
            auto_random_move=False,
            auto_dahai_drag=False,
            delay_random_lower=0.5,
            delay_random_upper=1.0,
        )
        with mock.patch('game.automation.GameVisual'):
            return Automation(fake_browser, fake_settings)

    def test_to_client_coords_aspect_ratios(self):
        # Standard 16:9 (1280x720): scale=80, no offset
        auto_16_9 = self._make_automation(1280, 720)
        self.assertEqual(auto_16_9.to_client_coords(8, 4.5), (640.0, 360.0))
        self.assertEqual(auto_16_9.to_client_coords(0, 0), (0.0, 0.0))

        # Ultrawide (1920x720): height-limited, scale=80, pillarbox offset_x=(1920-1280)/2=320
        auto_wide = self._make_automation(1920, 720)
        self.assertEqual(auto_wide.to_client_coords(0, 0), (320.0, 0.0))
        self.assertEqual(auto_wide.to_client_coords(16, 9), (1600.0, 720.0))

        # 4:3 (1280x960): width-limited, scale=80, letterbox offset_y=(960-720)/2=120
        auto_4_3 = self._make_automation(1280, 960)
        self.assertEqual(auto_4_3.to_client_coords(0, 0), (0.0, 120.0))
        self.assertEqual(auto_4_3.to_client_coords(16, 9), (1280.0, 840.0))

    def test_randomize_action_handles_empty_options(self):
        auto = self._make_automation(1280, 720)
        gi = mj_helper.GameInfo(my_tsumohai='1m')
        action = {'type': mj_helper.MjaiType.DAHAI, 'actor': 0, 'pai': '1m', 'meta_options': []}
        self.assertEqual(auto.randomize_action(action, gi), action)

        action_no_tiles = {'type': mj_helper.MjaiType.DAHAI, 'actor': 0, 'pai': '1m', 'meta_options': [('none', 1.0)]}
        self.assertEqual(auto.randomize_action(action_no_tiles, gi), action_no_tiles)

    def test_randomize_action_levels_0_and_5(self):
        auto = self._make_automation(1280, 720)
        gi = mj_helper.GameInfo(my_tsumohai='1m')
        action = {
            'type': mj_helper.MjaiType.DAHAI,
            'actor': 0,
            'pai': '1m',
            'meta_options': [('1m', 0.98), ('2m', 0.01), ('3m', 0.01), ('4m', 0.001)],
        }

        # Level 0: strictly top-1
        auto.st.ai_randomize_choice = 0
        for _ in range(20):
            self.assertEqual(auto.randomize_action(action, gi)['pai'], '1m')

        # Level 5: completely uniform among top 3 ('1m', '2m', '3m'), never '4m'
        auto.st.ai_randomize_choice = 5
        counts = {'1m': 0, '2m': 0, '3m': 0}
        with mock.patch('random.random', side_effect=[0.1, 0.5, 0.9]):
            for _ in range(3):
                chosen = auto.randomize_action(action, gi)['pai']
                self.assertIn(chosen, counts)
                counts[chosen] += 1
        self.assertEqual(counts, {'1m': 1, '2m': 1, '3m': 1})

    def test_move_click_attaches_explicit_coords(self):
        auto = self._make_automation(1280, 720)
        xs, ys = set(), set()
        for _ in range(10):
            steps = auto.steps_randomized_move_click(11.5, 2.75, jitter_x=0.22, jitter_y=0.12)
            moves = [s for s in steps if isinstance(s, ActionStepMove)]
            clicks = [s for s in steps if isinstance(s, ActionStepClick)]
            self.assertEqual(len(clicks), 1)
            # Final move lands on the exact same jittered target as the atomic click
            self.assertAlmostEqual(moves[-1].x, clicks[0].x)
            self.assertAlmostEqual(moves[-1].y, clicks[0].y)
            self.assertLessEqual(abs(clicks[0].x - 11.5 * 80.0), 0.22 * 80.0 + 1e-6)
            self.assertLessEqual(abs(clicks[0].y - 2.75 * 80.0), 0.12 * 80.0 + 1e-6)
            xs.add(round(clicks[0].x, 2))
            ys.add(round(clicks[0].y, 2))
        self.assertGreater(len(xs), 1)
        self.assertGreater(len(ys), 1)

    def test_end_game_iter_skips_click_when_main_menu_appears_mid_move(self):
        auto = self._make_automation(1280, 720)
        # First check -> GAMEOVER_CONFIRM; re-check right before click -> MAIN_MENU -> must NOT click!
        auto.g_v.detect_screen_state = mock.Mock(side_effect=[
            (ScreenState.GAMEOVER_CONFIRM, 0.99, 1.0),
            (ScreenState.MAIN_MENU, 0.98, 2.0),
            (ScreenState.MAIN_MENU, 0.98, 2.0),
        ])
        steps = list(auto._end_game_iter())
        clicks = [s for s in steps if isinstance(s, ActionStepClick)]
        self.assertEqual(len(clicks), 0)

    def test_end_game_iter_clicks_through_button_hover_unknown(self):
        auto = self._make_automation(1280, 720)
        # First check -> GAMEOVER_CONFIRM; hovering the gold button causes UNKNOWN -> MUST still click!
        auto.g_v.detect_screen_state = mock.Mock(side_effect=[
            (ScreenState.GAMEOVER_CONFIRM, 0.95, 5.0),
            (ScreenState.UNKNOWN, 0.39, 41.0),
            (ScreenState.MAIN_MENU, 0.97, 5.0),
        ])
        steps = list(auto._end_game_iter())
        clicks = [s for s in steps if isinstance(s, ActionStepClick)]
        self.assertEqual(len(clicks), 1)

    def test_end_game_iter_handles_reward_popup_and_subpage_back(self):
        auto = self._make_automation(1280, 720)
        auto.g_v.detect_screen_state = mock.Mock(side_effect=[
            (ScreenState.GAMEOVER_REWARD, 0.99, 0.5),
            (ScreenState.SUBPAGE_BACK, 0.99, 0.5),
            (ScreenState.SUBPAGE_BACK, 0.99, 0.5),  # mid-move re-verify
            (ScreenState.MAIN_MENU, 0.99, 1.0),
        ])
        steps = list(auto._end_game_iter())
        clicks = [s for s in steps if isinstance(s, ActionStepClick)]
        self.assertEqual(len(clicks), 2)
        # 1st click: center safe area (~8.0 * 80 = 640); 2nd click: top-left back arrow (~0.72 * 80 = 58)
        self.assertAlmostEqual(clicks[0].x, 8.0 * 80.0, delta=0.65 * 80.0)
        self.assertAlmostEqual(clicks[1].x, 0.72 * 80.0, delta=0.12 * 80.0)

    def test_join_game_iter_aborts_if_left_main_menu_after_countdown(self):
        auto = self._make_automation(1280, 720)
        auto.st.auto_join_level = 0
        auto.st.auto_join_mode = '4E'
        auto.st.auto_join_delay_lower = 0.0
        auto.st.auto_join_delay_upper = 0.0
        # Sees main menu initially, then user left main menu during countdown -> must NOT click
        auto.g_v.detect_screen_state = mock.Mock(side_effect=[
            (ScreenState.MAIN_MENU, 0.98, 2.0),
            (ScreenState.UNKNOWN, 0.10, 80.0),
        ])
        steps = list(auto._join_game_iter())
        clicks = [s for s in steps if isinstance(s, ActionStepClick)]
        self.assertEqual(len(clicks), 0)

    def test_join_game_iter_skips_when_already_matchmaking_and_closes_modals(self):
        auto = self._make_automation(1280, 720)
        auto.st.auto_join_level = 2
        auto.st.auto_join_mode = '3E'
        auto.st.auto_join_delay_lower = 0.0
        auto.st.auto_join_delay_upper = 0.0
        # Already in matchmaking -> 0 clicks!
        auto.g_v.detect_screen_state = mock.Mock(return_value=(ScreenState.MATCHMAKING, 0.99, 1.0))
        self.assertEqual([s for s in auto._join_game_iter() if isinstance(s, ActionStepClick)], [])

        # Closed-loop happy path: MODAL_ACTIVITY -> MAIN_MENU -> RANKED_LEVELS -> RANKED_MODES -> MATCHMAKING
        auto.g_v.detect_screen_state = mock.Mock(side_effect=[
            (ScreenState.MODAL_ACTIVITY, 0.99, 1.0),
            (ScreenState.MODAL_ACTIVITY, 0.99, 1.0),  # re-verify before dismiss
            (ScreenState.MAIN_MENU, 0.99, 1.0),       # Phase 1 done
            (ScreenState.MAIN_MENU, 0.99, 1.0),       # Phase 3 re-verify after countdown
            (ScreenState.RANKED_LEVELS, 0.99, 1.0),   # after clicking Ranked
            (ScreenState.RANKED_MODES, 0.99, 1.0),    # after clicking Gold
            (ScreenState.MATCHMAKING, 0.99, 1.0),     # confirmed matchmaking!
        ])
        clicks = [s for s in auto._join_game_iter() if isinstance(s, ActionStepClick)]
        self.assertEqual(len(clicks), 4)  # dismiss modal + Ranked + Gold + 3E


class TestUpdaterSecurity(unittest.TestCase):
    def test_version_comparison(self):
        u = Updater("https://example.com")
        u.local_version = "0.1.9"
        u.web_version = "0.1.10"
        self.assertTrue(u.is_webversion_newer())
        u.web_version = "0.1.9"
        self.assertFalse(u.is_webversion_newer())

    def test_verify_sha256(self):
        with tempfile.NamedTemporaryFile(delete=False) as tf:
            tf.write(b"mahjong-copilot-test")
            path = tf.name
        try:
            expected = hashlib.sha256(b"mahjong-copilot-test").hexdigest()
            self.assertTrue(Updater.verify_sha256(path, expected))
            self.assertFalse(Updater.verify_sha256(path, "0" * 64))
        finally:
            os.remove(path)

    def test_unzip_blocks_zip_slip(self):
        u = Updater("https://example.com")
        with tempfile.TemporaryDirectory() as tmpdir:
            zip_path = os.path.join(tmpdir, "evil.zip")
            with zipfile.ZipFile(zip_path, 'w') as zf:
                zf.writestr("../../outside.txt", "pwned")
            with self.assertRaises(ValueError):
                u.unzip_file(zip_path)

    def test_start_update_blocks_non_frozen(self):
        u = Updater("https://example.com")
        with mock.patch.object(sys, 'frozen', False, create=True):
            with self.assertRaises(RuntimeError):
                u.start_update()

    def test_upstream_overwrite_protection_and_downgrade_guard(self):
        u_blocked = Updater("https://update.mjcopilot.com")
        self.assertTrue(u_blocked.is_upstream_blocked())
        u_blocked.check_update()
        self.assertEqual(u_blocked.update_status, UpdateStatus.BLOCKED)
        u_blocked.prepare_update()
        self.assertEqual(u_blocked.update_status, UpdateStatus.BLOCKED)
        with mock.patch.object(sys, 'frozen', True, create=True):
            with self.assertRaises(RuntimeError):
                u_blocked.start_update()

        u_allowed = Updater("https://update.mjcopilot.com", allow_upstream_update=True)
        self.assertFalse(u_allowed.is_upstream_blocked())
        u_allowed.local_version = "0.7.0"
        u_allowed.web_version = "0.6.0"
        u_allowed.prepare_update()
        self.assertEqual(u_allowed.update_status, UpdateStatus.ERROR)
        with mock.patch.object(sys, 'frozen', True, create=True):
            with self.assertRaises(RuntimeError):
                u_allowed.start_update()


class TestMjAnalyzer(unittest.TestCase):
    def test_shanten_standard_chiitoi_kokushi(self):
        # Complete 14-tile hand (agari -> -1)
        agari = ['1m', '2m', '3m', '4p', '5p', '6p', '7s', '8s', '9s', '1s', '1s', '1s', 'E', 'E']
        self.assertEqual(mj_analyzer.calc_shanten(agari), -1)

        # Tenpai 13-tile ryanmen wait (2m 3m -> 1m/4m)
        tenpai = ['2m', '3m', '4p', '5p', '6p', '7s', '8s', '9s', '1s', '1s', '1s', 'E', 'E']
        self.assertEqual(mj_analyzer.calc_shanten(tenpai), 0)

        # Seven Pairs tenpai (6 pairs + 1 single)
        chiitoi = ['1m', '1m', '3m', '3m', '5p', '5p', '7p', '7p', '2s', '2s', 'E', 'E', 'C']
        self.assertEqual(mj_analyzer.calc_shanten(chiitoi), 0)

        # Kokushi tenpai (12 unique terminals/honors + 1 pair)
        kokushi = ['1m', '9m', '1p', '9p', '1s', '9s', 'E', 'S', 'W', 'N', 'P', 'F', 'F']
        self.assertEqual(mj_analyzer.calc_shanten(kokushi), 0)

    def test_ukeire_and_analyze_discard(self):
        hand14 = ['2m', '3m', '4p', '5p', '6p', '7s', '8s', '9s', '1s', '1s', '1s', 'E', 'E', 'C']
        eff = mj_analyzer.analyze_discard(hand14, 'C')
        self.assertIsNotNone(eff)
        self.assertEqual(eff['shanten'], 0)
        # Waits on 1m (4) and 4m (4) = 8 remaining
        self.assertEqual(eff['ukeire_total'], 8)

    def test_evaluate_defense(self):
        vis = [0] * 34
        vis[mj_analyzer.TILE_TO_INDEX['2m']] = 4  # 4x 2m visible -> 1m is kabe
        defense = mj_analyzer.evaluate_defense(
            tiles=['4p', '1p', '1m', '5s'],
            riichi_safe_sets=[{'4p'}],
            visible_counts=vis,
        )
        self.assertEqual(defense['4p'], ('genbutsu', '现'))
        self.assertEqual(defense['1m'], ('kabe', '壁'))
        self.assertEqual(defense['1p'], ('suji', '筋'))
        self.assertNotIn('5s', defense)

    def test_3p_ukeire_excludes_2m_to_8m_and_defense_filters_manzu(self):
        # 13-tile 1-shanten hand with isolated 1m/9m: in 4P, 2m/3m/7m/8m improve shanten; in 3P they don't exist
        hand13 = ['1m', '9m', '4p', '5p', '6p', '7s', '8s', '9s', '1s', '1s', '1s', 'E', 'E']
        sh4, tiles4, tot4 = mj_analyzer.calc_ukeire(hand13, is_3p=False)
        sh3, tiles3, tot3 = mj_analyzer.calc_ukeire(hand13, is_3p=True)
        self.assertEqual(sh4, sh3)
        tile_names4 = {t for t, _ in tiles4}
        tile_names3 = {t for t, _ in tiles3}
        self.assertTrue({'2m', '3m', '7m', '8m'} & tile_names4)
        self.assertFalse({'2m', '3m', '4m', '5m', '6m', '7m', '8m'} & tile_names3)
        self.assertLess(tot3, tot4)

        # In 3P, 1m/9m cannot be suji or kabe via 2m-8m
        vis = [0] * 34
        vis[mj_analyzer.TILE_TO_INDEX['2m']] = 4
        def3 = mj_analyzer.evaluate_defense(
            tiles=['1m', '1p'],
            riichi_safe_sets=[{'4m', '4p'}],
            visible_counts=vis,
            is_3p=True,
        )
        self.assertNotIn('1m', def3)
        self.assertEqual(def3['1p'], ('suji', '筋'))


class TestGameCoachAndIndicators(unittest.TestCase):
    def test_coach_agreement_blunder_and_replay_export(self):
        coach = GameCoach()
        gi = mj_helper.GameInfo(bakaze='E', kyoku=1, honba=0, my_tehai=['1m', '2m', '3m'], my_tsumohai='9s')
        coach.record_mjai_event({'type': 'start_game', 'id': 0})

        # Decision 1: player agrees with AI
        coach.set_pending_decision(
            {'type': mj_helper.MjaiType.DAHAI, 'pai': '9s', 'meta_options': [('9s', 0.90), ('1m', 0.10)]},
            gi,
        )
        rec1 = coach.evaluate_player_action(mj_helper.MjaiType.DAHAI, '9s')
        self.assertTrue(rec1.agreed)
        self.assertFalse(rec1.is_blunder)

        # Decision 2: player commits a blunder (chooses 2% tile vs 85% AI top)
        coach.set_pending_decision(
            {'type': mj_helper.MjaiType.DAHAI, 'pai': '9s', 'meta_options': [('9s', 0.85), ('1m', 0.02)]},
            gi,
        )
        rec2 = coach.evaluate_player_action(mj_helper.MjaiType.DAHAI, '1m')
        self.assertFalse(rec2.agreed)
        self.assertTrue(rec2.is_blunder)
        self.assertIsNotNone(coach.last_blunder_alert)
        self.assertAlmostEqual(coach.agreement_rate, 0.5)

        # Add 5 more blunders and verify get_recent_blunders keeps the 5 most recent persistently
        for i in range(5):
            gi_i = mj_helper.GameInfo(bakaze='E', kyoku=i + 2, honba=0, my_tehai=['1m', '2m', '3m'], my_tsumohai='9s')
            coach.set_pending_decision(
                {'type': mj_helper.MjaiType.DAHAI, 'pai': '9s', 'meta_options': [('9s', 0.90), ('1m', 0.01)]},
                gi_i,
            )
            coach.evaluate_player_action(mj_helper.MjaiType.DAHAI, '1m')
        recent = coach.get_recent_blunders(5)
        self.assertEqual(len(recent), 5)
        self.assertIn('[E6-0]', recent[-1])
        self.assertNotIn('[E1-0]', recent[0])
        self.assertIn('ΔQ=', recent[-1])
        status_text = coach.get_status_line(5)
        self.assertEqual(status_text.count('⚠'), 5)
        self.assertIn('AI评分:', status_text)
        self.assertIn('一致:', status_text)
        self.assertIn('恶手:', status_text)

        with tempfile.TemporaryDirectory() as tmpdir:
            paths = coach.save_replay_and_review(GameMode.MJ4P, seat=0, output_dir=tmpdir)
            self.assertIsNotNone(paths)
            replay_path, review_path = paths
            self.assertTrue(os.path.isfile(replay_path))
            self.assertTrue(os.path.isfile(review_path))
            with open(review_path, 'r', encoding='utf-8') as f:
                content = f.read()
            self.assertIn('AI评分:', content)
            self.assertIn('均偏ΔQ:', content)
            self.assertIn('AI一致率: 14.3%', content)
            self.assertIn('[恶手]', content)

    def test_coach_q_loss_rating_and_mistake_ranking(self):
        coach = GameCoach()
        gi = mj_helper.GameInfo(bakaze='E', kyoku=1, honba=0, my_tehai=['1m', '2m', '3m'], my_tsumohai='9s')

        # 1) Mild 50% vs 45% divergence: small ΔQ, high single-move score, tagged [分歧]
        coach.set_pending_decision(
            {'type': mj_helper.MjaiType.DAHAI, 'pai': '9s', 'meta_options': [('9s', 0.50), ('1m', 0.45), ('2m', 0.05)]},
            gi,
        )
        rec_mild = coach.evaluate_player_action(mj_helper.MjaiType.DAHAI, '1m')
        self.assertFalse(rec_mild.is_blunder)
        self.assertLess(rec_mild.q_loss, 0.2)
        self.assertGreater(rec_mild.score, 0.94)

        # 2) Inaccuracy: 75% vs 24% -> larger Δp (51%), but moderate ΔQ (~1.14), NOT blunder
        coach.set_pending_decision(
            {'type': mj_helper.MjaiType.DAHAI, 'pai': '9s', 'meta_options': [('9s', 0.75), ('2m', 0.24), ('1m', 0.01)]},
            gi,
        )
        rec_inacc = coach.evaluate_player_action(mj_helper.MjaiType.DAHAI, '2m')
        self.assertFalse(rec_inacc.is_blunder)
        self.assertGreaterEqual(rec_inacc.q_loss, coach.INACCURACY_Q_LOSS_THRESHOLD)

        # 3) Blunder: 50% vs 1% -> smaller Δp (49%), but huge ΔQ (~3.91), MUST rank #1 above 75%->24%
        coach.set_pending_decision(
            {'type': mj_helper.MjaiType.DAHAI, 'pai': '9s', 'meta_options': [('9s', 0.50), ('2m', 0.49), ('1m', 0.01)]},
            gi,
        )
        rec_blunder = coach.evaluate_player_action(mj_helper.MjaiType.DAHAI, '1m')
        self.assertTrue(rec_blunder.is_blunder)
        self.assertGreater(rec_blunder.q_loss, rec_inacc.q_loss)

        # 4) Exact raw q_values lookup from meta
        # mask_bits: bit 0 ('1m') and bit 1 ('2m') => 0b11 = 3
        coach.set_pending_decision(
            {
                'type': mj_helper.MjaiType.DAHAI,
                'pai': '1m',
                'meta': {'q_values': [1.2, -0.8], 'mask_bits': 3},
                'meta_options': [('1m', 0.88), ('2m', 0.12)],
            },
            gi,
        )
        rec_raw_q = coach.evaluate_player_action(mj_helper.MjaiType.DAHAI, '2m')
        self.assertAlmostEqual(rec_raw_q.q_loss, 2.0, places=5)
        self.assertTrue(rec_raw_q.is_blunder)

        summary = coach.build_review_summary(top_n=5)
        idx_blunder_1pct = summary.find('实际: 切🀇1m(1%)')
        idx_inacc_24pct = summary.find('实际: 切🀈2m(24%)')
        self.assertGreater(idx_blunder_1pct, 0)
        self.assertGreater(idx_inacc_24pct, idx_blunder_1pct)
        self.assertIn('[微瑕]', summary)
        self.assertIn('[分歧]', summary)
        self.assertIn('[恶手]', summary)

        status_line = coach.get_status_line().splitlines()[0]
        self.assertRegex(status_line, r'^AI评分: \d+\.\d \| 一致: \d+\.\d%\(\d+/\d+\) \| 恶手: \d+$')

    def test_hand_indicators_and_efficiency_hint(self):
        gi = mj_helper.GameInfo(
            bakaze='E', kyoku=1, honba=0,
            my_tehai=['2m', '3m', '4p', '5p', '6p', '7s', '8s', '9s', '1s', '1s', '1s', 'E', 'E'],
            my_tsumohai='C',
            riichi_safe_sets=[{'4p'}],
        )
        reaction = {
            'type': mj_helper.MjaiType.DAHAI,
            'pai': 'C',
            'meta_options': [('C', 0.92), ('2m', 0.05)],
        }
        hint = format_efficiency_hint(reaction, gi)
        self.assertIn('听牌', hint)
        self.assertIn('1m(4)', hint)
        self.assertIn('4m(4)', hint)
        self.assertIn('进张8枚', hint)

        _guide, opts = mjai_reaction_2_guide(reaction, 3)
        annotated = annotate_options_efficiency(reaction, opts, gi)
        self.assertEqual(len(annotated), 2)
        self.assertIn('听', annotated[0][2])
        self.assertIn('1m(4)', annotated[0][2])
        self.assertIn('1向', annotated[1][2])

        indicators = build_hand_indicators(reaction, gi, lambda x, y: (x * 80.0, y * 80.0), 80.0)
        by_tile = {item['tile']: item for item in indicators}
        self.assertTrue(by_tile['C']['is_best'])
        self.assertAlmostEqual(by_tile['C']['prob'], 0.92)
        self.assertEqual(by_tile['4p']['badge'], '现')

    def test_next_game_delay_is_randomized_in_bounds(self):
        fake_browser = types.SimpleNamespace(width=1280, height=720, is_page_normal=lambda: True)
        fake_settings = types.SimpleNamespace(auto_join_delay_lower=2.0, auto_join_delay_upper=6.0, auto_retry_interval=1.5)
        with mock.patch('game.automation.GameVisual'):
            auto = Automation(fake_browser, fake_settings)
        samples = [auto.get_next_game_delay() for _ in range(20)]
        self.assertTrue(all(2.0 <= s <= 6.0 for s in samples))
        self.assertGreater(max(samples) - min(samples), 0.1)

    def test_entropy_and_right_skewed_delay(self):
        h_obvious = Automation.calc_decision_entropy([('1m', 0.99), ('2m', 0.01)])
        h_split2 = Automation.calc_decision_entropy([('1m', 0.50), ('2m', 0.50)])
        h_split3 = Automation.calc_decision_entropy([('1m', 0.34), ('2m', 0.33), ('3m', 0.33)])
        self.assertLess(h_obvious, 0.1)
        self.assertGreater(h_split2, 0.55)
        self.assertAlmostEqual(h_split3, 1.0, places=2)

        fake_browser = types.SimpleNamespace(width=1280, height=720, is_page_normal=lambda: True)
        fake_settings = types.SimpleNamespace(
            delay_random_lower=0.5, delay_random_upper=1.5, auto_retry_interval=1.5,
        )
        with mock.patch('game.automation.GameVisual'):
            auto = Automation(fake_browser, fake_settings)
        gi = mj_helper.GameInfo(self_seat=0, my_tsumohai='9s')
        obvious_action = {'type': mj_helper.MjaiType.DAHAI, 'pai': '9s', 'meta_options': [('9s', 0.99), ('1m', 0.01)]}
        hard_action = {'type': mj_helper.MjaiType.DAHAI, 'pai': '9s', 'meta_options': [('9s', 0.34), ('1m', 0.33), ('2p', 0.33)]}
        avg_obvious = sum(auto.get_delay(obvious_action, gi) for _ in range(150)) / 150
        avg_hard = sum(auto.get_delay(hard_action, gi) for _ in range(150)) / 150
        self.assertGreater(avg_hard, avg_obvious + 0.5)

    def test_auto_join_guardrails_and_end_rank_parsing(self):
        fake_browser = types.SimpleNamespace(width=1280, height=720, is_page_normal=lambda: True)
        fake_settings = types.SimpleNamespace(
            auto_join_game=True,
            auto_join_max_games=4,
            auto_join_stop_bad_streak=2,
            auto_join_rest_every=2,
            auto_join_rest_minutes_lower=0.1,
            auto_join_rest_minutes_upper=0.2,
            auto_retry_interval=1.5,
        )
        with mock.patch('game.automation.GameVisual'):
            auto = Automation(fake_browser, fake_settings)

        # Match 1: 1st place -> streak=0, no rest yet
        self.assertIsNone(auto.record_match_result(1, 3))
        self.assertEqual(auto.auto_games_played, 1)
        self.assertEqual(auto.auto_bad_streak, 0)
        self.assertFalse(auto._pending_long_rest)

        # Match 2: 3rd/3 (last) -> streak=1, periodic rest scheduled
        self.assertIsNone(auto.record_match_result(3, 3))
        self.assertEqual(auto.auto_bad_streak, 1)
        self.assertTrue(auto._pending_long_rest)

        # Match 3: 3rd/3 (last again) -> streak=2 -> triggers stop-loss!
        reason = auto.record_match_result(3, 3)
        self.assertIsNotNone(reason)
        self.assertFalse(fake_settings.auto_join_game)
        self.assertIn('风控停机', auto.get_guardrail_status())

        # Max games trigger after reset
        fake_settings.auto_join_game = True
        fake_settings.auto_join_max_games = 2
        auto.reset_auto_join_session()
        self.assertIsNone(auto.record_match_result(1, 3))
        reason2 = auto.record_match_result(2, 3)
        self.assertIsNotNone(reason2)
        self.assertFalse(fake_settings.auto_join_game)

        # GameState parses final rank and ignores enterGame/syncGame REQ quietly
        gs = GameState(DummyBot())
        gs.seat = 2
        self.assertIsNone(gs.input({'type': liqi.MsgType.REQ, 'method': liqi.LiqiMethod.enterGame, 'data': {}}))
        gs.ms_game_end_results({
            'result': {'players': [{'seat': 1}, {'seat': 2}, {'seat': 0}]}
        })
        self.assertEqual(gs.last_game_rank, 2)
        self.assertEqual(gs.last_game_player_count, 3)

    def test_game_state_lock_not_held_during_bot_inference(self):
        import threading
        import time

        in_react = threading.Event()
        allow_finish = threading.Event()

        class BlockingBot(DummyBot):
            def react_batch(self, input_list):
                in_react.set()
                allow_finish.wait(timeout=3.0)
                return {'type': mj_helper.MjaiType.DAHAI, 'actor': 0, 'pai': '9s'}

        bot = BlockingBot()
        gs = GameState(bot)
        gs.seat = 0
        gs.game_mode = GameMode.MJ4P
        new_round_msg = {
            'type': liqi.MsgType.NOTIFY,
            'method': liqi.LiqiMethod.ActionPrototype,
            'data': {
                'name': liqi.LiqiAction.NewRound,
                'step': 1,
                'data': {
                    'chang': 0,
                    'ju': 0,
                    'ben': 0,
                    'liqibang': 0,
                    'scores': [25000, 25000, 25000, 25000],
                    'doras': ['1m'],
                    'tiles': ['1m', '2m', '3m', '4p', '5p', '6p', '7s', '8s', '9s', '1s', '2s', '3s', '1z', '9s'],
                    'operation': {'seat': 0, 'operationList': [{'type': 1}]},
                },
            },
        }
        worker = threading.Thread(target=gs.input, args=(new_round_msg,))
        worker.start()
        self.assertTrue(in_react.wait(timeout=2.0), "Bot react_batch was not entered")

        # While bot is blocked in inference, GUI reads must NOT block and must see calculating=True
        t0 = time.perf_counter()
        self.assertTrue(gs.is_bot_calculating)
        gi = gs.get_game_info()
        _disp = gs.get_display_reaction()
        _pend = gs.get_pending_reaction()
        elapsed = time.perf_counter() - t0
        self.assertLess(elapsed, 0.2, f"GUI read blocked for {elapsed:.3f}s during bot inference")
        self.assertIsNotNone(gi)
        self.assertEqual(len(gi.my_tehai), 13)

        allow_finish.set()
        worker.join(timeout=2.0)
        self.assertFalse(gs.is_bot_calculating)
        self.assertEqual(gs.get_pending_reaction()['pai'], '9s')

    def test_build_annotated_guide_caches_and_chinitsu_is_fast(self):
        import time

        gi = mj_helper.GameInfo(
            self_seat=0,
            my_tehai=['1p', '2p', '2p', '3p', '3p', '4p', '4p', '5p', '5p', '6p', '6p', '7p', '8p'],
            my_tsumohai='9p',
            visible_counts=[0] * 34,
        )
        reaction = {
            'type': mj_helper.MjaiType.DAHAI,
            'actor': 0,
            'pai': '1p',
            'meta_options': [('1p', 0.55), ('5p', 0.25), ('9p', 0.20)],
        }
        with mock.patch('bot_manager.analyze_discard', wraps=mj_analyzer.analyze_discard) as spy:
            t0 = time.perf_counter()
            g1, opts1 = build_annotated_guide(reaction, reaction, gi, 3)
            dt_first = time.perf_counter() - t0
            self.assertLess(dt_first, 0.5, f"First chinitsu guide took too long: {dt_first:.3f}s")
            first_calls = spy.call_count
            # Top-1 tile ('1p') is shared between header & option 0 -> only 3 unique analyze_discard calls
            self.assertEqual(first_calls, 3)

            # Subsequent 20 polls (50ms GUI + Overlay) must hit cache with 0 extra analyze_discard calls
            for _ in range(20):
                g2, opts2 = build_annotated_guide(reaction, reaction, gi, 3)
                self.assertEqual(g1, g2)
                self.assertEqual(opts1, opts2)
            self.assertEqual(spy.call_count, first_calls)

    def test_long_rest_is_interruptible_and_clears_status(self):
        import time

        fake_browser = types.SimpleNamespace(width=1280, height=720, is_page_normal=lambda: True)
        fake_settings = types.SimpleNamespace(
            enable_automation=True,
            auto_join_game=True,
            auto_join_rest_minutes_lower=1.0,
            auto_join_rest_minutes_upper=1.0,
            auto_join_delay_lower=1.0,
            auto_join_delay_upper=1.0,
            auto_retry_interval=1.5,
        )
        with mock.patch('game.automation.GameVisual') as mock_gv:
            mock_gv.return_value.detect_screen_state.return_value = (ScreenState.MAIN_MENU, 0.99, 1.0)
            auto = Automation(fake_browser, fake_settings)
        auto._pending_long_rest = True

        task = AutomationTask(fake_browser, "Auto_JoinGame", "test rest")
        auto._task = task
        task.start_action_steps(auto._join_game_iter(), None)

        deadline = time.time() + 1.0
        while auto.auto_rest_until <= time.time() and time.time() < deadline:
            time.sleep(0.01)
        self.assertGreater(auto.auto_rest_until, time.time())
        self.assertIn('局间休息', auto.get_guardrail_status())

        # Stopping must wake the 60s wait immediately and clear auto_rest_until
        t0 = time.perf_counter()
        auto.stop_previous()
        task._thread.join(timeout=1.0)
        self.assertFalse(task.is_running())
        self.assertLess(time.perf_counter() - t0, 0.5)
        self.assertEqual(auto.auto_rest_until, 0.0)
        self.assertNotIn('局间休息', auto.get_guardrail_status())

        # Entering a manual game clears previous stop-loss banner
        auto.auto_guardrail_reason = "连吃末位止损 (2局)"
        auto.on_enter_game()
        self.assertEqual(auto.auto_guardrail_reason, "")

    def test_version_comparison_different_segment_counts(self):
        u = Updater("https://example.com")
        u.local_version = "0.7.0"
        u.web_version = "1.0"
        self.assertTrue(u.is_webversion_newer())
        u.local_version = "1.0"
        u.web_version = "0.7.0"
        self.assertFalse(u.is_webversion_newer())

    def test_coach_riichi_declaration_tile_and_post_riichi_tsumogiri(self):
        coach = GameCoach()
        gi_pre = mj_helper.GameInfo(bakaze='E', kyoku=1, honba=0, my_tehai=['1m', '2m', '3m', '9p'], my_tsumohai='1p', self_reached=False)

        # 1. Both declare riichi, same declaration tile -> agreed
        reach_reaction = {
            'type': mj_helper.MjaiType.REACH,
            'actor': 0,
            'meta_options': [('reach', 0.90), ('9p', 0.10)],
            'reach_dahai': {
                'type': mj_helper.MjaiType.DAHAI,
                'actor': 0,
                'pai': '1p',
                'meta_options': [('1p', 0.88), ('9p', 0.05)],
            },
        }
        coach.set_pending_decision(reach_reaction, gi_pre)
        rec_same = coach.evaluate_player_action(mj_helper.MjaiType.REACH, '1p')
        self.assertIsNotNone(rec_same)
        self.assertTrue(rec_same.agreed)
        self.assertFalse(rec_same.is_blunder)

        # 2. Both declare riichi, DIFFERENT declaration tile (5% vs 88%) -> NOT agreed + blunder!
        coach.set_pending_decision(reach_reaction, gi_pre)
        rec_diff = coach.evaluate_player_action(mj_helper.MjaiType.REACH, '9p')
        self.assertIsNotNone(rec_diff)
        self.assertFalse(rec_diff.agreed)
        self.assertTrue(rec_diff.is_blunder)
        self.assertAlmostEqual(rec_diff.ai_prob, 0.88, places=2)
        self.assertAlmostEqual(rec_diff.player_prob, 0.05, places=2)
        self.assertEqual(coach.total_decisions, 2)
        self.assertAlmostEqual(coach.agreement_rate, 0.5)

        # 3. Post-riichi forced tsumogiri (1-option meta or empty meta) -> skipped, does NOT inflate rate
        gi_post = mj_helper.GameInfo(bakaze='E', kyoku=1, honba=0, my_tehai=['1m', '2m', '3m'], my_tsumohai='7s', self_reached=True)
        coach.set_pending_decision(
            {'type': mj_helper.MjaiType.DAHAI, 'pai': '7s', 'tsumogiri': True, 'meta_options': [('7s', 1.0)]},
            gi_post,
        )
        self.assertIsNone(coach.evaluate_player_action(mj_helper.MjaiType.DAHAI, '7s'))
        coach.set_pending_decision(
            {'type': mj_helper.MjaiType.DAHAI, 'pai': '7s', 'tsumogiri': True},
            gi_post,
        )
        self.assertIsNone(coach.evaluate_player_action(mj_helper.MjaiType.DAHAI, '7s'))
        self.assertEqual(coach.total_decisions, 2)
        self.assertAlmostEqual(coach.agreement_rate, 0.5)

        # 4. Post-riichi genuine choice (tsumogiri vs ankan) -> IS counted
        coach.set_pending_decision(
            {'type': mj_helper.MjaiType.DAHAI, 'pai': '7s', 'tsumogiri': True, 'meta_options': [('7s', 0.80), ('kan_select', 0.20)]},
            gi_post,
        )
        rec_choice = coach.evaluate_player_action(mj_helper.MjaiType.DAHAI, '7s')
        self.assertIsNotNone(rec_choice)
        self.assertTrue(rec_choice.agreed)
        self.assertEqual(coach.total_decisions, 3)

    def test_persistent_tenpai_furiten_and_wall_tracking(self):
        # Resting 13-tile tenpai hand waiting on 1m / 4m
        hand13 = ['2m', '3m', '4p', '5p', '6p', '7s', '8s', '9s', '1s', '1s', '1s', 'E', 'E']
        vis = [0] * 34
        vis[mj_analyzer.TILE_TO_INDEX['1m']] = 4  # 1m is dead (0 left)
        vis[mj_analyzer.TILE_TO_INDEX['4m']] = 1  # 4m has 3 left
        info = mj_analyzer.calc_tenpai_info(hand13, vis, furiten_tiles={'1m'})
        self.assertIsNotNone(info)
        self.assertEqual(dict(info['waits']), {'1m': 0, '4m': 3})
        self.assertEqual(info['total_rem'], 3)
        self.assertTrue(info['is_furiten'])  # Even a dead wait in own river triggers furiten!

        gi = mj_helper.GameInfo(
            self_seat=0,
            my_tehai=hand13,
            my_tsumohai=None,
            visible_counts=vis,
            furiten_tiles={'1m'},
            tiles_left=14,
        )
        line, is_fur = format_persistent_tenpai_status(gi)
        self.assertTrue(is_fur)
        self.assertIn('1m(0)', line)
        self.assertIn('4m(3)', line)
        self.assertIn('共3枚', line)
        self.assertIn('⚠振听', line)
        self.assertIn('终盘余牌: 14枚', format_wall_status(gi))

        # GameState tracks tiles_left & temporary vs permanent furiten
        gs = GameState(DummyBot())
        gs.seat = 0
        gs.game_mode = GameMode.MJ4P
        gs.input({
            'type': liqi.MsgType.NOTIFY,
            'method': liqi.LiqiMethod.ActionPrototype,
            'data': {
                'name': liqi.LiqiAction.NewRound,
                'step': 1,
                'data': {
                    'chang': 0, 'ju': 1, 'ben': 0, 'liqibang': 0,
                    'scores': [25000, 25000, 25000, 25000],
                    'doras': ['9p'],
                    'leftTileCount': 69,
                    'tiles': ['2m', '3m', '4p', '5p', '6p', '7s', '8s', '9s', '1s', '1s', '1s', '1z', '1z'],
                },
            },
        })
        self.assertEqual(gs.get_game_info().tiles_left, 69)

        # Opponent discards 4m -> temp furiten
        gs.input({
            'type': liqi.MsgType.NOTIFY,
            'method': liqi.LiqiMethod.ActionPrototype,
            'data': {
                'name': liqi.LiqiAction.DiscardTile,
                'step': 2,
                'data': {'seat': 1, 'tile': '4m', 'moqie': False, 'isLiqi': False},
            },
        })
        self.assertIn('4m', gs.get_game_info().furiten_tiles)

        # Self draws 9s (tiles_left ticks to 68) and discards 9s -> temp furiten cleared, 9s in permanent furiten
        gs.input({
            'type': liqi.MsgType.NOTIFY,
            'method': liqi.LiqiMethod.ActionPrototype,
            'data': {
                'name': liqi.LiqiAction.DealTile,
                'step': 3,
                'data': {'seat': 0, 'tile': '9s', 'leftTileCount': 68},
            },
        })
        self.assertEqual(gs.get_game_info().tiles_left, 68)
        gs.input({
            'type': liqi.MsgType.NOTIFY,
            'method': liqi.LiqiMethod.ActionPrototype,
            'data': {
                'name': liqi.LiqiAction.DiscardTile,
                'step': 4,
                'data': {'seat': 0, 'tile': '9s', 'moqie': True, 'isLiqi': False},
            },
        })
        fur = gs.get_game_info().furiten_tiles
        self.assertNotIn('4m', fur)
        self.assertIn('9s', fur)

    def test_post_riichi_tsumogiri_and_pass_delay_are_brisk(self):
        fake_browser = types.SimpleNamespace(width=1280, height=720, is_page_normal=lambda: True)
        fake_settings = types.SimpleNamespace(
            delay_random_lower=1.0, delay_random_upper=2.0, auto_retry_interval=1.5,
        )
        with mock.patch('game.automation.GameVisual'):
            auto = Automation(fake_browser, fake_settings)
        gi_riichi = mj_helper.GameInfo(self_seat=0, self_reached=True, my_tsumohai='5p')
        tsumogiri_action = {'type': mj_helper.MjaiType.DAHAI, 'pai': '5p', 'tsumogiri': True, 'meta_options': [('5p', 1.0)]}
        for _ in range(50):
            d = auto.get_delay(tsumogiri_action, gi_riichi)
            self.assertLessEqual(d, 0.71)

        # Pass (NONE) with obvious choice has no +0.4s fixed penalty
        pass_action = {'type': mj_helper.MjaiType.NONE, 'meta_options': [('none', 0.98), ('pon', 0.02)]}
        for _ in range(50):
            d_pass = auto.get_delay(pass_action, mj_helper.GameInfo(self_seat=0))
            self.assertLessEqual(d_pass, 2.01)

    def test_redact_sensitive_data(self):
        raw = {
            'id': 5,
            'method': '.lq.Lobby.oauth2Login',
            'data': {
                'accessToken': 'secret-uuid-token',
                'randomKey': 'rand-key-123',
                'device': {'device_id': 'dev-abc', 'os': 'windows'},
                'accountId': 12345,
            },
        }
        redacted = redact_sensitive_data(raw)
        self.assertEqual(redacted['data']['accessToken'], '***')
        self.assertEqual(redacted['data']['randomKey'], '***')
        self.assertEqual(redacted['data']['device']['device_id'], '***')
        self.assertEqual(redacted['data']['device']['os'], 'windows')
        self.assertEqual(redacted['data']['accountId'], 12345)
        # Original dict must not be mutated
        self.assertEqual(raw['data']['accessToken'], 'secret-uuid-token')


if __name__ == '__main__':
    unittest.main()
