"""Tile efficiency (shanten / ukeire) and defense (genbutsu / kabe / suji) analyzer.

Pure-Python implementation with zero external dependencies so it works in both
production and lightweight test environments.
"""

from __future__ import annotations

from common.mj_helper import MJAI_TILES_34

# Map 34-tile index <-> MJAI string (without aka)
INDEX_TO_TILE: list[str] = MJAI_TILES_34[:34]
TILE_TO_INDEX: dict[str, int] = {t: i for i, t in enumerate(INDEX_TO_TILE)}
TILE_TO_INDEX.update({'5mr': 4, '5pr': 13, '5sr': 22})

TERMINALS_AND_HONORS: tuple[int, ...] = (0, 8, 9, 17, 18, 26, 27, 28, 29, 30, 31, 32, 33)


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


def _calc_standard_shanten(counts: list[int], open_melds: int = 0) -> int:
    """Calculate standard 4-melds + 1-pair shanten using recursive backtracking."""
    max_melds = 4 - open_melds
    best = 8 - 2 * open_melds

    def _search_melds_taatsu(idx: int, melds: int, taatsu: int, has_pair: bool):
        nonlocal best
        # Prune: even if remaining tiles form ideal taatsu, check lower bound
        effective_taatsu = min(taatsu, max_melds - melds)
        cur = 8 - 2 * (open_melds + melds) - effective_taatsu - (1 if has_pair else 0)
        if cur < best:
            best = cur
        if best <= -1:
            return

        # Advance to next non-zero tile
        while idx < 34 and counts[idx] == 0:
            idx += 1
        if idx >= 34:
            return

        # Upper bound pruning: max additional groups we could possibly form
        rem_slots = max_melds - melds
        if rem_slots <= 0:
            return

        is_suit = idx < 27
        pos_in_suit = idx % 9

        # 1. Try triplet (koutsu)
        if counts[idx] >= 3:
            counts[idx] -= 3
            _search_melds_taatsu(idx, melds + 1, taatsu, has_pair)
            counts[idx] += 3

        # 2. Try sequence (shuntsu)
        if is_suit and pos_in_suit <= 6 and counts[idx + 1] > 0 and counts[idx + 2] > 0:
            counts[idx] -= 1
            counts[idx + 1] -= 1
            counts[idx + 2] -= 1
            _search_melds_taatsu(idx, melds + 1, taatsu, has_pair)
            counts[idx] += 1
            counts[idx + 1] += 1
            counts[idx + 2] += 1

        # 3. Try pair as taatsu (only if we still need groups)
        if counts[idx] >= 2 and melds + taatsu < max_melds:
            counts[idx] -= 2
            _search_melds_taatsu(idx, melds, taatsu + 1, has_pair)
            counts[idx] += 2

        # 4. Try ryanmen/penchan (idx, idx+1)
        if is_suit and pos_in_suit <= 7 and counts[idx + 1] > 0 and melds + taatsu < max_melds:
            counts[idx] -= 1
            counts[idx + 1] -= 1
            _search_melds_taatsu(idx, melds, taatsu + 1, has_pair)
            counts[idx] += 1
            counts[idx + 1] += 1

        # 5. Try kanchan (idx, idx+2)
        if is_suit and pos_in_suit <= 6 and counts[idx + 2] > 0 and melds + taatsu < max_melds:
            counts[idx] -= 1
            counts[idx + 2] -= 1
            _search_melds_taatsu(idx, melds, taatsu + 1, has_pair)
            counts[idx] += 1
            counts[idx + 2] += 1

        # 6. Skip this tile
        _search_melds_taatsu(idx + 1, melds, taatsu, has_pair)

    # Branch A: pick each possible pair (jantou) first
    for i in range(34):
        if counts[i] >= 2:
            counts[i] -= 2
            _search_melds_taatsu(0, 0, 0, True)
            counts[i] += 2

    # Branch B: no pair yet
    _search_melds_taatsu(0, 0, 0, False)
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
) -> tuple[int, list[tuple[str, int]], int]:
    """Calculate shanten and effective draws (ukeire) for a (3k+1)-tile hand.

    Args:
        tiles_13: Tiles currently in hand (after discarding).
        visible_counts: Optional 34-element array of all visible tiles (hand + table).
                        If None, only hand tiles are subtracted from 4 copies each.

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


def analyze_discard(
    hand_tiles: list[str],
    discard_tile: str,
    visible_counts: list[int] | None = None,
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

    shanten, ukeire_tiles, ukeire_total = calc_ukeire(remaining, visible_counts)
    return {
        'shanten': shanten,
        'ukeire_total': ukeire_total,
        'ukeire_tiles': ukeire_tiles,
    }


def _is_suji(tile_idx: int, river_indices: set[int]) -> bool:
    """Return True if `tile_idx` is suji against `river_indices`."""
    if tile_idx >= 27:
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


def _is_kabe(tile_idx: int, visible_counts: list[int]) -> bool:
    """Return True if 4 visible copies of adjacent tiles create a no-chance kabe."""
    if tile_idx >= 27:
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
) -> dict[str, tuple[str, str]]:
    """Evaluate defense safety of each tile against all riichi opponents.

    Args:
        tiles: Player's hand tiles (MJAI format).
        riichi_safe_sets: List of safe-tile sets (normalized) for each riichi opponent.
        visible_counts: 34-element visible tile count array.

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
        elif _is_kabe(idx, vis):
            result[tile] = ('kabe', '壁')
        elif all(_is_suji(idx, r_set) for r_set in river_index_sets):
            result[tile] = ('suji', '筋')

    return result
