"""红果桌面片单元数据：统计、题材和系列季数。

参考：1.5.40 系列剧推荐榜、新季榜、剧集详情的公开字段。
流程：独立提取总季数或上新文案 → 保留题材顺序 → 归一统计与演职员。
参数：metadata(raw) / season_summary(raw) 接收字典，缺少证据就省略字段；仅用标准库。
"""
from __future__ import annotations

import json
import re
import unicodedata
from datetime import datetime, timedelta, timezone


def _text(value, limit=80):
    if value is None or isinstance(value, (dict, list, bool)):
        return ""
    return re.sub(r"\s+", " ", str(value)).strip()[:limit]


def _integer(value):
    if value is None or isinstance(value, bool):
        return None
    try:
        number = int(str(value).strip())
    except (TypeError, ValueError, OverflowError):
        return None
    return number if number >= 0 else None


def _first(raw, names):
    for name in names:
        value = raw.get(name)
        if value not in (None, "", False):
            return value
    return None


def _first_count(raw, names):
    return _integer(_first(raw, names))


def _item_text(value, limit=80):
    if isinstance(value, dict):
        for key in ("content", "name", "text", "title", "show_name"):
            item = value.get(key)
            if item not in (None, "", False):
                return _text(item, limit)
        return ""
    return _text(value, limit)


def _premiere(raw):
    for key in ("premiere", "online_time", "onlineTime", "create_time", "createTime"):
        value = raw.get(key)
        if isinstance(value, str):
            match = re.match(r"(\d{4})[-/](\d{1,2})[-/](\d{1,2})", value.strip())
            if match:
                return f"{match.group(1)}-{int(match.group(2)):02d}-{int(match.group(3)):02d}"
        stamp = _integer(value)
        if stamp and stamp > 10**12:
            stamp //= 1000
        if stamp and 946684800 <= stamp <= 4102444800:
            return datetime.fromtimestamp(stamp, timezone(timedelta(hours=8))).strftime("%Y-%m-%d")
    return ""


_SEASON_TOKEN = r"(?:[1-9][0-9]{0,2}|[一二两三四五六七八九十]{1,3})"
_SEASON_LABEL = re.compile(
    rf"(?:(?:共|全|总计){_SEASON_TOKEN}季|(?:已)?更新[至到]第?{_SEASON_TOKEN}季|第{_SEASON_TOKEN}季上新)")


def season_summary(raw):
    """Only explicit totals and released-season labels are totals, never a title or an index."""
    if not isinstance(raw, dict):
        return {}
    for key in ("seasonCount", "season_count", "season_cnt", "total_seasons", "total_season", "season_total"):
        count = _integer(raw.get(key))
        if count and count <= 999:
            return {"seasonCount": count}
    for key in ("seasonLabel", "sub_title_list", "series_sub_title_list", "secondary_infos",
                "secondary_info_list", "sub_title", "tags", "cover_tags", "tag_info"):
        rows = raw.get(key)
        for row in (rows[:40] if isinstance(rows, list) else [rows]):
            if not row:
                continue
            label = re.sub(r"\s+", "", unicodedata.normalize("NFKC", _item_text(row)))
            if _SEASON_LABEL.fullmatch(label):
                return {"seasonLabel": label}
    # A series marker is useful for a deferred overview but not a season count.
    flag = raw.get("is_multi_season")
    index = _integer(raw.get("season_index")) or 0
    if raw.get("multiSeason") is True or flag in (True, 1, "1", "true") or 1 < index <= 999:
        summary = {"multiSeason": True}
        if 1 < index <= 999:
            summary["seasonIndex"] = index
        return summary
    if flag in (False, 0, "0", "false") and not raw.get("related_album_id"):
        return {"seasonCount": 1}
    if re.fullmatch(r"[0-9]{8,24}", str(raw.get("related_album_id") or "")) and index:
        return {"multiSeason": True}
    return {}


def tags(raw):
    """Collect order-preserving real tags from standard and upstream fields."""
    if not isinstance(raw, dict):
        return []
    ordered = []
    seen = set()

    def add(value):
        if isinstance(value, dict):
            value = value.get("name") or value.get("content") or value.get("title")
        text = _text(value, 80)
        if text and text not in seen:
            seen.add(text)
            ordered.append(text)

    for name in ("tags", "category"):
        value = raw.get(name)
        if isinstance(value, list):
            for item in value[:80]:
                add(item)
        elif isinstance(value, str):
            for part in re.split(r"[·/|]", value):
                add(part)

    for field in ("sub_title_list", "series_sub_title_list"):
        subtitles = raw.get(field)
        if isinstance(subtitles, list):
            for item in subtitles[:40]:
                # 0 = season label, 23 = cast, 27 = hot value shown in its own metric.
                if isinstance(item, dict) and item.get("data_type") in (0, 23, 27):
                    continue
                text = _item_text(item)
                if "红果热度值" not in text:
                    add(text)
        elif isinstance(subtitles, str) and "红果热度值" not in subtitles:
            add(subtitles)

    secondary = raw.get("secondary_infos")
    if isinstance(secondary, list):
        for item in secondary[:40]:
            if isinstance(item, dict) and item.get("data_type") == 3:
                text = _item_text(item)
                if "红果热度值" not in text:
                    add(text)

    schema = raw.get("category_schema")
    parsed = schema
    if isinstance(schema, str) and schema.strip().startswith("["):
        try:
            parsed = json.loads(schema)
        except ValueError:
            parsed = None
    if isinstance(parsed, list):
        for item in parsed[:40]:
            add(item)
    elif isinstance(schema, str) and not schema.strip().startswith("["):
        for name in re.findall(r'"name"\s*:\s*"([^"]+)"', schema):
            add(name)
    return ordered[:12]


def _cast(raw):
    source = _first(raw, ("cast", "celebrities", "celebrity_list", "actors"))
    if isinstance(source, dict):
        source = [source]
    if not isinstance(source, list):
        source = []
    role_labels = {0: "主演", 1: "配角", 2: "客串", 3: "配音", 4: "参演"}
    result, seen = [], set()
    for item in source[:40]:
        if isinstance(item, dict):
            name = _text(_first(item, (
                "name", "nickname", "nick_name", "user_name", "演员", "star_name", "celebrity_name",
            )), 80)
            if not name:
                continue
            kind = _text(_first(item, ("group_type", "groupType", "kind")), 40)
            role_type = None
            for key in ("role_type", "roleType"):
                value = item.get(key)
                if value not in (None, ""):
                    role_type = value
                    break
            if not kind and role_type is not None:
                index = _integer(role_type)
                if index in role_labels:
                    kind = role_labels[index]
            role = _text(_first(item, (
                "role", "role_name", "roleName", "角色", "sub_title",
            )), 80)
            avatar = _text(_first(item, (
                "avatar", "avatar_url", "avatarUrl", "user_avatar", "头像", "head_image",
            )), 2000)
            entry = {"name": name}
            if kind:
                entry["kind"] = kind
            if role:
                entry["role"] = role
            if avatar.startswith(("https://", "http://")):
                entry["avatar"] = avatar
        else:
            name = _text(item, 80)
            if not name:
                continue
            entry = {"name": name}
        key = (entry["name"], entry.get("kind", ""), entry.get("role", ""))
        if key in seen:
            continue
        seen.add(key)
        result.append(entry)
        if len(result) >= 20:
            break
    if not result:
        subtitles = raw.get("sub_title_list")
        if isinstance(subtitles, list):
            for item in subtitles[:20]:
                if not isinstance(item, dict) or item.get("data_type") != 23:
                    continue
                name = _item_text(item)
                if name and (name, "", "") not in seen:
                    seen.add((name, "", ""))
                    result.append({"name": name})
    return result


def metadata(raw):
    """Return only populated normalized metadata fields from an API row."""
    if not isinstance(raw, dict):
        return {}
    result = season_summary(raw)

    score = _text(_first(raw, ("score", "series_score", "seriesScore")), 20)

    recommend = _text(_first(raw, ("recommendText", "recommend_text")), 80)
    heat = _text(_first(raw, ("heatText", "heat_text")), 80)
    like = _text(_first(raw, ("likeText", "like_text")), 80)
    favorite = _text(_first(raw, ("favoriteText", "favorite_text")), 80)
    expect = _text(_first(raw, ("expectText", "expect_text")), 80)
    reserve = _text(_first(raw, ("reserveText", "reserve_text")), 80)
    score_from_metric = ""

    def take(value, forced=None):
        nonlocal recommend, heat, like, favorite, expect, reserve, score_from_metric
        text = _text(value, 80)
        if not text:
            return
        kind = forced
        if kind is None:
            if text.startswith(("评分", "评分 ")):
                kind = "score"
            elif "推荐" in text:
                kind = "recommend"
            elif "热搜" in text:
                kind = "recommend"
            elif "热度" in text:
                kind = "heat"
            elif "点赞" in text:
                kind = "like"
            elif "收藏" in text:
                kind = "favorite"
            elif "期待" in text:
                kind = "expect"
            elif "预约" in text:
                kind = "reserve"
        if kind == "recommend" and not recommend:
            recommend = text
        elif kind == "heat" and not heat:
            heat = text
        elif kind == "like" and not like:
            like = text
        elif kind == "favorite" and not favorite:
            favorite = text
        elif kind == "expect" and not expect:
            expect = text
        elif kind == "reserve" and not reserve:
            reserve = text
        elif kind == "score" and not score_from_metric:
            score_from_metric = text

    recommendation = raw.get("rec_text_item")
    if isinstance(recommendation, dict):
        take(recommendation.get("RecommendText") or recommendation.get("recommend_text"))
    take(raw.get("rec_text"))
    secondary = raw.get("secondary_info_list")
    if isinstance(secondary, list):
        for item in secondary[:20]:
            if not isinstance(item, dict):
                continue
            kind = item.get("rec_type")
            forced = ("score" if kind == 21 else "heat" if kind == 50
                      else "like" if kind == 0 else "favorite" if kind == 5 else None)
            plain = _text(item.get("content"), 80)
            if forced and not {
                "score": "评分" in plain, "heat": "热度" in plain,
                "like": "点赞" in plain, "favorite": "收藏" in plain,
            }[forced]:
                # rec_type 0 also labels shares; never relabel a real non-like metric.
                forced = None
            take(item.get("content"), forced)
    if not score and score_from_metric:
        match = re.search(r"\d+(?:\.\d+)?", score_from_metric)
        if match:
            score = match.group(0)
    if not heat:
        fallback = ""
        for field in ("sub_title_list", "series_sub_title_list", "secondary_infos"):
            values = raw.get(field)
            if not isinstance(values, list):
                continue
            for item in values[:40]:
                text = _item_text(item)
                if "红果热度值" in text:
                    heat = text
                    break
                if (not fallback and isinstance(item, dict) and item.get("data_type") == 27
                        and text):
                    # Browse cells expose the hot value as a bare number beside a flame icon.
                    if "热度" in text:
                        fallback = text
                    elif re.fullmatch(r"\d+(?:\.\d+)?\s*(?:万|亿)?", text):
                        fallback = text + "热度"
            if heat:
                break
        if not heat and fallback:
            heat = fallback
    if score:
        result["score"] = score
    for name, value in (("recommendText", recommend), ("heatText", heat),
                        ("likeText", like), ("favoriteText", favorite),
                        ("expectText", expect), ("reserveText", reserve)):
        if value:
            result[name] = value

    counts = {
        "scoreCount": ("scoreCount", "score_count", "score_cnt", "score_user_count",
                       "rating_count", "rated_count"),
        "playCount": ("playCount", "play_count", "play_cnt", "series_play_cnt",
                      "video_play_cnt"),
        "followCount": ("followCount", "follow_count", "followed_cnt", "followed_count",
                        "favorite_count", "collect_count"),
        "diggCount": ("diggCount", "digg_count", "digg_cnt", "series_digged_count",
                      "digged_count"),
        "hotScore": ("hotScore", "hot_score"),
        "commentCount": ("commentCount", "comment_count", "book_comment_count",
                         "book_comment_num", "series_comment_count", "total_comment_count"),
    }
    for name, aliases in counts.items():
        value = _first_count(raw, aliases)
        if value is not None:
            result[name] = value

    copyright_text = _text(_first(raw, ("copyright", "series_copyright")), 200)
    if copyright_text:
        result["copyright"] = copyright_text
    producer = _text(_first(raw, (
        "producer", "producerName", "producer_name", "production_company",
        "productionCompany",
    )), 120)
    if not producer:
        celebrities = raw.get("celebrities") or raw.get("celebrity_list") or []
        if isinstance(celebrities, list):
            for item in celebrities[:20]:
                if not isinstance(item, dict):
                    continue
                role = _text(_first(item, (
                    "group_type", "groupType", "kind", "role", "role_name",
                    "roleName", "角色",
                )), 80)
                kind = _text(_first(item, (
                    "celebrity_type", "celebrityType", "role_type", "roleType",
                )), 40)
                if "出品" in role or "出品" in kind:
                    producer = _text(_first(item, (
                        "nickname", "name", "user_name", "演员",
                    )), 120)
                    break
    if producer:
        result["producer"] = producer

    cast = _cast(raw)
    if cast:
        result["cast"] = cast

    status = _text(_first(raw, ("status", "series_status_text")), 40)
    if status:
        result["status"] = status
    premiere = _premiere(raw)
    if premiere:
        result["premiere"] = premiere
    return result
