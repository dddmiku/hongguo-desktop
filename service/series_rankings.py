"""Official catalog ranking cells shared by series, comic, human and AI genres."""
import re
import uuid
from urllib.parse import parse_qs, urlsplit

import rank_metadata


CELL_ID = "7470092475068071998"
_ID = re.compile(r"[0-9]{8,24}")
_SELECTION = re.compile(r"[A-Za-z0-9_/-]{1,80}")

# Confirmed from the upstream ranking selector. new = 新季榜 for series and
# 新剧榜 for every other genre; all other labels are genre-independent.
RANK_GENRES = {
    "series": {
        "selected_items": "series_album",
        "boards": {
            "recommend": "series_album_hot_sc",
            "new": "series_album_new_rank",
        },
    },
    "comic_series": {
        "selected_items": "comic_series_rank",
        "boards": {
            "recommend": "comic_series_hot_rank",
            "hot": "comic_series_hot_play",
            "new": "comic_series_new_rank",
            "subscribe": "comic_series_subscribe",
            "hot_search": "comic_series_hot_search",
        },
    },
    "short_play": {
        "selected_items": "human",
        "boards": {
            "recommend": "human_hot_sc",
            "hot": "human_hot_play",
            "new": "human_new_rank",
            "subscribe": "human_subscribe",
            "hot_search": "human_hot_search",
            "must_watch": "human_must_watch",
            "followed": "human_followed",
        },
    },
    "ai_series": {
        "selected_items": "ai_playlet",
        "boards": {
            "recommend": "ai_playlet_hot_sc",
            "hot": "ai_playlet_hot_play",
            "new": "ai_playlet_new_rank",
            "subscribe": "ai_playlet_subscribe",
            "hot_search": "ai_playlet_hot_search",
            "must_watch": "ai_playlet_must_watch",
            "followed": "ai_playlet_followed",
        },
    },
}

# Backwards-compatible series-only mapping used by older callers/tests.
BOARDS = RANK_GENRES["series"]["boards"]


def boards_for(genre):
    config = RANK_GENRES.get(genre)
    return set(config["boards"]) if config else set()


def _selection(value):
    text = "" if value is None else str(value).strip()
    if not text:
        return ""
    parts = text.split(",")
    if len(parts) > 12 or any(not _SELECTION.fullmatch(part) for part in parts):
        raise ValueError("Ranking panel selection is invalid")
    return ",".join(parts)


def _entry(video, genre="series"):
    """Normalize one public ranking row without copying unrelated upstream state."""
    if not isinstance(video, dict):
        return None
    current = str(video.get("series_id") or video.get("book_id") or "")
    if not _ID.fullmatch(current):
        return None
    target = current
    if genre == "series":
        try:
            schema = urlsplit(str(video.get("jump_schema") or ""))
            values = parse_qs(schema.query).get("video_series_id", [])
            if (schema.scheme == "dragon8662" and schema.netloc.lower() == "videodetail"
                    and schema.path in ("", "/") and len(values) == 1 and _ID.fullmatch(values[0])):
                target = values[0]
        except ValueError:
            pass
    row = {
        "series_id": target,
        "title": video.get("title") or video.get("book_name") or video.get("series_title") or "",
        "cover": video.get("cover") or video.get("thumb_url") or "",
        "intro": video.get("video_desc") or video.get("intro") or video.get("series_intro") or "",
        "tags": rank_metadata.tags(video),
        # A series ranking row describes its newest season while the official
        # destination may open season one; only detail can supply target counts.
        "episode_cnt": video.get("episode_cnt", 0) if target == current else 0,
    }
    row.update(rank_metadata.metadata(video))
    if target != current:
        row["episode_cnt"] = 0
        for name in ("score", "scoreCount", "playCount", "followCount", "commentCount"):
            row.pop(name, None)
    return row


def _option_groups(rows, forced_type=None):
    groups = []
    if not isinstance(rows, list):
        return groups
    for row in rows[:20]:
        if not isinstance(row, dict):
            continue
        row_type = str(forced_type or row.get("type") or "").strip()[:80]
        row_name = str(row.get("row_name") or row.get("name") or "").strip()[:80]
        items, seen = [], set()
        for option in (row.get("items") or [])[:200]:
            if not isinstance(option, dict):
                continue
            value = option.get("selector_item_id")
            name = option.get("show_name") or option.get("name")
            if not isinstance(value, str) or not isinstance(name, str):
                continue
            value, name = value.strip(), name.strip()
            if len(value) > 80 or not name or len(name) > 80 or (value, name) in seen:
                continue
            seen.add((value, name))
            items.append({"id": value, "name": name})
        if row_type and items:
            groups.append({"type": row_type, "name": row_name, "items": items})
    return groups


def _selector_filters(view, selected_items, sub_selected_items):
    """Expose the real selector panel/background as CatalogFilters groups."""
    selector = view.get("cell_selector") if isinstance(view, dict) else None
    if not isinstance(selector, dict):
        return None
    outer = (selector.get("outer_row") or {}).get("items") if isinstance(selector.get("outer_row"), dict) else None
    board_item = None
    if isinstance(outer, list):
        for category in outer:
            if not isinstance(category, dict) or category.get("selector_item_id") != selected_items:
                continue
            sub = category.get("sub_cell_selector") or {}
            rows = (sub.get("outer_row") or {}).get("items") if isinstance(sub.get("outer_row"), dict) else None
            if isinstance(rows, list):
                board_item = next((item for item in rows if isinstance(item, dict)
                                   and item.get("selector_item_id") == sub_selected_items), None)
            break
    if not isinstance(board_item, dict):
        return None
    groups = []
    panel = board_item.get("panel_selector")
    if isinstance(panel, dict):
        groups.extend(_option_groups(panel.get("inner_rows")))
    background = board_item.get("background_selector")
    if isinstance(background, dict):
        groups.extend(_option_groups(background.get("inner_rows"), forced_type="rank_background"))
    return {"groups": groups} if groups else None


def read_rank_page(sdk, genre, board="recommend", continuation=None, panel="", background=""):
    """Read one official ranking page and preserve its server continuation."""
    config = RANK_GENRES.get(genre)
    if not config or board not in config["boards"]:
        raise ValueError("Unsupported ranking category or board")
    try:
        panel, background = _selection(panel), _selection(background)
    except ValueError:
        raise ValueError("Ranking panel selection is invalid") from None
    state = dict(continuation) if isinstance(continuation, dict) else {}
    if state:
        if (state.get("genre", genre) != genre or state.get("board", board) != board
                or state.get("panel", panel) != panel
                or state.get("background", background) != background):
            raise ValueError("Ranking continuation does not match its scope")
    state.setdefault("offset", 0)
    state.setdefault("session_uuid", str(uuid.uuid4()))
    state.update({"genre": genre, "board": board, "panel": panel, "background": background})
    offset = state["offset"]
    if isinstance(offset, bool) or not isinstance(offset, int) or not 0 <= offset <= 100000:
        raise ValueError("Ranking continuation offset is invalid")
    query = {
        "cell_id": CELL_ID, "tab_type": "26", "client_req_type": "2",
        "client_template": "2", "screen_width_px": "1350",
        "selected_items": config["selected_items"],
        "sub_selected_items": config["boards"][board],
        "session_uuid": state["session_uuid"],
    }
    if offset:
        query["offset"] = str(offset)
    if panel:
        query["panel_selected_items"] = panel
    if background:
        query["background_selected_items"] = background
    for name in ("session_id", "rank_version"):
        if state.get(name):
            query[name] = state[name]
    response = sdk.api("GET", "/reading/bookapi/bookmall/cell/change/v", extra_query=query, signed=True)
    data = response.get("data") if isinstance(response, dict) else None
    view = data.get("cell_view") if isinstance(data, dict) else None
    cells = view.get("cell_data") if isinstance(view, dict) else None
    if not isinstance(response, dict) or response.get("code") not in (0, "0") or not isinstance(cells, list):
        raise ValueError("Ranking response is incomplete")
    rows, seen = [], set()
    for cell in cells:
        videos = cell.get("video_data") if isinstance(cell, dict) else None
        if isinstance(videos, dict):
            videos = [videos]
        if not isinstance(videos, list):
            continue
        for video in videos:
            item = _entry(video, genre)
            if item is not None and item["series_id"] not in seen:
                seen.add(item["series_id"])
                rows.append(item)
    more = view.get("has_more", data.get("has_more", False)) in (True, 1, "1", "true")
    next_offset = view.get("next_offset", data.get("next_offset", offset + len(cells)))
    valid_offset = re.fullmatch(r"[0-9]{1,6}", str(next_offset)) is not None
    next_offset = int(next_offset) if valid_offset else offset
    has_more = bool(cells) and more and offset < next_offset <= 100000
    next_state = {**state, "offset": next_offset}
    # session_uuid is the client's request identity. session_id and rank_version
    # are distinct server-issued continuations required to advance the list.
    for name in ("session_id", "rank_version"):
        value = data.get(name) or view.get(name) or state.get(name) or ""
        if not isinstance(value, (str, int)) or isinstance(value, bool) or len(str(value)) > 1024:
            raise ValueError("Ranking continuation is invalid")
        next_state[name] = str(value)
    filters = (_selector_filters(view, config["selected_items"], config["boards"][board])
               or _selector_filters(data, config["selected_items"], config["boards"][board]))
    return {
        "items": rows,
        "hasMore": has_more,
        "continuation": next_state,
        **({"filters": filters} if filters else {}),
        "warning": "榜单分页暂时异常，已保留片单，请刷新重试" if more and not has_more else "",
    }


def read_series_rank_page(sdk, board="recommend", continuation=None):
    """Backwards-compatible wrapper for the series rankings contract."""
    return read_rank_page(sdk, "series", board, continuation)
