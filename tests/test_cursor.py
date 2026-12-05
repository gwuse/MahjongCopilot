"""Comprehensive unit & integration tests for humanized cursor trajectories and IdleCursorActor."""

import math
import random
import threading
import time
import types
import unittest
from unittest import mock

# Load real Pillow when available before test_core's optional-stub fallback runs
try:
    import PIL.Image  # noqa: F401
except ImportError:
    pass

# Reuse the optional dependency stubs from test_core so this suite runs standalone too
from tests import test_core  # noqa: F401

from common import mj_helper
from common.utils import UiState
from game.automation import (
    ActionStepClick,
    ActionStepDelay,
    ActionStepMouseDown,
    ActionStepMouseUp,
    ActionStepMove,
    Automation,
    AutomationTask,
)
from game.browser import GameBrowser
from game.cursor import (
    DRAG_THRESHOLD_PX,
    MAX_CLICK_JIGGLE_PX,
    STEP_MS,
    CanvasBounds,
    CursorPhase,
    CursorProfile,
    IdleCursorActor,
    Pt,
    estimate_approach_ms,
    gaussian_jitter,
    generate_approach,
    generate_drag,
    generate_stroke,
    minimum_jerk,
    play_trajectory,
    sample_hold_ms,
    sample_hover_ms,
    sample_idle_rest_ms,
    sample_idle_target,
)


class TestCursorKinematics(unittest.TestCase):
    def test_minimum_jerk_endpoints_monotonicity_and_asymmetry(self):
        self.assertEqual(minimum_jerk(0.0), 0.0)
        self.assertEqual(minimum_jerk(1.0), 1.0)
        self.assertEqual(minimum_jerk(-0.5), 0.0)
        self.assertEqual(minimum_jerk(1.5), 1.0)

        # Strictly monotonic across [0, 1]
        vals = [minimum_jerk(i / 100.0, asymmetry=0.88) for i in range(101)]
        for a, b in zip(vals, vals[1:]):
            self.assertLessEqual(a, b)

        # Velocity is near-zero at start and end, and peaks earlier (< 0.5) when asymmetry < 1
        diffs = [vals[i + 1] - vals[i] for i in range(100)]
        peak_idx = max(range(len(diffs)), key=lambda i: diffs[i])
        self.assertLess(peak_idx, 50)
        self.assertGreater(peak_idx, 25)
        self.assertLess(diffs[0], diffs[peak_idx] / 20.0)
        self.assertLess(diffs[-1], diffs[peak_idx] / 20.0)

    def test_stroke_ends_on_target_and_stays_inside_bounds(self):
        rng = random.Random(101)
        bounds = CanvasBounds.from_viewport(1280, 720)
        for _ in range(200):
            start = Pt(rng.uniform(-30, 1310), rng.uniform(-30, 750))
            end = Pt(rng.uniform(-30, 1310), rng.uniform(-30, 750))
            dur = rng.randint(40, 800)
            pts = generate_stroke(start, end, dur, bounds, rng=rng)
            self.assertGreaterEqual(len(pts), 1)
            self.assertEqual(pts[-1][1], bounds.clamp(end))
            self.assertEqual(pts[-1][0], dur)
            prev_t = -1
            for t_ms, p in pts:
                self.assertGreaterEqual(t_ms, prev_t)
                prev_t = t_ms
                self.assertEqual(p, bounds.clamp(p))

    def test_stroke_has_bell_velocity_and_natural_curvature(self):
        rng = random.Random(202)
        bounds = CanvasBounds.from_viewport(1280, 720)
        start = Pt(150.0, 200.0)
        end = Pt(1050.0, 560.0)
        pts = generate_stroke(start, end, 400, bounds, rng=rng, max_bow_ratio=0.12)
        self.assertEqual(len(pts), 400 // STEP_MS)

        # Bell velocity profile: first and last steps much smaller than peak mid-stroke step
        step_dists = [pts[i + 1][1].dist(pts[i][1]) for i in range(len(pts) - 1)]
        peak = max(step_dists)
        self.assertLess(step_dists[0], peak / 3.0)
        self.assertLess(step_dists[-1], peak / 3.0)

        # Curvature: check perpendicular distance from straight chord across several seeds
        max_devs = []
        dx, dy = end.x - start.x, end.y - start.y
        chord = math.hypot(dx, dy)
        for seed in range(20):
            p_list = generate_stroke(start, end, 400, bounds, rng=random.Random(seed))
            dev = max(abs((p.x - start.x) * dy - (p.y - start.y) * dx) / chord for _, p in p_list)
            max_devs.append(dev)
            self.assertLessEqual(dev, chord * 0.18 + 5.0)
        self.assertGreater(max(max_devs), 10.0)

    def test_zero_length_and_tiny_duration_strokes(self):
        bounds = CanvasBounds.from_viewport(1280, 720)
        p = Pt(400.0, 300.0)
        pts = generate_stroke(p, p, 5, bounds, rng=random.Random(1))
        self.assertEqual(pts, [(5, p)])
        pts_short = generate_stroke(p, Pt(500.0, 300.0), 3, bounds, rng=random.Random(1))
        self.assertEqual(pts_short, [(3, Pt(500.0, 300.0))])

    def test_approach_overshoot_triggers_and_returns_exact_target(self):
        rng = random.Random(303)
        bounds = CanvasBounds.from_viewport(1280, 720)
        profile = CursorProfile(overshoot_prob=0.30)
        start = Pt(200.0, 300.0)
        target = Pt(900.0, 300.0)  # purely +X move so overshoot means max(x) > 900.0

        overshoot_count = 0
        for _ in range(200):
            pts = generate_approach(start, target, 320, bounds, rng=rng, profile=profile, expressive=True)
            self.assertEqual(pts[-1][1], target)
            # Timestamps monotonically non-decreasing
            ts = [t for t, _ in pts]
            self.assertEqual(ts, sorted(ts))
            max_x = max(p.x for _, p in pts)
            if max_x > target.x + 5.0:
                overshoot_count += 1
                self.assertLessEqual(max_x - target.x, 32.0)

        self.assertGreater(overshoot_count, 30)
        self.assertLess(overshoot_count, 100)

    def test_drag_lands_on_target_within_bounds(self):
        rng = random.Random(404)
        bounds = CanvasBounds.from_viewport(1280, 720)
        start = Pt(640.0, 660.0)
        end = Pt(640.0, 360.0)
        pts = generate_drag(start, end, 350, bounds, rng=rng)
        self.assertGreater(len(pts), 10)
        self.assertEqual(pts[-1][1], end)
        for _, p in pts:
            self.assertEqual(p, bounds.clamp(p))

    def test_gaussian_jitter_concentrates_and_respects_hard_bounds(self):
        rng = random.Random(505)
        xs = []
        ys = []
        for _ in range(2000):
            jx, jy = gaussian_jitter(8.0, 4.5, 0.4, 0.2, rng=rng)
            self.assertLessEqual(abs(jx - 8.0), 0.4 + 1e-9)
            self.assertLessEqual(abs(jy - 4.5), 0.2 + 1e-9)
            xs.append(jx - 8.0)
            ys.append(jy - 4.5)
        std_x = math.sqrt(sum(v * v for v in xs) / len(xs))
        # Uniform[-0.4, 0.4] has std ~ 0.231; our truncated Gaussian has std ~ 0.175
        self.assertLess(std_x, 0.20)
        self.assertGreater(std_x, 0.12)

    def test_approach_ms_scales_with_distance_and_brisk_mode(self):
        prof = CursorProfile()
        rng = random.Random(606)
        near_avg = sum(
            estimate_approach_ms(Pt(500, 500), Pt(540, 500), 1280, prof, rng=rng) for _ in range(200)
        ) / 200
        far_avg = sum(
            estimate_approach_ms(Pt(100, 100), Pt(1100, 600), 1280, prof, rng=rng) for _ in range(200)
        ) / 200
        brisk_avg = sum(
            estimate_approach_ms(Pt(100, 100), Pt(1100, 600), 1280, prof, rng=rng, brisk=True) for _ in range(200)
        ) / 200
        self.assertGreater(far_avg, near_avg * 1.4)
        self.assertLess(brisk_avg, far_avg * 0.85)

    def test_right_skewed_hover_and_hold_distributions(self):
        rng = random.Random(707)
        prof = CursorProfile(hover_min_ms=70, hover_max_ms=210, hold_min_ms=55, hold_max_ms=135)
        hovers = sorted(sample_hover_ms(prof, rng=rng) for _ in range(500))
        holds = sorted(sample_hold_ms(prof, rng=rng) for _ in range(500))
        self.assertGreaterEqual(hovers[0], 70)
        self.assertLessEqual(hovers[-1], 210)
        self.assertGreaterEqual(holds[0], 55)
        self.assertLessEqual(holds[-1], 135)
        # Right-skewed => median sits below arithmetic midpoint
        self.assertLess(hovers[len(hovers) // 2], (70 + 210) / 2.0)
        self.assertLess(holds[len(holds) // 2], (55 + 135) / 2.0)


class TestIdleSampling(unittest.TestCase):
    def test_idle_rest_converges_to_phase_active_share(self):
        rng = random.Random(808)
        prof = CursorProfile(own_active=0.45, other_active=0.18)
        for phase, want in ((CursorPhase.OWN, 0.45), (CursorPhase.OTHER, 0.18)):
            moving = 0.0
            total = 0.0
            for _ in range(15_000):
                stroke_ms = 300
                rest = sample_idle_rest_ms(stroke_ms, phase, prof, rng=rng)
                moving += stroke_ms
                total += stroke_ms + rest
            self.assertAlmostEqual(moving / total, want, delta=0.025)

    def test_idle_targets_favour_hand_on_own_turn_and_stay_in_bounds(self):
        rng = random.Random(909)
        prof = CursorProfile()
        bounds = CanvasBounds.from_viewport(1280, 720)
        to_client = lambda x, y: (x * 80.0, y * 80.0)
        cur = Pt(640.0, 360.0)

        own_hand = 0
        other_hand = 0
        for _ in range(1000):
            pt_own, ms_own = sample_idle_target(cur, CursorPhase.OWN, to_client, 1280, 720, prof, rng=rng)
            self.assertEqual(pt_own, bounds.clamp(pt_own))
            self.assertTrue(80 <= ms_own <= 1500)
            if pt_own.y > 600.0:
                own_hand += 1

            pt_oth, ms_oth = sample_idle_target(cur, CursorPhase.OTHER, to_client, 1280, 720, prof, rng=rng)
            self.assertEqual(pt_oth, bounds.clamp(pt_oth))
            self.assertTrue(80 <= ms_oth <= 1500)
            if pt_oth.y > 600.0:
                other_hand += 1

        # OWN favours hand tiles (~70%) vs OTHER (~30%)
        self.assertGreater(own_hand, 600)
        self.assertLess(other_hand, 400)


class TestTrajectoryPlaybackAndIdleActor(unittest.TestCase):
    def test_play_trajectory_coalesces_coarse_timer_and_hits_final_target(self):
        # Simulate coarse 25ms OS timer jumps on an 8ms-spaced 100ms trajectory
        pts = [(i * 8, Pt(float(i * 10), 100.0)) for i in range(1, 13)]
        pts.append((100, Pt(200.0, 100.0)))

        now = [0.0]

        def fake_clock():
            return now[0]

        emitted = []

        def emit(x, y):
            emitted.append((x, y))
            now[0] += 0.025  # advance 25ms per step to simulate coarse sleep overshoot
            return True

        with mock.patch("game.cursor.time.sleep", side_effect=lambda s: now.__setitem__(0, now[0] + max(s, 0.025))):
            done = play_trajectory(pts, emit, clock=fake_clock)

        self.assertTrue(done)
        # Coalesced intermediate points (fewer than all 13), yet ALWAYS landed on final exact target
        self.assertLess(len(emitted), len(pts))
        self.assertEqual(emitted[-1], (200.0, 100.0))

    def test_play_trajectory_cancels_immediately(self):
        pts = [(i * 20, Pt(float(i), 0.0)) for i in range(1, 50)]
        cancel = threading.Event()
        emitted = []

        def emit(x, y):
            emitted.append((x, y))
            if len(emitted) == 2:
                cancel.set()
            return True

        t0 = time.perf_counter()
        completed = play_trajectory(pts, emit, cancel_event=cancel)
        elapsed = time.perf_counter() - t0
        self.assertFalse(completed)
        self.assertEqual(len(emitted), 2)
        self.assertLess(elapsed, 0.25)

    def test_idle_actor_wanders_only_when_allowed_and_preempts_cleanly(self):
        class _MiniBrowser:
            SUPPORTS_HUMAN_CURSOR = True
            width = 1280
            height = 720

            def __init__(self):
                self._pos = (640.0, 360.0)
                self._gen = 0
                self._lock = threading.Lock()
                self.emitted = []

            def is_page_normal(self):
                return True

            def get_mouse_pos(self):
                with self._lock:
                    return self._pos

            def get_cursor_gen(self):
                with self._lock:
                    return self._gen

            def bump_cursor_gen(self):
                with self._lock:
                    self._gen += 1
                    return self._gen

            def mouse_move_point_if_gen(self, x, y, gen):
                with self._lock:
                    if self._gen != gen:
                        return False
                    self._pos = (x, y)
                    self.emitted.append((x, y, gen))
                    return True

        br = _MiniBrowser()
        allow = [False]
        fast_prof = CursorProfile(own_active=0.90, other_active=0.90, speed_min=3.0, speed_max=4.0)
        actor = IdleCursorActor(
            browser=br,
            should_wander=lambda: allow[0],
            to_client_coords=lambda x, y: (x * 80.0, y * 80.0),
            profile=fast_prof,
            rng=random.Random(11),
        )
        actor.start()
        try:
            # Disabled -> zero emitted points
            time.sleep(0.08)
            self.assertEqual(len(br.emitted), 0)

            # Enable wandering + OWN phase -> wakes promptly and emits points
            allow[0] = True
            actor.set_phase(CursorPhase.OWN)
            deadline = time.perf_counter() + 1.5
            while len(br.emitted) < 3 and time.perf_counter() < deadline:
                time.sleep(0.01)
            self.assertGreaterEqual(len(br.emitted), 3)

            # Preempt -> bumps generation and stops all idle emission immediately
            actor.preempt()
            self.assertTrue(actor.is_preempted)
            gen_after = br.get_cursor_gen()
            time.sleep(0.03)
            count_at_preempt = len(br.emitted)
            time.sleep(0.12)
            self.assertEqual(len(br.emitted), count_at_preempt)
            # Stale generation calls are rejected
            self.assertFalse(br.mouse_move_point_if_gen(100.0, 100.0, gen_after - 1))

            # Release -> idle resumes with new generation
            actor.release(post_rest_min_s=0.02, post_rest_max_s=0.04)
            self.assertFalse(actor.is_preempted)
            deadline = time.perf_counter() + 1.5
            while len(br.emitted) <= count_at_preempt and time.perf_counter() < deadline:
                time.sleep(0.01)
            self.assertGreater(len(br.emitted), count_at_preempt)
            self.assertEqual(br.emitted[-1][2], gen_after)
        finally:
            actor.stop(join_timeout=1.0)
            self.assertFalse(actor.is_running())


class _FakePlaywrightMouse:
    def __init__(self, fail_on_move_during_down: bool = False):
        self.events: list[tuple] = []
        self.is_down: bool = False
        self.fail_on_move_during_down = fail_on_move_during_down

    def move(self, x: float, y: float, steps: int = 1):
        if self.fail_on_move_during_down and self.is_down:
            raise RuntimeError("injected mid-click move failure")
        self.events.append(("move", x, y, steps))

    def down(self):
        self.is_down = True
        self.events.append(("down",))

    def up(self):
        self.is_down = False
        self.events.append(("up",))

    def wheel(self, dx: float, dy: float):
        self.events.append(("wheel", dx, dy))


class _FakePlaywrightPage:
    def __init__(self, fail_on_move_during_down: bool = False):
        self.mouse = _FakePlaywrightMouse(fail_on_move_during_down=fail_on_move_during_down)
        self._closed = False

    def is_closed(self):
        return self._closed


class TestBrowserAndAutomationIntegration(unittest.TestCase):
    def test_browser_humanized_move_tracks_pos_and_continues_seamlessly(self):
        br = GameBrowser(1280, 720)
        br.page = _FakePlaywrightPage()

        # First move to (800, 500)
        done1 = threading.Event()
        br._action_mouse_move(800.0, 500.0, 5, done1, duration_ms=64, humanize=True, expressive=True)
        self.assertTrue(done1.is_set())
        moves1 = [e for e in br.page.mouse.events if e[0] == "move"]
        self.assertGreaterEqual(len(moves1), 2)
        self.assertTrue(all(e[3] == 1 for e in moves1))  # single-step smooth points, not linear steps=5
        self.assertEqual(br.get_mouse_pos(), (800.0, 500.0))

        # Second move starts from (800, 500) -> (300, 200)
        br.page.mouse.events.clear()
        done2 = threading.Event()
        br._action_mouse_move(300.0, 200.0, 5, done2, duration_ms=64, humanize=True, expressive=False)
        self.assertTrue(done2.is_set())
        moves2 = [e for e in br.page.mouse.events if e[0] == "move"]
        # First emitted point of move 2 must be close to (800, 500), proving no teleport reset!
        first_pt = Pt(moves2[0][1], moves2[0][2])
        self.assertLess(first_pt.dist(Pt(800.0, 500.0)), 250.0)
        self.assertEqual(br.get_mouse_pos(), (300.0, 200.0))

    def test_browser_move_respects_cancel_event(self):
        br = GameBrowser(1280, 720)
        br.page = _FakePlaywrightPage()
        br._set_mouse_pos(100.0, 100.0)

        cancel = threading.Event()
        cancel.set()
        done = threading.Event()
        br._action_mouse_move(1000.0, 600.0, 5, done, duration_ms=200, humanize=True, cancel_event=cancel)
        self.assertTrue(done.is_set())
        self.assertEqual(len(br.page.mouse.events), 0)
        self.assertEqual(br.get_mouse_pos(), (100.0, 100.0))

    def test_browser_click_jiggle_safe_and_exception_releases_button(self):
        br = GameBrowser(1280, 720)
        br.page = _FakePlaywrightPage()

        jiggle_observed = 0
        for _ in range(30):
            br.page.mouse.events.clear()
            done = threading.Event()
            br._action_mouse_click(50, done, 600.0, 400.0, jiggle=True)
            self.assertTrue(done.is_set())
            self.assertFalse(br.page.mouse.is_down)
            downs = [e for e in br.page.mouse.events if e[0] == "down"]
            ups = [e for e in br.page.mouse.events if e[0] == "up"]
            self.assertEqual(len(downs), 1)
            self.assertEqual(len(ups), 1)
            moves = [e for e in br.page.mouse.events if e[0] == "move"]
            if len(moves) > 1:
                jiggle_observed += 1
                dist = Pt(moves[0][1], moves[0][2]).dist(Pt(moves[1][1], moves[1][2]))
                self.assertLessEqual(dist, MAX_CLICK_JIGGLE_PX + 1e-6)
                self.assertLess(dist, DRAG_THRESHOLD_PX / 10.0)

        # Even if a move throws mid-click while button is down, mouse.up() & finish_event MUST run!
        br_err = GameBrowser(1280, 720)
        br_err.page = _FakePlaywrightPage(fail_on_move_during_down=True)
        done_err = threading.Event()
        with mock.patch("game.browser.random.random", return_value=0.0):
            with self.assertRaises(RuntimeError):
                br_err._action_mouse_click(60, done_err, 600.0, 400.0, jiggle=True)
        self.assertTrue(done_err.is_set())
        self.assertFalse(br_err.page.mouse.is_down)

    def test_steps_randomized_move_has_no_fullscreen_zigzag(self):
        fake_browser = types.SimpleNamespace(width=1280, height=720, is_page_normal=lambda: True)
        fake_settings = types.SimpleNamespace(
            auto_random_move=True,
            auto_idle_move=False,
            auto_dahai_drag=False,
            delay_random_lower=0.4,
            delay_random_upper=1.0,
            auto_retry_interval=1.5,
        )
        with mock.patch("game.automation.GameVisual"):
            auto = Automation(fake_browser, fake_settings)

        # Lobby/button clicks (allow_pre_glance=False) must ALWAYS produce a single clean curved move
        for _ in range(50):
            steps = auto.steps_randomized_move(11.5, 2.75)
            moves = [s for s in steps if isinstance(s, ActionStepMove)]
            self.assertEqual(len(moves), 1)

        # Discard moves (allow_pre_glance=True) produce at most 1 nearby pre-glance + target (never 3 full-screen jumps)
        glance_seen = 0
        for _ in range(100):
            steps = auto.steps_randomized_move(7.0, 8.36, allow_pre_glance=True)
            moves = [s for s in steps if isinstance(s, ActionStepMove)]
            self.assertIn(len(moves), (1, 2))
            if len(moves) == 2:
                glance_seen += 1
                dist_px = Pt(moves[0].x, moves[0].y).dist(Pt(moves[1].x, moves[1].y))
                self.assertLess(dist_px, 260.0)
        self.assertGreater(glance_seen, 5)

    def test_automation_task_preempts_only_after_think_delay_and_deducts_approach(self):
        events = []

        class _CursorCapableBrowser:
            SUPPORTS_HUMAN_CURSOR = True
            width = 1280
            height = 720

            def __init__(self):
                self._pos = (640.0, 360.0)
                self._gen = 0

            def is_page_normal(self):
                return True

            def get_mouse_pos(self):
                return self._pos

            def get_cursor_gen(self):
                return self._gen

            def bump_cursor_gen(self):
                self._gen += 1
                return self._gen

            def mouse_move_point_if_gen(self, x, y, gen):
                if gen != self._gen:
                    return False
                self._pos = (x, y)
                return True

            def mouse_move(self, x, y, steps=5, blocking=False, **kwargs):
                events.append(("move", x, y, actor_ref[0].is_preempted))
                self._pos = (x, y)

            def mouse_click(self, delay=80, blocking=False, x=None, y=None, **kwargs):
                events.append(("click", x, y, actor_ref[0].is_preempted))

        br = _CursorCapableBrowser()
        st = types.SimpleNamespace(
            enable_automation=True,
            auto_idle_move=True,
            auto_random_move=True,
            auto_dahai_drag=False,
            ai_randomize_choice=0,
            delay_random_lower=0.8,
            delay_random_upper=1.2,
            auto_retry_interval=1.5,
        )
        with mock.patch("game.automation.GameVisual"):
            auto = Automation(br, st)

        actor_ref = [auto.cursor_actor]
        self.assertIsNotNone(auto.cursor_actor)
        try:
            # Verify approach deduction reduces initial think delay strictly below raw delay
            steps = [ActionStepMove(100.0, 660.0), ActionStepClick(80, 100.0, 660.0)]
            est = auto._estimate_initial_approach_sec(steps)
            self.assertGreater(est, 0.08)
            self.assertLess(est, 1.0)

            # Verify AutomationTask does NOT preempt during initial ActionStepDelay,
            # DOES preempt on ActionStepMove/Click, and releases + resets phase in finally.
            auto.set_idle_phase(CursorPhase.OWN)
            preempted_during_delay = []

            task = AutomationTask(
                br,
                "TestTask",
                "verify preemption lifecycle",
                cursor_actor=auto.cursor_actor,
                cursor_profile=auto.cursor_profile,
                on_finish=lambda: auto.set_idle_phase(CursorPhase.OTHER),
            )

            def _gen_steps():
                yield ActionStepDelay(0.03)
                preempted_during_delay.append(auto.cursor_actor.is_preempted)
                yield ActionStepMove(500.0, 650.0)
                yield ActionStepClick(70, 500.0, 650.0)

            task.start_action_steps(_gen_steps(), None)
            task._thread.join(timeout=2.0)

            self.assertEqual(preempted_during_delay, [False])
            self.assertEqual(len(events), 2)
            self.assertTrue(events[0][3])  # preempted on move
            self.assertTrue(events[1][3])  # still preempted on click
            self.assertFalse(auto.cursor_actor.is_preempted)  # released in finally
            self.assertEqual(auto.cursor_actor.phase, CursorPhase.OTHER)
        finally:
            auto.shutdown()

    def test_browser_init_vars_preserves_locks_and_bumps_generation(self):
        br = GameBrowser(1280, 720)
        pos_lock_id = id(br._mouse_pos_lock)
        gen_lock_id = id(br._cursor_gen_lock)
        br._set_mouse_pos(320.0, 240.0)
        gen_before = br.get_cursor_gen()

        br.init_vars()
        self.assertEqual(id(br._mouse_pos_lock), pos_lock_id)
        self.assertEqual(id(br._cursor_gen_lock), gen_lock_id)
        self.assertIsNone(br.get_mouse_pos())
        self.assertGreater(br.get_cursor_gen(), gen_before)

    def test_interrupted_drag_always_releases_mouse_up(self):
        button_events = []

        class _DragBrowser:
            SUPPORTS_HUMAN_CURSOR = True
            width = 1280
            height = 720

            def is_page_normal(self):
                return True

            def get_mouse_pos(self):
                return (640.0, 660.0)

            def get_cursor_gen(self):
                return 0

            def bump_cursor_gen(self):
                return 1

            def mouse_move_point_if_gen(self, x, y, gen):
                return False

            def mouse_down(self, blocking=False, x=None, y=None):
                button_events.append("down")

            def mouse_move(self, x, y, steps=5, blocking=False, cancel_event=None, **kwargs):
                button_events.append("move")
                if cancel_event is not None:
                    cancel_event.set()  # simulate cancellation mid-drag

            def mouse_up(self, blocking=False):
                button_events.append("up")

        br = _DragBrowser()
        task = AutomationTask(br, "DragCancelTest")
        steps = [
            ActionStepMouseDown(640.0, 660.0),
            ActionStepMove(640.0, 360.0, is_drag=True),
            ActionStepMouseUp(),
        ]
        task.start_action_steps(steps, None)
        task._thread.join(timeout=2.0)
        # Even though task aborted right after move, finally MUST have released mouse_up!
        self.assertEqual(button_events, ["down", "move", "up"])

    def test_stale_task_finish_does_not_clobber_new_task_phase(self):
        class _MiniCursorBrowser:
            SUPPORTS_HUMAN_CURSOR = True
            width = 1280
            height = 720

            def is_page_normal(self):
                return True

            def get_mouse_pos(self):
                return (640.0, 360.0)

            def get_cursor_gen(self):
                return 0

            def bump_cursor_gen(self):
                return 1

            def mouse_move_point_if_gen(self, x, y, gen):
                return False

            def mouse_move(self, x, y, steps=5, blocking=False, **kwargs):
                pass

            def mouse_click(self, delay=80, blocking=False, x=None, y=None, **kwargs):
                pass

        br = _MiniCursorBrowser()
        st = types.SimpleNamespace(
            enable_automation=True,
            auto_idle_move=False,
            auto_random_move=False,
            auto_dahai_drag=False,
            ai_randomize_choice=0,
            delay_random_lower=0.5,
            delay_random_upper=0.5,
            auto_retry_interval=1.5,
        )
        with mock.patch("game.automation.GameVisual"):
            auto = Automation(br, st)

        try:
            gi = mj_helper.GameInfo(self_seat=0, my_tehai=['1m', '2m', '3m'], my_tsumohai='9s')
            gs = types.SimpleNamespace(
                get_game_info=lambda: gi,
                last_op_step=1,
                last_reaction_time=0.0,
            )
            action = {'type': mj_helper.MjaiType.DAHAI, 'actor': 0, 'pai': '9s', 'tsumogiri': True}

            # Start Task 1 (in OWN phase), then immediately supersede with Task 2
            self.assertTrue(auto.automate_action(action, gs))
            task1 = auto._task
            gs.last_op_step = 2
            self.assertTrue(auto.automate_action(action, gs))
            task2 = auto._task
            self.assertIsNot(task1, task2)

            # Wait for stopped Task 1 to exit while Task 2 is still in its 0.5s think delay
            task1._thread.join(timeout=1.0)
            self.assertTrue(task2.is_running())
            self.assertEqual(auto.cursor_actor.phase, CursorPhase.OWN)

            # Once Task 2 finishes, phase cleanly transitions back to OTHER
            task2._thread.join(timeout=2.0)
            self.assertEqual(auto.cursor_actor.phase, CursorPhase.OTHER)
        finally:
            auto.shutdown()

    def test_cursor_overlay_renders_and_hides_during_screenshot(self):
        eval_calls = []

        class _EvalPage(_FakePlaywrightPage):
            def evaluate(self, expr):
                eval_calls.append(expr)
                return True

        br = GameBrowser(1280, 720)
        br.page = _EvalPage()
        self.assertFalse(br.is_cursor_overlay_working())

        br._action_start_cursor_overlay()
        self.assertTrue(br.is_cursor_overlay_working())
        cid = br._cursor_canvas_id
        self.assertTrue(cid.startswith("mc_cur_"))

        # Moving mouse emits cursor visual updates
        eval_calls.clear()
        done = threading.Event()
        br._action_mouse_move(400.0, 300.0, 1, done, duration_ms=24, humanize=True)
        self.assertTrue(done.is_set())
        self.assertTrue(any("__mcCursorUpdate" in c for c in eval_calls))

        # _set_overlay_visibility hides/shows BOTH HUD and cursor canvas IDs
        br._canvas_id = "hud_test_id"
        eval_calls.clear()
        br._set_overlay_visibility(False)
        br._set_overlay_visibility(True)
        self.assertEqual(len(eval_calls), 2)
        self.assertIn("hud_test_id", eval_calls[0])
        self.assertIn(cid, eval_calls[0])
        self.assertIn("hidden", eval_calls[0])
        self.assertIn("visible", eval_calls[1])

        # If page DOM loses the canvas (evaluate returns False), _cursor_canvas_id resets for auto-recreation
        br.page.evaluate = lambda _expr: False
        br._render_cursor_marker(100.0, 100.0, "idle")
        self.assertIsNone(br._cursor_canvas_id)

    def test_ranked_levels_and_modes_detect_through_hover_zoom(self):
        import os
        from PIL import Image
        if not hasattr(Image, "open"):
            self.skipTest("Pillow not available")
        from game.img_proc import GameVisual, ScreenState, ROI_SPECS, _zoom_template

        rl_path = os.path.join("resources", "roi", "ranked_levels.png")
        rm_path = os.path.join("resources", "roi", "ranked_modes.png")
        if not (os.path.exists(rl_path) and os.path.exists(rm_path)):
            self.skipTest("ROI templates not present")

        fake_br = types.SimpleNamespace(width=1603, height=900)
        gv = GameVisual(fake_br)

        # Build a synthetic 1603x900 canvas with 1.08x hover-zoomed ranked_levels ROI placed at its box
        rl_spec = next(s for s in ROI_SPECS if s.state == ScreenState.RANKED_LEVELS)
        canvas = Image.new("RGB", (1603, 900), (20, 30, 50))
        rl_tmpl = Image.open(rl_path).convert("RGB")
        hovered = _zoom_template(rl_tmpl, 1.08)
        x1, y1, x2, y2 = rl_spec.box
        bw, bh = int(round((x2 - x1) * 1603)), int(round((y2 - y1) * 900))
        canvas.paste(hovered.resize((bw, bh), Image.Resampling.BILINEAR), (int(x1 * 1603), int(y1 * 900)))

        state, ncc, mad = gv.detect_screen_state_from_image(canvas)
        self.assertEqual(state, ScreenState.RANKED_LEVELS)
        self.assertGreater(ncc, 0.80)
        self.assertLess(mad, 20.0)

        # Same check for 1.08x hover-zoomed ranked_modes -> must NOT confuse with RANKED_LEVELS
        rm_spec = next(s for s in ROI_SPECS if s.state == ScreenState.RANKED_MODES)
        canvas2 = Image.new("RGB", (1603, 900), (20, 30, 50))
        rm_tmpl = Image.open(rm_path).convert("RGB")
        hovered2 = _zoom_template(rm_tmpl, 1.08)
        x1, y1, x2, y2 = rm_spec.box
        bw, bh = int(round((x2 - x1) * 1603)), int(round((y2 - y1) * 900))
        canvas2.paste(hovered2.resize((bw, bh), Image.Resampling.BILINEAR), (int(x1 * 1603), int(y1 * 900)))

        state2, ncc2, mad2 = gv.detect_screen_state_from_image(canvas2)
        self.assertEqual(state2, ScreenState.RANKED_MODES)
        self.assertGreaterEqual(ncc2, 0.70)
        self.assertLess(mad2, 30.0)

    def test_build_launch_env_suppresses_google_api_key_infobar(self):
        from game.browser import _build_launch_env

        env = _build_launch_env({"PATH": "/usr/bin", "GOOGLE_API_KEY": ""})
        self.assertEqual(env["GOOGLE_API_KEY"], "no")
        self.assertEqual(env["GOOGLE_DEFAULT_CLIENT_ID"], "no")
        self.assertEqual(env["GOOGLE_DEFAULT_CLIENT_SECRET"], "no")
        self.assertEqual(env["PATH"], "/usr/bin")

        # Explicit non-empty values are preserved
        custom = _build_launch_env({"GOOGLE_API_KEY": "custom-key"})
        self.assertEqual(custom["GOOGLE_API_KEY"], "custom-key")
        self.assertEqual(custom["GOOGLE_DEFAULT_CLIENT_ID"], "no")

    def test_window_sync_eliminates_bottom_black_bar_and_handles_hidpi_and_clamp(self):
        class _FakeCDP:
            def __init__(self, outer_w, outer_h, chrome_w=16, chrome_h=88, state="normal", max_inner_h=2000):
                self.outer_w = outer_w
                self.outer_h = outer_h
                self.chrome_w = chrome_w
                self.chrome_h = chrome_h
                self.state = state
                self.max_inner_h = max_inner_h
                self.set_calls = []

            @property
            def inner_w(self):
                return self.outer_w - self.chrome_w

            @property
            def inner_h(self):
                return self.outer_h - self.chrome_h

            def send(self, method, params=None):
                if method == "Browser.getWindowForTarget":
                    return {
                        "windowId": 1,
                        "bounds": {
                            "width": self.outer_w,
                            "height": self.outer_h,
                            "windowState": self.state,
                        },
                    }
                if method == "Browser.setWindowBounds":
                    b = params["bounds"]
                    self.set_calls.append(dict(b))
                    self.outer_w = b["width"]
                    self.outer_h = min(b["height"], self.max_inner_h + self.chrome_h)
                    return {}
                raise AssertionError(f"Unexpected CDP method {method}")

        class _ViewportPage(_FakePlaywrightPage):
            def __init__(self, cdp, dpr=1.25):
                super().__init__()
                self.cdp = cdp
                self.dpr = dpr
                self.evals = []

            def evaluate(self, expr):
                self.evals.append(expr)
                if "visualViewport" in expr:
                    return [self.cdp.inner_w, self.cdp.inner_h, self.dpr, 1.0]
                if "innerWidth" in expr:
                    return [self.cdp.inner_w, self.cdp.inner_h]
                return True

        # Scenario 1: 44px bottom black bar after infobar disappears (1280x764) at 125% Windows DPI
        cdp = _FakeCDP(outer_w=1280 + 16, outer_h=764 + 88, chrome_w=16, chrome_h=88)
        br = GameBrowser(1280, 720)
        br.page = _ViewportPage(cdp, dpr=1.25)
        br._cdp_session = cdp
        br._canvas_id = "hud_1"
        br._cursor_canvas_id = "cur_1"

        # Tick 1: syncs live size & sets baseline DPR (no false zoom warning!), waits for stability before snap
        br._sync_viewport_and_window()
        self.assertAlmostEqual(br.zoomlevel_check, 1.0, places=5)
        self.assertEqual((br.width, br.height), (1280, 764))
        self.assertEqual(len(cdp.set_calls), 0)

        # Tick 2: stable non-16:9 -> snaps outer window so inner viewport becomes exact 1280x720!
        br._sync_viewport_and_window()
        self.assertEqual(len(cdp.set_calls), 1)
        self.assertEqual(cdp.set_calls[0], {"width": 1280 + 16, "height": 720 + 88})
        self.assertEqual((br.width, br.height), (1280, 720))

        # Subsequent tick at exact 16:9 -> no redundant resize!
        br._sync_viewport_and_window()
        self.assertEqual(len(cdp.set_calls), 1)

        # Actual browser Ctrl+ zoom (1.25 -> 1.50) IS detected by zoomlevel_check
        br.page.dpr = 1.50
        br._sync_viewport_and_window()
        self.assertAlmostEqual(br.zoomlevel_check, 1.20, places=3)

        # Scenario 2: Maximized window must NOT be un-maximized / resized
        cdp_max = _FakeCDP(outer_w=1920 + 16, outer_h=1000 + 88, state="maximized")
        br_max = GameBrowser(1280, 720)
        br_max.page = _ViewportPage(cdp_max, dpr=1.0)
        br_max._cdp_session = cdp_max
        br_max._sync_viewport_and_window()
        br_max._sync_viewport_and_window()
        self.assertEqual(len(cdp_max.set_calls), 0)
        self.assertEqual((br_max.width, br_max.height), (1920, 1000))

        # Scenario 3: OS clamps screen height below ideal_h -> falls back to fitting width to 16:9!
        cdp_clamp = _FakeCDP(outer_w=1400 + 16, outer_h=700 + 88, max_inner_h=700)
        br_clamp = GameBrowser(1280, 720)
        br_clamp.page = _ViewportPage(cdp_clamp, dpr=1.0)
        br_clamp._cdp_session = cdp_clamp
        br_clamp._sync_viewport_and_window()
        br_clamp._sync_viewport_and_window()
        self.assertEqual(br_clamp.height, 700)
        self.assertEqual(br_clamp.width, int(round(700 * 16.0 / 9.0)))

    def test_physical_mouse_yield_ignores_synthetic_and_pauses_idle_cursor(self):
        br = GameBrowser(1280, 720)
        br.page = _FakePlaywrightPage()

        # 1. Synthetic moves rounded to integer pixels must NOT trigger physical yield
        br._record_synthetic_move(800.4, 512.7)
        br._set_mouse_pos(800.4, 512.7)
        gen_before = br.get_cursor_gen()
        self.assertFalse(br._process_page_mouse_events([{"t": "move", "x": 800, "y": 513}]))
        self.assertFalse(br.is_physical_mouse_yielding())
        self.assertEqual(br.get_cursor_gen(), gen_before)

        # Synthetic button/wheel events within window must NOT trigger physical yield
        br._record_synthetic_button()
        br._record_synthetic_wheel()
        self.assertFalse(br._process_page_mouse_events([
            {"t": "down", "x": 800, "y": 513},
            {"t": "wheel", "x": 800, "y": 513},
        ]))
        self.assertFalse(br.is_physical_mouse_yielding())

        # 2. Real physical mouse move far from synthetic points triggers yield, bumps gen & syncs pos
        detected = br._process_page_mouse_events([{"t": "move", "x": 220, "y": 310}])
        self.assertTrue(detected)
        self.assertTrue(br.is_physical_mouse_yielding())
        self.assertGreater(br.get_cursor_gen(), gen_before)
        self.assertEqual(br.get_mouse_pos(), (220.0, 310.0))

        # Idle move points are dropped while yielding even if generation matched
        cur_gen = br.get_cursor_gen()
        br.page.mouse.events.clear()
        br._action_mouse_move_point_if_gen(900.0, 650.0, cur_gen)
        self.assertEqual(len(br.page.mouse.events), 0)
        self.assertEqual(br.get_mouse_pos(), (220.0, 310.0))

        # 3. mouseleave trims long yield down to leave cap so idle resumes promptly after leaving window
        now = time.perf_counter()
        with br._mouse_pos_lock:
            br._physical_yield_until = now + 10.0
        br._process_page_mouse_events([{"t": "leave"}], now=now)
        with br._mouse_pos_lock:
            self.assertLessEqual(br._physical_yield_until, now + br._physical_yield_leave_cap + 1e-6)

        # 4. IdleCursorActor respects is_physical_mouse_yielding() and pauses completely while yielding
        with br._mouse_pos_lock:
            br._physical_yield_until = time.perf_counter() + 5.0
        actor = IdleCursorActor(
            browser=br,
            should_wander=lambda: True,
            to_client_coords=lambda x, y: (x * 80.0, y * 80.0),
            profile=CursorProfile(own_active=0.95, other_active=0.95),
            rng=random.Random(7),
        )
        self.assertFalse(actor._can_step())
        with br._mouse_pos_lock:
            br._physical_yield_until = 0.0
        self.assertTrue(actor._can_step())

        # 5. _poll_physical_mouse installs monitor, drains events, and re-installs after page reload
        eval_returns = [True, [{"t": "move", "x": 350, "y": 420}], None, True]
        class _PollPage(_FakePlaywrightPage):
            def evaluate(self, _expr):
                return eval_returns.pop(0) if eval_returns else []

        br2 = GameBrowser(1280, 720)
        br2.page = _PollPage()
        self.assertFalse(br2._poll_physical_mouse())  # installs monitor
        self.assertIsNotNone(br2._input_mon_key)
        self.assertTrue(br2._poll_physical_mouse())   # drains physical move -> yields & syncs pos
        self.assertEqual(br2.get_mouse_pos(), (350.0, 420.0))
        self.assertTrue(br2.is_physical_mouse_yielding())
        old_key = br2._input_mon_key
        self.assertFalse(br2._poll_physical_mouse())  # None -> page reloaded -> re-installs with new key
        self.assertIsNotNone(br2._input_mon_key)
        self.assertNotEqual(br2._input_mon_key, old_key)


if __name__ == "__main__":
    unittest.main()
