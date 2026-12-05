"""Image processing and local ROI multi-state visual analysis for Majsoul game screen."""

from dataclasses import dataclass
from enum import Enum, auto
import io
import math
import os
from PIL import Image, ImageChops, ImageStat

try:
    import numpy as np
except ImportError:  # pragma: no cover - fallback when numpy is unavailable
    np = None

import common.utils as utils
from common.utils import Folder
from common.log_helper import LOGGER
from .browser import GameBrowser


def _trim_uniform_viewport_padding(img: Image.Image) -> Image.Image:
    """Strip solid uniform right/bottom Chromium padding around a top-left fixed viewport.

    When Playwright uses a fixed viewport (e.g. 1280x720 -> 1600x900 at 125% DPI)
    and the user resizes/maximizes the browser window (e.g. 1603x950 or 1920x1080),
    CDP captures blank uniform strips on the right and/or bottom while real game
    content remains anchored at top-left (0, 0).
    """
    if np is None:
        return img
    arr = np.asarray(img, dtype=np.float32)
    h, w, _ = arr.shape
    if w < 100 or h < 100:
        return img

    # Only trim bottom padding when top edge has real content (avoids breaking centered 16:10 letterbox)
    top_std = float(arr[:8, :, :].std())
    left_std = float(arr[:, :8, :].std())

    new_h = h
    if top_std >= 3.0:
        row_std = arr.std(axis=(1, 2))
        while new_h > int(h * 0.5) and row_std[new_h - 1] < 2.5:
            new_h -= 1

    # Only trim right padding when left edge has real content (avoids breaking centered 21:9 pillarbox)
    new_w = w
    if left_std >= 3.0:
        col_std = arr[:new_h].std(axis=(0, 2))
        while new_w > int(w * 0.5) and col_std[new_w - 1] < 2.5:
            new_w -= 1

    if new_w < w or new_h < h:
        return img.crop((0, 0, new_w, new_h))
    return img


def crop_to_16x9(img: Image.Image) -> Image.Image:
    """Crop the 16:9 game viewport from any aspect ratio or resized Playwright window.

    1. Strips solid right/bottom Chromium padding from top-left anchored viewports
       (e.g. 1603x950 or maximized 1920x1080 with 1600x900 content at (0,0)).
    2. Leaves minor HiDPI aspect drifts (<4%, e.g. 1603x887) uncropped.
    3. For taller/wider frames (>4% off 16:9), detects top-left anchored padding vs
       true centered letterboxing/pillarboxing before cropping.
    """
    w, h = img.size
    if w <= 0 or h <= 0:
        return img
    img = _trim_uniform_viewport_padding(img)
    w, h = img.size
    aspect = w / float(h)
    target = 16.0 / 9.0
    if abs(aspect - target) / target < 0.04:
        return img

    scale = min(w / 16.0, h / 9.0)
    cw = max(1, int(round(16.0 * scale)))
    ch = max(1, int(round(9.0 * scale)))
    ox = (w - cw) // 2
    oy = (h - ch) // 2

    if np is not None:
        arr = np.asarray(img, dtype=np.float32)
        if h > ch:
            dh = h - ch
            top_std = float(arr[:dh, :, :].std())
            bot_std = float(arr[h - dh:, :, :].std())
            # Blank padding only at bottom -> top-left anchored viewport
            if bot_std < 8.0 and top_std > bot_std * 2.0 + 5.0:
                oy = 0
        if w > cw:
            dw = w - cw
            left_std = float(arr[:, :dw, :].std())
            right_std = float(arr[:, w - dw:, :].std())
            # Blank padding only at right -> top-left anchored viewport
            if right_std < 8.0 and left_std > right_std * 2.0 + 5.0:
                ox = 0

    return img.crop((ox, oy, ox + cw, oy + ch))


def _sliding_roi_ncc_mad(
    im16: Image.Image,
    box: tuple[float, float, float, float],
    tmpl_rgb: Image.Image,
    pad: float = 0.025,
) -> tuple[float, float]:
    """Match `tmpl_rgb` against `im16` within a +-pad search window around `box`.

    Tolerates minor viewport/DPI shifts (e.g. 1603x887 vs 1600x900) while remaining
    fast (~1-2ms for all ROIs combined).
    """
    w, h = im16.size
    x1, y1, x2, y2 = box
    # Fast exact-position check first
    exact_crop = im16.crop((int(w * x1), int(h * y1), int(w * x2), int(h * y2)))
    best_ncc, best_mad = roi_ncc_mad(tmpl_rgb, exact_crop)
    if best_ncc >= 0.90 and best_mad <= 25.0:
        return best_ncc, best_mad

    if np is None or pad <= 0:
        return best_ncc, best_mad

    tw, th = tmpl_rgb.size
    roi_w = max(1.0, (x2 - x1) * w)
    roi_h = max(1.0, (y2 - y1) * h)
    sx = tw / roi_w
    sy = th / roi_h

    px1 = max(0, int((x1 - pad) * w))
    py1 = max(0, int((y1 - pad) * h))
    px2 = min(w, int((x2 + pad) * w))
    py2 = min(h, int((y2 + pad) * h))
    sw = max(tw, int(round((px2 - px1) * sx)))
    sh = max(th, int(round((py2 - py1) * sy)))
    if sw <= tw and sh <= th:
        return best_ncc, best_mad

    search = im16.crop((px1, py1, px2, py2)).resize((sw, sh), Image.Resampling.BILINEAR)
    S = np.asarray(search, dtype=np.float32)
    T = np.asarray(tmpl_rgb, dtype=np.float32)
    Tg = T.mean(axis=2)
    Tg = Tg - Tg.mean()
    tnorm = float(np.linalg.norm(Tg))
    if tnorm <= 1e-6:
        return best_ncc, best_mad
    Sg = S.mean(axis=2)

    best_xy: tuple[int, int] | None = None
    step = 2
    for dy in range(0, sh - th + 1, step):
        for dx in range(0, sw - tw + 1, step):
            pg = Sg[dy:dy + th, dx:dx + tw]
            pg_zm = pg - pg.mean()
            denom = tnorm * float(np.linalg.norm(pg_zm))
            ncc = float(np.sum(Tg * pg_zm) / denom) if denom > 1e-6 else 0.0
            if ncc > best_ncc:
                mad = float(np.mean(np.abs(T - S[dy:dy + th, dx:dx + tw])))
                best_ncc, best_mad = ncc, mad
                best_xy = (dx, dy)

    # Fine +-1px refinement around best coarse match for crisp small-text ROIs
    if best_xy is not None:
        bx, by = best_xy
        for dy in range(max(0, by - 1), min(sh - th, by + 1) + 1):
            for dx in range(max(0, bx - 1), min(sw - tw, bx + 1) + 1):
                if dx == bx and dy == by:
                    continue
                pg = Sg[dy:dy + th, dx:dx + tw]
                pg_zm = pg - pg.mean()
                denom = tnorm * float(np.linalg.norm(pg_zm))
                ncc = float(np.sum(Tg * pg_zm) / denom) if denom > 1e-6 else 0.0
                if ncc > best_ncc:
                    mad = float(np.mean(np.abs(T - S[dy:dy + th, dx:dx + tw])))
                    best_ncc, best_mad = ncc, mad
    return best_ncc, best_mad


def roi_ncc_mad(tmpl_rgb: Image.Image, cand_rgb: Image.Image) -> tuple[float, float]:
    """Return (grayscale_ncc, mean_abs_rgb_diff) between two equal-sized RGB ROI images.

    Grayscale NCC is invariant to brightness shifts/skins, while MAD prevents
    false positives between differently colored buttons (e.g. blue vs gold confirm).
    """
    if cand_rgb.size != tmpl_rgb.size:
        cand_rgb = cand_rgb.resize(tmpl_rgb.size, Image.Resampling.BILINEAR)

    if np is not None:
        a = np.asarray(tmpl_rgb, dtype=np.float32)
        b = np.asarray(cand_rgb, dtype=np.float32)
        ag = a.mean(axis=2)
        bg = b.mean(axis=2)
        ag = ag - ag.mean()
        bg = bg - bg.mean()
        denom = float(np.linalg.norm(ag) * np.linalg.norm(bg))
        ncc = float(np.sum(ag * bg) / denom) if denom > 1e-6 else 0.0
        mad = float(np.mean(np.abs(a - b)))
        return ncc, mad

    # Pure-Python fallback
    a_px = list(tmpl_rgb.getdata())
    b_px = list(cand_rgb.getdata())
    n = len(a_px)
    if n == 0:
        return 0.0, 255.0
    ag = [(r + g + bl) / 3.0 for r, g, bl in a_px]
    bg = [(r + g + bl) / 3.0 for r, g, bl in b_px]
    ma = sum(ag) / n
    mb = sum(bg) / n
    num = sum((x - ma) * (y - mb) for x, y in zip(ag, bg))
    da = math.sqrt(sum((x - ma) ** 2 for x in ag))
    db = math.sqrt(sum((y - mb) ** 2 for y in bg))
    ncc = (num / (da * db)) if (da * db) > 1e-6 else 0.0
    mad = sum(abs(r1 - r2) + abs(g1 - g2) + abs(b1 - b2) for (r1, g1, b1), (r2, g2, b2) in zip(a_px, b_px)) / (3.0 * n)
    return ncc, mad


def img_avg_diff(base_img: Image.Image, input_img: Image.Image, mask_img: Image.Image = None) -> float:
    """Calculate average pixel difference between two images (after 16:9 crop)."""
    input_img = crop_to_16x9(input_img)
    if mask_img is not None:
        img_size = mask_img.size
        base_img = base_img.resize(img_size, Image.Resampling.LANCZOS)
    else:
        img_size = base_img.size
    input_img = input_img.resize(img_size, Image.Resampling.LANCZOS)

    modified_mask = None
    if mask_img is not None:
        modified_mask = mask_img.point(lambda p: 255 if p != 0 else 0)
        base_img = Image.composite(base_img, Image.new('RGB', base_img.size, 'white'), modified_mask)
        input_img = Image.composite(input_img, Image.new('RGB', input_img.size, 'white'), modified_mask)

    diff = ImageChops.difference(base_img, input_img)
    stat = ImageStat.Stat(diff, mask=modified_mask)
    if modified_mask is not None:
        non_ignored_pixels = sum(1 for p in modified_mask.getdata() if p > 0)
        if not non_ignored_pixels:
            return 0.0
    return sum(stat.mean) / len(stat.mean)


class ImgTemp(Enum):
    """Legacy image templates (kept for backward compatibility)."""
    MAIN_MENU = auto()


class ScreenState(Enum):
    """Lobby / end-game visual screen states detected from a single 16:9 screenshot."""
    UNKNOWN = auto()
    MATCHMAKING = auto()        # Bottom-left '匹配中' matchmaking queue active
    MODAL_SETTINGS = auto()     # Settings dialog open (top-right X close)
    MODAL_ACTIVITY = auto()     # Activity/event modal open
    GAMEOVER_CONFIRM = auto()   # End-game screen with bottom-right gold '确认' button
    GAMEOVER_REWARD = auto()    # End-game '获得奖励' reward popup (click neutral area)
    ROUND_CONFIRM = auto()      # Final-round score transfer screen with blue '(N) 确认'
    SUBPAGE_BACK = auto()       # Accidental subpage (shop/gacha/warehouse/etc.) with top-left Back arrow
    RANKED_LEVELS = auto()      # Ranked level list (Bronze..Throne)
    RANKED_MODES = auto()       # Ranked mode list (4E/4S/3E/3S)
    MAIN_MENU = auto()          # Main lobby screen (Ranked / Tournament / Friendly)


def _zoom_template(tmpl: Image.Image, scale: float) -> Image.Image:
    """Center-crop a zoomed copy of `tmpl` to match Majsoul's hover button scale (~1.05x-1.10x)."""
    w, h = tmpl.size
    sw = max(w, int(round(w * scale)))
    sh = max(h, int(round(h * scale)))
    scaled = tmpl.resize((sw, sh), Image.Resampling.BILINEAR)
    ox = (sw - w) // 2
    oy = (sh - h) // 2
    return scaled.crop((ox, oy, ox + w, oy + h))


@dataclass(frozen=True)
class RoiSpec:
    """Normalized 16:9 ROI box and matching threshold for a ScreenState."""
    state: ScreenState
    filename: str
    box: tuple[float, float, float, float]  # (x1, y1, x2, y2) in [0, 1] 16:9 coords
    min_ncc: float = 0.75
    max_mad: float = 45.0
    hover_scales: tuple[float, ...] = ()
    low_mad_min_ncc: float | None = None
    low_mad_max_mad: float | None = None


# Ordered by strict detection priority (modals & matchmaking checked before main menu / modes)
ROI_SPECS: tuple[RoiSpec, ...] = (
    RoiSpec(ScreenState.MATCHMAKING,      'matchmaking.png',      (0.018, 0.932, 0.088, 0.974), min_ncc=0.72, max_mad=45.0),
    RoiSpec(ScreenState.MODAL_SETTINGS,   'modal_settings.png',   (0.774, 0.136, 0.812, 0.192), min_ncc=0.75, max_mad=45.0),
    RoiSpec(ScreenState.MODAL_ACTIVITY,   'modal_activity.png',   (0.425, 0.075, 0.575, 0.136), min_ncc=0.75, max_mad=45.0),
    RoiSpec(ScreenState.GAMEOVER_CONFIRM, 'gameover_confirm.png', (0.848, 0.886, 0.968, 0.952), min_ncc=0.75, max_mad=45.0),
    RoiSpec(ScreenState.GAMEOVER_REWARD,  'gameover_reward.png',  (0.415, 0.195, 0.595, 0.275), min_ncc=0.65, max_mad=55.0),
    RoiSpec(ScreenState.ROUND_CONFIRM,    'round_confirm.png',    (0.902, 0.902, 0.958, 0.952), min_ncc=0.75, max_mad=45.0),
    RoiSpec(ScreenState.SUBPAGE_BACK,     'subpage_back.png',     (0.015, 0.022, 0.076, 0.120), min_ncc=0.75, max_mad=45.0),
    # Ranked level/mode buttons zoom ~1.07x when hovered right after clicking Ranked/Bronze
    RoiSpec(
        ScreenState.RANKED_LEVELS, 'ranked_levels.png', (0.640, 0.325, 0.805, 0.415),
        min_ncc=0.70, max_mad=45.0, hover_scales=(1.07,), low_mad_min_ncc=0.58, low_mad_max_mad=22.0,
    ),
    RoiSpec(
        ScreenState.RANKED_MODES, 'ranked_modes.png', (0.655, 0.322, 0.805, 0.405),
        min_ncc=0.70, max_mad=45.0, hover_scales=(1.07,), low_mad_min_ncc=0.58, low_mad_max_mad=22.0,
    ),
    # Language-independent main menu ornaments (koi on Friendly + lantern on Tournament)
    RoiSpec(ScreenState.MAIN_MENU,        'main_menu_koi.png',    (0.820, 0.660, 0.880, 0.790), min_ncc=0.72, max_mad=40.0),
    RoiSpec(ScreenState.MAIN_MENU,        'main_menu_lantern.png',(0.815, 0.455, 0.875, 0.595), min_ncc=0.72, max_mad=40.0),
)


class GameVisual:
    """Image analysis for game screen (16:9 crop + local ROI multi-state matcher)."""

    def __init__(self, browser: GameBrowser) -> None:
        self.browser = browser
        if not browser:
            raise ValueError("Browser is None")

        self.temp_dict: dict[ImgTemp, tuple[Image.Image, Image.Image]] = {}
        self.roi_templates: list[tuple[RoiSpec, list[Image.Image]]] = []
        self._load_imgs()

    def _load_imgs(self) -> None:
        """Load legacy masked templates and local ROI templates from resources/roi/."""
        files = [
            (ImgTemp.MAIN_MENU, 'mainmenu.png', 'mainmenu_mask.png')
        ]
        for loc, img_file, mask_file in files:
            img_path = utils.sub_file(Folder.RES, img_file)
            mask_path = utils.sub_file(Folder.RES, mask_file)
            if os.path.exists(img_path) and os.path.exists(mask_path):
                img_mainmenu = Image.open(img_path).convert('RGB')
                mask_mainmenu = Image.open(mask_path).convert('L')
                self.temp_dict[loc] = (img_mainmenu, mask_mainmenu)

        roi_dir = os.path.join(str(utils.sub_folder(Folder.RES)), 'roi')
        for spec in ROI_SPECS:
            roi_path = os.path.join(roi_dir, spec.filename)
            if os.path.exists(roi_path):
                try:
                    tmpl = Image.open(roi_path).convert('RGB')
                    variants = [tmpl]
                    for sc in spec.hover_scales:
                        variants.append(_zoom_template(tmpl, sc))
                    self.roi_templates.append((spec, variants))
                except Exception as e:  # pylint: disable=broad-exception-caught
                    LOGGER.warning("Failed to load ROI template %s: %s", roi_path, e)

    @staticmethod
    def _spec_matched(spec: RoiSpec, ncc: float, mad: float) -> bool:
        if ncc >= spec.min_ncc and mad <= spec.max_mad:
            return True
        if (
            spec.low_mad_min_ncc is not None
            and spec.low_mad_max_mad is not None
            and ncc >= spec.low_mad_min_ncc
            and mad <= spec.low_mad_max_mad
        ):
            return True
        return False

    def detect_screen_state_from_image(self, img_input: Image.Image) -> tuple[ScreenState, float, float]:
        """Classify a single screenshot into a ScreenState using 16:9 crop + local ROI matching.

        Returns:
            (ScreenState, ncc_score, mad_score)
        """
        im16 = crop_to_16x9(img_input.convert('RGB'))
        best_unknown = (0.0, 255.0)
        best_name = ""

        for spec, variants in self.roi_templates:
            spec_best_ncc, spec_best_mad = -1.0, 255.0
            for tmpl in variants:
                ncc, mad = _sliding_roi_ncc_mad(im16, spec.box, tmpl)
                if ncc > spec_best_ncc:
                    spec_best_ncc, spec_best_mad = ncc, mad
                if ncc >= spec.min_ncc and mad <= spec.max_mad:
                    return spec.state, ncc, mad
            if self._spec_matched(spec, spec_best_ncc, spec_best_mad):
                return spec.state, spec_best_ncc, spec_best_mad
            if spec_best_ncc > best_unknown[0]:
                best_unknown = (spec_best_ncc, spec_best_mad)
                best_name = spec.filename

        # Fallback: legacy masked MAIN_MENU check (for older/unusual themes)
        if ImgTemp.MAIN_MENU in self.temp_dict:
            base_img, mask = self.temp_dict[ImgTemp.MAIN_MENU]
            try:
                diff = img_avg_diff(base_img, im16, mask)
                if diff < 30.0:
                    return ScreenState.MAIN_MENU, 1.0 - min(1.0, diff / 100.0), diff
            except Exception as e:  # pylint: disable=broad-exception-caught
                LOGGER.debug("Legacy MAIN_MENU fallback error: %s", e)

        LOGGER.debug(
            "ScreenState UNKNOWN (size=%s, best=%s ncc=%.3f mad=%.1f)",
            img_input.size, best_name, best_unknown[0], best_unknown[1],
        )
        return ScreenState.UNKNOWN, best_unknown[0], best_unknown[1]

    def detect_screen_state(self) -> tuple[ScreenState, float, float]:
        """Capture one screenshot and classify current lobby/end-game ScreenState."""
        img_bytes = self.browser.screen_shot()
        if img_bytes is None:
            return ScreenState.UNKNOWN, 0.0, -1.0
        try:
            img_input = Image.open(io.BytesIO(img_bytes)).convert('RGB')
            return self.detect_screen_state_from_image(img_input)
        except Exception as e:  # pylint: disable=broad-exception-caught
            LOGGER.error("Error detecting screen state: %s", e, exc_info=True)
            return ScreenState.UNKNOWN, 0.0, -1.0

    def comp_temp(self, tmp: ImgTemp, thres: float = 30) -> tuple[bool, float]:
        """Legacy helper: return (matched, diff) for ImgTemp.MAIN_MENU using ROI + fallback."""
        if tmp == ImgTemp.MAIN_MENU and self.roi_templates:
            state, _ncc, mad = self.detect_screen_state()
            return state == ScreenState.MAIN_MENU, mad

        img_bytes = self.browser.screen_shot()
        if img_bytes is None:
            return False, -1
        img_io = io.BytesIO(img_bytes)
        img_input = Image.open(img_io).convert('RGB')
        base_img, mask = self.temp_dict[tmp]
        try:
            diff = img_avg_diff(base_img, img_input, mask)
            return diff < thres, diff
        except Exception as e:  # pylint: disable=broad-exception-caught
            LOGGER.error("Error in testing template %s: %s", tmp.name, e, exc_info=True)
            return False, -1
