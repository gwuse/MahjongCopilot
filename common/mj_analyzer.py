"""Tile efficiency (shanten / ukeire) and defense (genbutsu / kabe / suji) analyzer.

Pure-Python implementation with zero external dependencies so it works in both
production and lightweight test environments.
"""

from __future__ import annotations

from functools import lru_cache

from common.mj_helper import MJAI_TILES_34

# Map 34-tile index <-> MJAI string (without aka)
INDEX_TO_TILE: list[str] = MJAI_TILES_34[:34]
TILE_TO_INDEX: dict[str, int] = {t: i for i, t in enumerate(INDEX_TO_TILE)}
TILE_TO_INDEX.update({'5mr': 4, '5pr': 13, '5sr': 22})

TERMINALS_AND_HONORS: tuple[int, ...] = (0, 8, 9, 17, 18, 26, 27, 28, 29, 30, 31, 32, 33)
# 3-player mahjong excludes 2m..8m (indices 1..7 in 34-tile space)
EXCLUDED_3P_INDICES: frozenset[int] = frozenset(range(1, 8))


def normalize_tile(tile: str) -> str:
    """Normalize aka dora ('5mr' -> '5m') to base 34-tile representation."""
    if tile.endswith('r') and len(tile) == 3:
        return tile[:2]
    return tile


def tiles_to_counts34(tiles: list[str]) -> list[int]:
    """Convert a list of MJAI tile strings into a 34-element count array."""
    counts = [0] * 34
    for t in tiles:
        idx = TILE_TO_INDEX.get(t)
        if idx is not None:
            counts[idx] += 1
    return counts


@lru_cache(maxsize=65536)
def _suit_no_pair(suit: tuple[int, ...]) -> tuple[tuple[int, int], ...]:
    """Return Pareto-optimal (melds, taatsu) pairs for a suit suffix without taking a jantou."""
    # Strip leading zeros so equivalent suffixes share cache entries
    first = 0
    n = len(suit)
    while first < n and suit[first] == 0:
        first += 1
    if first >= n:
        return ((0, 0),)
    if first > 0:
        return _suit_no_pair(suit[first:])

    best_t: dict[int, int] = {}

    def _absorb(sub_patterns: tuple[tuple[int, int], ...], dm: int, dt: int):
        for m, t in sub_patterns:
            nm = m + dm
            nt = t + dt
            if nt > best_t.get(nm, -1):
                best_t[nm] = nt

    c0 = suit[0]
    # 1. Triplet (koutsu)
    if c0 >= 3:
        _absorb(_suit_no_pair((c0 - 3,) + suit[1:]), 1, 0)

    # 2. Sequence (shuntsu)
    if n >= 3 and suit[1] > 0 and suit[2] > 0:
        _absorb(_suit_no_pair((c0 - 1, suit[1] - 1, suit[2] - 1) + suit[3:]), 1, 0)

    # 3. Pair as taatsu
    if c0 >= 2:
        _absorb(_suit_no_pair((c0 - 2,) + suit[1:]), 0, 1)

    # 4. Ryanmen / penchan (0, 1)
    if n >= 2 and suit[1] > 0:
        _absorb(_suit_no_pair((c0 - 1, suit[1] - 1) + suit[2:]), 0, 1)

    # 5. Kanchan (0, 2)
    if n >= 3 and suit[2] > 0:
        _absorb(_suit_no_pair((c0 - 1, suit[1], suit[2] - 1) + suit[3:]), 0, 1)

    # 6. Skip all remaining copies of suit[0]
    _absorb(_suit_no_pair(suit[1:]), 0, 0)

    # Keep only non-dominated (m, t) entries (for descending m, t must strictly increase)
    result: list[tuple[int, int]] = []
    max_t_seen = -1
    for m in sorted(best_t.keys(), reverse=True):
        t = best_t[m]
        if t > max_t_seen:
            result.append((m, t))
            max_t_seen = t
    return tuple(result)


@lru_cache(maxsize=65536)
def _suit_patterns(suit: tuple[int, ...]) -> tuple[tuple[tuple[int, int], ...], tuple[tuple[int, int], ...]]:
    """Return (no_pair_patterns, with_pair_patterns) for a 9-tile suit."""
    no_pair = _suit_no_pair(suit)
    best_wp: dict[int, int] = {}
    for i in range(9):
        if suit[i] >= 2:
            sub = suit[:i] + (suit[i] - 2,) + suit[i + 1:]
            for m, t in _suit_no_pair(sub):
                if t > best_wp.get(m, -1):
                    best_wp[m] = t
    wp_result: list[tuple[int, int]] = []
    max_t_seen = -1
    for m in sorted(best_wp.keys(), reverse=True):
        t = best_wp[m]
        if t > max_t_seen:
            wp_result.append((m, t))
            max_t_seen = t
    return no_pair, tuple(wp_result)


def _merge_patterns(
    acc: dict[int, int],
    patterns: tuple[tuple[int, int], ...],
    max_melds: int,
) -> dict[int, int]:
    """Combine two (melds -> max_taatsu) tables."""
    out: dict[int, int] = {}
    for m1, t1 in acc.items():
        for m2, t2 in patterns:
            m = m1 + m2
            if m > max_melds:
                # Extra melds beyond max_melds still satisfy all meld slots
                m = max_melds
            t = t1 + t2
            if t > out.get(m, -1):
                out[m] = t
    return out


def _calc_standard_shanten(counts: list[int], open_melds: int = 0) -> int:
    """Calculate standard 4-melds + 1-pair shanten via suit decomposition & memoization."""
    max_melds = 4 - open_melds

    # Honors (indices 27..33): can only form triplets or pairs
    m_h = 0
    t_h = 0
    has_h2 = False
    has_h4 = False
    has_h3 = False
    for idx in range(27, 34):
        c = counts[idx]
        if c >= 3:
            m_h += 1
            if c == 4:
                has_h4 = True
            else:
                has_h3 = True
        elif c == 2:
            t_h += 1
            has_h2 = True

    dp_no_pair: dict[int, int] = {min(m_h, max_melds): t_h}
    dp_with_pair: dict[int, int] = {}
    if has_h2:
        dp_with_pair[min(m_h, max_melds)] = t_h - 1
    elif has_h4:
        dp_with_pair[min(m_h - 1, max_melds)] = t_h + 1
    elif has_h3:
        dp_with_pair[min(m_h - 1, max_melds)] = t_h

    for base in (0, 9, 18):
        suit = tuple(counts[base:base + 9])
        if not any(suit):
            continue
        np_pat, wp_pat = _suit_patterns(suit)
        new_wp: dict[int, int] = {}
        if dp_with_pair:
            new_wp = _merge_patterns(dp_with_pair, np_pat, max_melds)
        if wp_pat:
            from_this = _merge_patterns(dp_no_pair, wp_pat, max_melds)
            for m, t in from_this.items():
                if t > new_wp.get(m, -1):
                    new_wp[m] = t
        dp_no_pair = _merge_patterns(dp_no_pair, np_pat, max_melds)
        dp_with_pair = new_wp

    best = 8 - 2 * open_melds
    for m, t in dp_no_pair.items():
        eff_t = min(t, max_melds - m)
        cur = 8 - 2 * (open_melds + m) - eff_t
        if cur < best:
            best = cur
    for m, t in dp_with_pair.items():
        eff_t = min(t, max_melds - m)
        cur = 8 - 2 * (open_melds + m) - eff_t - 1
        if cur < best:
            best = cur
    return best


def _calc_chiitoi_shanten(counts: list[int]) -> int:
    """Calculate Seven Pairs (七对子) shanten for a closed 13/14-tile hand."""
    pairs = sum(1 for c in counts if c >= 2)
    kinds = sum(1 for c in counts if c >= 1)
    # Need 7 distinct kinds; if fewer than 7 kinds, add penalty
    return 6 - pairs + max(0, 7 - kinds)


def _calc_kokushi_shanten(counts: list[int]) -> int:
    """Calculate Thirteen Orphans (国士无双) shanten for a closed 13/14-tile hand."""
    unique_yaochuu = sum(1 for i in TERMINALS_AND_HONORS if counts[i] >= 1)
    has_pair = any(counts[i] >= 2 for i in TERMINALS_AND_HONORS)
    return 13 - unique_yaochuu - (1 if has_pair else 0)


def calc_shanten(tiles: list[str]) -> int:
    """Calculate overall minimum shanten for a hand (supports open melds).

    Returns:
        int: -1 for complete hand (agari), 0 for tenpai, >=1 for n-shanten.
    """
    valid_tiles = [t for t in tiles if t in TILE_TO_INDEX]
    if not valid_tiles:
        return 8
    counts = tiles_to_counts34(valid_tiles)
    total = sum(counts)
    # 13 or 14 -> 0 open melds; 10 or 11 -> 1 open meld; etc.
    open_melds = max(0, (14 - total) // 3)

    best = _calc_standard_shanten(counts, open_melds=open_melds)
    if open_melds == 0:
        best = min(best, _calc_chiitoi_shanten(counts), _calc_kokushi_shanten(counts))
    return best


def calc_ukeire(
    tiles_13: list[str],
    visible_counts: list[int] | None = None,
    is_3p: bool = False,
) -> tuple[int, list[tuple[str, int]], int]:
    """Calculate shanten and effective draws (ukeire) for a (3k+1)-tile hand.

    Args:
        tiles_13: Tiles currently in hand (after discarding).
        visible_counts: Optional 34-element array of all visible tiles (hand + table).
                        If None, only hand tiles are subtracted from 4 copies each.
        is_3p: If True, exclude 2m-8m (absent in 3-player mahjong).

    Returns:
        (shanten, effective_list, total_remaining)
    """
    valid_tiles = [t for t in tiles_13 if t in TILE_TO_INDEX]
    counts = tiles_to_counts34(valid_tiles)
    base_shanten = calc_shanten(valid_tiles)
    if base_shanten < 0:
        return base_shanten, [], 0

    vis = visible_counts if visible_counts is not None else counts
    effective: list[tuple[str, int]] = []
    total_rem = 0

    for idx in range(34):
        if is_3p and idx in EXCLUDED_3P_INDICES:
            continue
        if counts[idx] >= 4:
            continue
        rem = max(0, 4 - vis[idx])
        if rem == 0:
            continue
        counts[idx] += 1
        # Fast check using counts directly
        open_melds = max(0, (14 - sum(counts)) // 3)
        new_shanten = _calc_standard_shanten(counts, open_melds=open_melds)
        if open_melds == 0:
            new_shanten = min(new_shanten, _calc_chiitoi_shanten(counts), _calc_kokushi_shanten(counts))
        counts[idx] -= 1

        if new_shanten < base_shanten:
            effective.append((INDEX_TO_TILE[idx], rem))
            total_rem += rem

    return base_shanten, effective, total_rem


def calc_tenpai_info(
    tiles_13: list[str],
    visible_counts: list[int] | None = None,
    furiten_tiles: set[str] | None = None,
    is_3p: bool = False,
) -> dict | None:
    """Inspect a (3k+1)-tile hand and return persistent tenpai wait & furiten details.

    Returns None if the hand is not currently tenpai (shanten != 0).
    Unlike calc_ukeire(), includes dead waits (rem == 0) so furiten and dead waits are visible.
    """
    valid_tiles = [t for t in tiles_13 if t in TILE_TO_INDEX]
    if not valid_tiles or len(valid_tiles) % 3 != 1:
        return None
    counts = tiles_to_counts34(valid_tiles)
    open_melds = max(0, (14 - sum(counts)) // 3)
    base_shanten = _calc_standard_shanten(counts, open_melds=open_melds)
    if open_melds == 0:
        base_shanten = min(base_shanten, _calc_chiitoi_shanten(counts), _calc_kokushi_shanten(counts))
    if base_shanten != 0:
        return None

    vis = visible_counts if visible_counts is not None else counts
    waits: list[tuple[str, int]] = []
    total_rem = 0
    for idx in range(34):
        if is_3p and idx in EXCLUDED_3P_INDICES:
            continue
        if counts[idx] >= 4:
            continue
        counts[idx] += 1
        new_shanten = _calc_standard_shanten(counts, open_melds=open_melds)
        if open_melds == 0:
            new_shanten = min(new_shanten, _calc_chiitoi_shanten(counts), _calc_kokushi_shanten(counts))
        counts[idx] -= 1
        if new_shanten < 0:
            rem = max(0, 4 - vis[idx])
            waits.append((INDEX_TO_TILE[idx], rem))
            total_rem += rem

    furiten_norm = {normalize_tile(t) for t in (furiten_tiles or ())}
    is_furiten = any(tile in furiten_norm for tile, _ in waits)
    return {
        'waits': waits,
        'total_rem': total_rem,
        'is_furiten': is_furiten,
    }


def analyze_discard(
    hand_tiles: list[str],
    discard_tile: str,
    visible_counts: list[int] | None = None,
    is_3p: bool = False,
) -> dict | None:
    """Simulate discarding `discard_tile` from `hand_tiles` and return efficiency info."""
    remaining = list(hand_tiles)
    if discard_tile in remaining:
        remaining.remove(discard_tile)
    else:
        norm = normalize_tile(discard_tile)
        matched = next((t for t in remaining if normalize_tile(t) == norm), None)
        if matched is None:
            return None
        remaining.remove(matched)

    shanten, ukeire_tiles, ukeire_total = calc_ukeire(remaining, visible_counts, is_3p=is_3p)
    return {
        'shanten': shanten,
        'ukeire_total': ukeire_total,
        'ukeire_tiles': ukeire_tiles,
    }


def _is_suji(tile_idx: int, river_indices: set[int], is_3p: bool = False) -> bool:
    """Return True if `tile_idx` is suji against `river_indices`."""
    if tile_idx >= 27:
        return False
    # In 3P mahjong, 2m..8m do not exist so 1m/9m cannot form sequence waits
    if is_3p and tile_idx < 9:
        return False
    suit_base = (tile_idx // 9) * 9
    pos = tile_idx % 9  # 0..8 representing 1..9
    if pos == 0:  # 1 <- 4
        return (suit_base + 3) in river_indices
    if pos == 1:  # 2 <- 5
        return (suit_base + 4) in river_indices
    if pos == 2:  # 3 <- 6
        return (suit_base + 5) in river_indices
    if pos == 3:  # 4 <- 1 and 7
        return (suit_base + 0) in river_indices and (suit_base + 6) in river_indices
    if pos == 4:  # 5 <- 2 and 8
        return (suit_base + 1) in river_indices and (suit_base + 7) in river_indices
    if pos == 5:  # 6 <- 3 and 9
        return (suit_base + 2) in river_indices and (suit_base + 8) in river_indices
    if pos == 6:  # 7 <- 4
        return (suit_base + 3) in river_indices
    if pos == 7:  # 8 <- 5
        return (suit_base + 4) in river_indices
    if pos == 8:  # 9 <- 6
        return (suit_base + 5) in river_indices
    return False


def _is_kabe(tile_idx: int, visible_counts: list[int], is_3p: bool = False) -> bool:
    """Return True if 4 visible copies of adjacent tiles create a no-chance kabe."""
    if tile_idx >= 27:
        return False
    if is_3p and tile_idx < 9:
        return False
    suit_base = (tile_idx // 9) * 9
    pos = tile_idx % 9
    if pos == 0:  # 1 blocked by 4x 2
        return visible_counts[suit_base + 1] >= 4
    if pos == 1:  # 2 blocked by 4x 3
        return visible_counts[suit_base + 2] >= 4
    if pos == 7:  # 8 blocked by 4x 7
        return visible_counts[suit_base + 6] >= 4
    if pos == 8:  # 9 blocked by 4x 8
        return visible_counts[suit_base + 7] >= 4
    # Inner tiles: blocked from both sides
    return visible_counts[tile_idx - 1] >= 4 and visible_counts[tile_idx + 1] >= 4


def evaluate_defense(
    tiles: list[str],
    riichi_safe_sets: list[set[str]],
    visible_counts: list[int] | None = None,
    is_3p: bool = False,
) -> dict[str, tuple[str, str]]:
    """Evaluate defense safety of each tile against all riichi opponents.

    Args:
        tiles: Player's hand tiles (MJAI format).
        riichi_safe_sets: List of safe-tile sets (normalized) for each riichi opponent.
        visible_counts: 34-element visible tile count array.
        is_3p: If True, apply 3-player mahjong rules (no 2m-8m suji/kabe).

    Returns:
        dict mapping tile -> (level, short_badge) for tiles with safety info:
            'genbutsu' -> '现' (100% safe against all riichi players)
            'kabe'     -> '壁' (no-chance wall)
            'suji'     -> '筋' (suji against all riichi players)
    """
    if not riichi_safe_sets:
        return {}

    river_index_sets = [
        {TILE_TO_INDEX[t] for t in s if t in TILE_TO_INDEX}
        for s in riichi_safe_sets
    ]
    vis = visible_counts if visible_counts is not None else [0] * 34
    result: dict[str, tuple[str, str]] = {}

    for tile in tiles:
        idx = TILE_TO_INDEX.get(tile)
        if idx is None:
            continue
        if all(idx in r_set for r_set in river_index_sets):
            result[tile] = ('genbutsu', '现')
        elif _is_kabe(idx, vis, is_3p=is_3p):
            result[tile] = ('kabe', '壁')
        elif all(_is_suji(idx, r_set, is_3p=is_3p) for r_set in river_index_sets):
            result[tile] = ('suji', '筋')

    return result
