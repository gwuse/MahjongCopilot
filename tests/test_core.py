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
from bot_manager import build_hand_indicators, format_efficiency_hint  # noqa: E402
from game.coach import GameCoach  # noqa: E402
from game.game_state import GameState  # noqa: E402
from game.automation import Automation, ActionStepClick, Positions  # noqa: E402
from updater import Updater  # noqa: E402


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
        steps = auto.steps_randomized_move_click(11.5, 2.75)
        clicks = [s for s in steps if isinstance(s, ActionStepClick)]
        self.assertEqual(len(clicks), 1)
        self.assertAlmostEqual(clicks[0].x, 11.5 * 80.0)
        self.assertAlmostEqual(clicks[0].y, 2.75 * 80.0)

    def test_end_game_iter_skips_click_when_main_menu_appears_mid_move(self):
        auto = self._make_automation(1280, 720)
        # First check (after initial delay) -> False; second check (right before click) -> True
        auto.g_v.comp_temp = mock.Mock(side_effect=[(False, 45.0), (True, 12.0)])
        steps = list(auto._end_game_iter())
        clicks = [s for s in steps if isinstance(s, ActionStepClick)]
        self.assertEqual(len(clicks), 0)

    def test_join_game_iter_aborts_if_left_main_menu_after_countdown(self):
        auto = self._make_automation(1280, 720)
        auto.st.auto_join_level = 0
        auto.st.auto_join_mode = '4E'
        auto.st.auto_join_delay_lower = 0.0
        auto.st.auto_join_delay_upper = 0.0
        # Sees main menu initially, then user left main menu during countdown -> must NOT click
        auto.g_v.comp_temp = mock.Mock(side_effect=[(True, 12.0), (False, 50.0)])
        steps = list(auto._join_game_iter())
        clicks = [s for s in steps if isinstance(s, ActionStepClick)]
        self.assertEqual(len(clicks), 0)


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
        status_text = coach.get_status_line(5)
        self.assertEqual(status_text.count('⚠'), 5)

        with tempfile.TemporaryDirectory() as tmpdir:
            paths = coach.save_replay_and_review(GameMode.MJ4P, seat=0, output_dir=tmpdir)
            self.assertIsNotNone(paths)
            replay_path, review_path = paths
            self.assertTrue(os.path.isfile(replay_path))
            self.assertTrue(os.path.isfile(review_path))
            with open(review_path, 'r', encoding='utf-8') as f:
                content = f.read()
            self.assertIn('AI一致率: 14.3%', content)
            self.assertIn('[恶手]', content)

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
        self.assertIn('进张8枚', hint)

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


if __name__ == '__main__':
    unittest.main()
