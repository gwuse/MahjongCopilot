"""Human-like mouse trajectory synthesis and phase-aware idle cursor actor.

Provides two decoupled layers:
1. Pure kinematics & sampling (zero Playwright dependency, deterministic with an explicit RNG):
   - Asymmetric minimum-jerk velocity profile (brisk launch, careful visual settling)
   - Gentle wrist-arc curvature (bow) with session-consistent handedness bias
   - Correlated Ornstein-Uhlenbeck micro-tremor tapered smoothly to zero at endpoints
   - Probabilistic overshoot + corrective submovement for longer approaches
   - Truncated Gaussian target jitter and right-skewed hover/hold timing
   - Phase-aware idle wandering (Own turn favours hand tiles; Other turn mixes hand/table/drift)
2. `IdleCursorActor`:
   - Single background daemon thread driving continuous idle strokes when in-game autoplay is active
   - Generation-guarded immediate preemption when an active automation move/click/drag begins
   - Zero Playwright calls from outside the browser thread (dispatches single points via callback)
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
import math
import random
import threading
import time
from typing import Callable

from common.log_helper import LOGGER

# Nominal interval between trajectory samples (<= 16.6ms 60Hz frame, matching Akagi's 8ms step)
STEP_MS: int = 8

# Majsoul starts a drag after ~20px of movement while the button is held
DRAG_THRESHOLD_PX: float = 20.0
MAX_CLICK_JIGGLE_PX: float = 1.2

# Hand tile 16x9 coordinates mirrored here to avoid circular imports with automation.py
_HAND_TEHAI_X: tuple[float, ...] = (
    2.23125, 3.021875, 3.8125, 4.603125, 5.39375, 6.184375, 6.975,
    7.765625, 8.55625, 9.346875, 10.1375, 10.928125, 11.71875, 12.509375,
)
_HAND_TEHAI_Y: float = 8.3625


class CursorPhase(Enum):
    """Game turn phase driving idle cursor activity and region preferences."""
    OWN = "own"
    OTHER = "other"


@dataclass(frozen=True)
class Pt:
    """2D viewport point in pixels."""
    x: float
    y: float

    def dist(self, other: Pt) -> float:
        return math.hypot(self.x - other.x, self.y - other.y)


@dataclass(frozen=True)
class CanvasBounds:
    """Safe inset rectangle inside the viewport so cursor never hits razor edges."""
    x0: float
    y0: float
    x1: float
    y1: float

    @classmethod
    def from_viewport(cls, width: float, height: float) -> CanvasBounds:
        w = max(1.0, float(width))
        h = max(1.0, float(height))
        inset = min(2.0, w / 4.0, h / 4.0)
        return cls(x0=inset, y0=inset, x1=w - inset, y1=h - inset)

    def clamp(self, pt: Pt) -> Pt:
        cx = min(max(pt.x, self.x0), self.x1)
        cy = min(max(pt.y, self.y0), self.y1)
        return Pt(cx, cy)


@dataclass
class CursorProfile:
    """Session-consistent human motor profile."""
    # Idle / movement speed range in viewport-widths per second
    speed_min: float = 0.55
    speed_max: float = 1.25
    # Base approach duration range (ms) at reference distance (~30% viewport width)
    approach_min_ms: int = 130
    approach_max_ms: int = 360
    # Hover confirmation dwell before clicking (ms)
    hover_min_ms: int = 70
    hover_max_ms: int = 190
    # Mouse button press-to-release hold duration (ms)
    hold_min_ms: int = 55
    hold_max_ms: int = 115
    # Target fraction of time spent moving during Own decision vs Other players' turns
    own_active: float = 0.40
    other_active: float = 0.15
    # Subtle handedness arc bias in [-0.03, 0.03]
    bow_bias: float = 0.0
    # Probability of mild overshoot + correction on longer approaches
    overshoot_prob: float = 0.25
    # Time-warp exponent (< 1.0 => faster acceleration, longer visual settling)
    asymmetry: float = 0.90

    @classmethod
    def random_session_profile(cls, rng: random.Random | None = None) -> CursorProfile:
        """Create a plausible, self-consistent persona for a single session."""
        r = rng or random
        speed_scale = r.uniform(0.85, 1.18)
        approach_scale = r.uniform(0.85, 1.15)
        return cls(
            speed_min=round(0.55 * speed_scale, 3),
            speed_max=round(1.25 * speed_scale, 3),
            approach_min_ms=int(round(130 * approach_scale)),
            approach_max_ms=int(round(360 * approach_scale)),
            hover_min_ms=r.randint(60, 85),
            hover_max_ms=r.randint(165, 220),
            hold_min_ms=r.randint(50, 65),
            hold_max_ms=r.randint(105, 130),
            own_active=round(r.uniform(0.32, 0.48), 3),
            other_active=round(r.uniform(0.11, 0.21), 3),
            bow_bias=round(r.uniform(-0.025, 0.025), 4),
            overshoot_prob=round(r.uniform(0.18, 0.30), 3),
            asymmetry=round(r.uniform(0.86, 0.96), 3),
        )


def minimum_jerk(tau: float, asymmetry: float = 0.92) -> float:
    """Minimum-jerk progress in [0, 1] with optional mild time-warp asymmetry.

    With 0.75 <= asymmetry <= 1.0, both start and end velocities remain strictly 0,
    while peak velocity shifts smoothly toward the first half (fast launch, careful settle).
    """
    if tau <= 0.0:
        return 0.0
    if tau >= 1.0:
        return 1.0
    alpha = min(max(float(asymmetry), 0.75), 1.0)
    u = tau ** alpha
    return u * u * u * (10.0 - 15.0 * u + 6.0 * u * u)


def sample_right_skewed_ms(
    low_ms: float,
    high_ms: float,
    rng: random.Random | None = None,
) -> int:
    """Sample a right-skewed millisecond duration strictly inside [low_ms, high_ms]."""
    r = rng or random
    lo = max(0.0, float(low_ms))
    hi = max(lo, float(high_ms))
    if hi <= lo:
        return int(round(lo))
    z = r.lognormvariate(-0.45, 0.50)
    frac = z / (1.0 + z)
    return int(round(lo + frac * (hi - lo)))


def sample_hover_ms(
    profile: CursorProfile | None = None,
    rng: random.Random | None = None,
    brisk: bool = False,
) -> int:
    """Sample natural pre-click hover dwell duration (ms)."""
    prof = profile or CursorProfile()
    lo = prof.hover_min_ms * (0.70 if brisk else 1.0)
    hi = prof.hover_max_ms * (0.72 if brisk else 1.0)
    return max(30, sample_right_skewed_ms(lo, hi, rng))


def sample_hold_ms(
    profile: CursorProfile | None = None,
    rng: random.Random | None = None,
) -> int:
    """Sample natural mouse button press-to-release hold duration (ms)."""
    prof = profile or CursorProfile()
    return max(35, sample_right_skewed_ms(prof.hold_min_ms, prof.hold_max_ms, rng))


def gaussian_jitter(
    x: float,
    y: float,
    dx: float,
    dy: float,
    x_bounds: tuple[float, float] = (0.05, 15.95),
    y_bounds: tuple[float, float] = (0.05, 8.95),
    rng: random.Random | None = None,
) -> tuple[float, float]:
    """Return target (x, y) perturbed by a truncated 2D Gaussian strictly within ±(dx, dy)."""
    r = rng or random

    def _trunc_gauss(half_width: float) -> float:
        hw = max(0.0, float(half_width))
        if hw <= 0.0:
            return 0.0
        sigma = hw / 2.2
        for _ in range(8):
            val = r.gauss(0.0, sigma)
            if -hw <= val <= hw:
                return val
        return max(-hw, min(hw, r.gauss(0.0, sigma)))

    jx = max(x_bounds[0], min(x_bounds[1], x + _trunc_gauss(dx)))
    jy = max(y_bounds[0], min(y_bounds[1], y + _trunc_gauss(dy)))
    return (jx, jy)


def estimate_approach_ms(
    from_pt: Pt,
    to_pt: Pt,
    viewport_width: float,
    profile: CursorProfile | None = None,
    rng: random.Random | None = None,
    brisk: bool = False,
) -> int:
    """Estimate natural approach duration (ms) scaled by distance (Fitts-like)."""
    r = rng or random
    prof = profile or CursorProfile()
    dist = from_pt.dist(to_pt)
    if dist < 3.0:
        return max(24, min(70, int(round(24.0 + dist * 10.0))))

    base = float(sample_right_skewed_ms(prof.approach_min_ms, prof.approach_max_ms, r))
    ref = max(1.0, 0.30 * float(viewport_width))
    factor = min(max(math.sqrt(dist / ref), 0.55), 1.65)
    ms = base * factor * (0.72 if brisk else 1.0)
    return int(round(min(max(ms, 60.0), 1400.0)))


def generate_stroke(
    from_pt: Pt,
    to_pt: Pt,
    duration_ms: int,
    bounds: CanvasBounds,
    rng: random.Random | None = None,
    *,
    max_bow_ratio: float = 0.12,
    bow_bias: float = 0.0,
    asymmetry: float = 0.92,
    jitter_px: float = 0.45,
) -> list[tuple[int, Pt]]:
    """Generate one smooth curved stroke from `from_pt` to `to_pt`.

    Returns list of `(t_ms, Pt)` spaced by `STEP_MS`. Every point is clamped
    inside `bounds`, and the final point lands strictly on `bounds.clamp(to_pt)`.
    """
    r = rng or random
    dur = max(1, int(duration_ms))
    target = bounds.clamp(to_pt)
    start = bounds.clamp(from_pt)
    dx = target.x - start.x
    dy = target.y - start.y
    dist = math.hypot(dx, dy)

    if dist < 1e-6 or dur < STEP_MS:
        return [(dur, target)]

    steps = max(1, dur // STEP_MS)
    nx = -dy / dist
    ny = dx / dist
    raw_bow_ratio = r.uniform(-max_bow_ratio, max_bow_ratio) + bow_bias
    bow_ratio = min(max(raw_bow_ratio, -0.16), 0.16)
    bow = bow_ratio * dist

    # Correlated Ornstein-Uhlenbeck micro-tremor (avoids jagged white-noise artifacts)
    ou_x = 0.0
    ou_y = 0.0
    tremor_scale = min(jitter_px, max(0.15, dist * 0.0035))

    points: list[tuple[int, Pt]] = []
    for i in range(1, steps + 1):
        tau = i / steps
        t_ms = int(round(dur * tau))
        if i == steps:
            points.append((dur, target))
            break

        s = minimum_jerk(tau, asymmetry=asymmetry)
        arc_offset = bow * math.sin(math.pi * s)
        envelope = math.sin(math.pi * tau)

        ou_x = 0.78 * ou_x + r.gauss(0.0, tremor_scale * 0.45)
        ou_y = 0.78 * ou_y + r.gauss(0.0, tremor_scale * 0.45)
        sub_x = r.uniform(-0.22, 0.22) * envelope
        sub_y = r.uniform(-0.22, 0.22) * envelope

        px = start.x + dx * s + nx * arc_offset + ou_x * envelope + sub_x
        py = start.y + dy * s + ny * arc_offset + ou_y * envelope + sub_y
        points.append((t_ms, bounds.clamp(Pt(px, py))))

    return points


def generate_approach(
    from_pt: Pt,
    to_pt: Pt,
    duration_ms: int,
    bounds: CanvasBounds,
    rng: random.Random | None = None,
    *,
    profile: CursorProfile | None = None,
    allow_overshoot: bool = True,
    expressive: bool = True,
) -> list[tuple[int, Pt]]:
    """Generate a target approach stroke, with probabilistic slight overshoot & correction."""
    r = rng or random
    prof = profile or CursorProfile()
    dur = max(1, int(duration_ms))
    start = bounds.clamp(from_pt)
    target = bounds.clamp(to_pt)
    dist = start.dist(target)

    max_bow = 0.12 if expressive else 0.06
    ov_prob = prof.overshoot_prob if (allow_overshoot and expressive) else (0.08 if allow_overshoot else 0.0)

    if dist > 40.0 and dur >= 120 and r.random() < ov_prob:
        ux = (target.x - start.x) / dist
        uy = (target.y - start.y) / dist
        nx = -uy
        ny = ux
        over = min(28.0, r.uniform(0.02, 0.06) * dist)
        lat = min(8.0, r.uniform(-0.015, 0.015) * dist)
        past = bounds.clamp(Pt(target.x + ux * over + nx * lat, target.y + uy * over + ny * lat))

        main_ms = max(80, int(round(dur * r.uniform(0.78, 0.85))))
        rem_ms = max(24, dur - main_ms)
        pause_ms = r.randint(16, 36) if rem_ms >= 56 else 0
        corr_ms = max(24, rem_ms - pause_ms)

        out = generate_stroke(
            start, past, main_ms, bounds, r,
            max_bow_ratio=max_bow,
            bow_bias=prof.bow_bias,
            asymmetry=prof.asymmetry,
        )
        t_offset = main_ms + pause_ms
        correction = generate_stroke(
            past, target, corr_ms, bounds, r,
            max_bow_ratio=0.05,
            bow_bias=0.0,
            asymmetry=0.95,
            jitter_px=0.25,
        )
        out.extend((t + t_offset, pt) for t, pt in correction)
        return out

    return generate_stroke(
        start, target, dur, bounds, r,
        max_bow_ratio=max_bow,
        bow_bias=prof.bow_bias if expressive else 0.0,
        asymmetry=prof.asymmetry,
    )


def generate_drag(
    from_pt: Pt,
    to_pt: Pt,
    duration_ms: int,
    bounds: CanvasBounds,
    rng: random.Random | None = None,
    *,
    profile: CursorProfile | None = None,
) -> list[tuple[int, Pt]]:
    """Generate a smooth curved tile-drag trajectory (no overshoot, controlled pace)."""
    prof = profile or CursorProfile()
    return generate_stroke(
        from_pt, to_pt, max(90, int(duration_ms)), bounds, rng,
        max_bow_ratio=0.09,
        bow_bias=prof.bow_bias,
        asymmetry=0.95,
        jitter_px=0.35,
    )


def sample_idle_rest_ms(
    stroke_ms: int,
    phase: CursorPhase,
    profile: CursorProfile | None = None,
    rng: random.Random | None = None,
) -> int:
    """Sample exponential rest duration so moving / (moving + rest) converges to active share."""
    r = rng or random
    prof = profile or CursorProfile()
    raw_a = prof.own_active if phase == CursorPhase.OWN else prof.other_active
    a = min(max(float(raw_a), 0.01), 0.95)
    mean = max(1.0, float(stroke_ms)) * (1.0 - a) / a
    u = max(1e-9, r.random())
    rest = -mean * math.log(u)
    return int(round(min(max(rest, 30.0), 14_000.0)))


def sample_idle_target(
    current: Pt,
    phase: CursorPhase,
    to_client_coords: Callable[[float, float], tuple[float, float]],
    viewport_width: float,
    viewport_height: float,
    profile: CursorProfile | None = None,
    rng: random.Random | None = None,
) -> tuple[Pt, int]:
    """Pick the next natural idle destination and stroke duration (ms).

    - `CursorPhase.OWN`: 70% hand-tile region (glancing/weighing discards), 30% small micro-drift.
    - `CursorPhase.OTHER`: 30% hand-tile region, 25% table centre, 45% small micro-drift.
    """
    r = rng or random
    prof = profile or CursorProfile()
    bounds = CanvasBounds.from_viewport(viewport_width, viewport_height)
    roll = r.random()
    hand_share, centre_share = (0.70, 0.0) if phase == CursorPhase.OWN else (0.30, 0.25)

    if roll < hand_share:
        idx = r.randrange(len(_HAND_TEHAI_X))
        lx, ly = gaussian_jitter(
            _HAND_TEHAI_X[idx], _HAND_TEHAI_Y, 0.28, 0.35, rng=r
        )
        cx, cy = to_client_coords(lx, ly)
        target = bounds.clamp(Pt(cx, cy))
    elif roll < hand_share + centre_share:
        lx = r.uniform(5.2, 10.8)
        ly = r.uniform(2.2, 6.0)
        cx, cy = to_client_coords(lx, ly)
        target = bounds.clamp(Pt(cx, cy))
    else:
        angle = r.uniform(0.0, math.tau)
        radius = r.uniform(6.0, 42.0) if phase == CursorPhase.OWN else r.uniform(5.0, 36.0)
        target = bounds.clamp(Pt(current.x + radius * math.cos(angle), current.y + radius * math.sin(angle)))

    lo = max(0.05, min(prof.speed_min, prof.speed_max))
    hi = max(lo, max(prof.speed_min, prof.speed_max))
    speed_px_s = r.uniform(lo, hi) * max(1.0, float(viewport_width))
    dist = current.dist(target)
    stroke_ms = int(round(min(max(dist / speed_px_s * 1000.0, 80.0), 1500.0)))
    return target, stroke_ms


def play_trajectory(
    points: list[tuple[int, Pt]],
    emit_point: Callable[[float, float], bool | None],
    cancel_event: threading.Event | None = None,
    should_abort: Callable[[], bool] | None = None,
    clock: Callable[[], float] = time.perf_counter,
    wake_event: threading.Event | None = None,
) -> bool:
    """Execute a timestamped trajectory with anchored wall-clock pacing.

    Resilient to coarse OS sleep granularity (e.g. Windows 15.6ms timer):
    intermediate points that are already strictly behind wall-clock time are
    coalesced so total duration never balloons, while the final target point
    is always emitted unless cancelled/aborted.

    Returns True if completed all the way to the final point, False if cancelled/aborted.
    """
    if not points:
        return True

    t0 = clock()
    n = len(points)
    idx = 0

    while idx < n:
        if cancel_event is not None and cancel_event.is_set():
            return False
        if should_abort is not None and should_abort():
            return False

        t_ms, pt = points[idx]
        target_t = t0 + t_ms / 1000.0

        while True:
            now = clock()
            rem = target_t - now
            if rem <= 0.002:
                break
            if cancel_event is not None:
                if cancel_event.wait(rem):
                    return False
            elif wake_event is not None:
                if wake_event.wait(rem):
                    wake_event.clear()
            else:
                time.sleep(rem)
            if should_abort is not None and should_abort():
                return False

        now = clock()
        # If OS sleep overshot, advance to the latest due point so real-time kinematics stay true
        while idx + 1 < n and (t0 + points[idx + 1][0] / 1000.0) <= now:
            idx += 1
        _t_ms, pt = points[idx]

        res = emit_point(pt.x, pt.y)
        if res is False:
            return False
        idx += 1

    return True


class IdleCursorActor:
    """Background daemon actor driving phase-aware idle cursor movement.

    Preemption protocol:
    - Active automation calls `preempt()` before sending mouse actions, which
      increments the preemption depth, bumps the browser's cursor generation
      (dropping any in-flight queued idle point), and wakes the idle loop.
    - When the active action finishes (in `finally`), `release()` decrements
      preemption depth and schedules a natural post-action rest before idle resumes.
    """

    def __init__(
        self,
        browser,
        should_wander: Callable[[], bool],
        to_client_coords: Callable[[float, float], tuple[float, float]],
        profile: CursorProfile | None = None,
        rng: random.Random | None = None,
    ) -> None:
        self._browser = browser
        self._should_wander = should_wander
        self._to_client_coords = to_client_coords
        self._profile = profile or CursorProfile.random_session_profile()
        self._rng = rng or random.Random()

        self._lock = threading.RLock()
        self._phase: CursorPhase = CursorPhase.OTHER
        self._preempt_count: int = 0
        self._rest_until: float = 0.0

        self._stop_event = threading.Event()
        self._wake_event = threading.Event()
        self._thread: threading.Thread | None = None

    @property
    def phase(self) -> CursorPhase:
        with self._lock:
            return self._phase

    @property
    def is_preempted(self) -> bool:
        with self._lock:
            return self._preempt_count > 0

    def is_running(self) -> bool:
        with self._lock:
            return self._thread is not None and self._thread.is_alive()

    def start(self) -> None:
        """Start the background idle actor thread if not already running."""
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return
            self._stop_event.clear()
            self._wake_event.clear()
            self._rest_until = time.perf_counter() + self._rng.uniform(0.25, 0.8)
            self._thread = threading.Thread(
                target=self._run,
                name="IdleCursorActor",
                daemon=True,
            )
            self._thread.start()

    def stop(self, join_timeout: float = 1.0) -> None:
        """Stop the background actor cleanly."""
        with self._lock:
            self._stop_event.set()
            self._wake_event.set()
            th = self._thread
        if th is not None and th.is_alive() and th is not threading.current_thread():
            th.join(timeout=join_timeout)
        with self._lock:
            if self._thread is th:
                self._thread = None

    def set_phase(self, phase: CursorPhase) -> None:
        """Update current turn phase; waking promptly when entering OWN turn."""
        with self._lock:
            prev = self._phase
            self._phase = phase
            if phase == CursorPhase.OWN and prev != CursorPhase.OWN:
                # Cap any long OTHER-turn rest so the cursor glances at hand tiles naturally
                now = time.perf_counter()
                self._rest_until = min(self._rest_until, now + self._rng.uniform(0.08, 0.28))
            self._wake_event.set()

    def preempt(self) -> None:
        """Immediately preempt idle wandering for an active automation gesture."""
        with self._lock:
            self._preempt_count += 1
            if hasattr(self._browser, "bump_cursor_gen"):
                self._browser.bump_cursor_gen()
            self._wake_event.set()

    def release(self, post_rest_min_s: float = 0.25, post_rest_max_s: float = 0.85) -> None:
        """Release preemption after an active gesture completes."""
        with self._lock:
            self._preempt_count = max(0, self._preempt_count - 1)
            if self._preempt_count == 0:
                self._rest_until = time.perf_counter() + self._rng.uniform(post_rest_min_s, post_rest_max_s)
            self._wake_event.set()

    def _can_step(self) -> bool:
        if self._stop_event.is_set():
            return False
        with self._lock:
            if self._preempt_count > 0:
                return False
        if (
            hasattr(self._browser, "is_physical_mouse_yielding")
            and self._browser.is_physical_mouse_yielding()
        ):
            return False
        try:
            return bool(self._should_wander())
        except Exception:  # pylint: disable=broad-exception-caught
            return False

    def _run(self) -> None:
        LOGGER.debug("IdleCursorActor started")
        try:
            while not self._stop_event.is_set():
                if not self._can_step():
                    self._wake_event.wait(timeout=0.10)
                    self._wake_event.clear()
                    continue

                with self._lock:
                    rest_until = self._rest_until
                    phase = self._phase
                now = time.perf_counter()
                if now < rest_until:
                    self._wake_event.wait(timeout=min(0.05, rest_until - now))
                    self._wake_event.clear()
                    continue

                self._run_one_idle_stroke(phase)
        except Exception as e:  # pylint: disable=broad-exception-caught
            LOGGER.error("IdleCursorActor exited unexpectedly: %s", e, exc_info=True)
        finally:
            LOGGER.debug("IdleCursorActor stopped")

    def _run_one_idle_stroke(self, phase: CursorPhase) -> None:
        gen = self._browser.get_cursor_gen() if hasattr(self._browser, "get_cursor_gen") else 0
        width = max(1.0, float(getattr(self._browser, "width", 1280)))
        height = max(1.0, float(getattr(self._browser, "height", 720)))
        bounds = CanvasBounds.from_viewport(width, height)

        raw_pos = self._browser.get_mouse_pos() if hasattr(self._browser, "get_mouse_pos") else None
        if raw_pos is None:
            cur = bounds.clamp(Pt(width * self._rng.uniform(0.42, 0.58), height * self._rng.uniform(0.42, 0.58)))
        else:
            cur = bounds.clamp(Pt(raw_pos[0], raw_pos[1]))

        target, stroke_ms = sample_idle_target(
            cur,
            phase,
            self._to_client_coords,
            width,
            height,
            profile=self._profile,
            rng=self._rng,
        )
        pts = generate_stroke(
            cur,
            target,
            stroke_ms,
            bounds,
            rng=self._rng,
            max_bow_ratio=0.11,
            bow_bias=self._profile.bow_bias,
            asymmetry=self._profile.asymmetry,
        )

        def _should_abort() -> bool:
            if not self._can_step():
                return True
            if hasattr(self._browser, "get_cursor_gen") and self._browser.get_cursor_gen() != gen:
                return True
            return False

        def _emit(x: float, y: float) -> bool:
            if _should_abort():
                return False
            self._browser.mouse_move_point_if_gen(x, y, gen)
            return True

        completed = play_trajectory(
            pts,
            _emit,
            should_abort=_should_abort,
            wake_event=self._wake_event,
        )

        if completed:
            with self._lock:
                cur_phase = self._phase
                rest_ms = sample_idle_rest_ms(stroke_ms, cur_phase, self._profile, self._rng)
                self._rest_until = time.perf_counter() + rest_ms / 1000.0
