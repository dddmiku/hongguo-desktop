"""红果桌面季信息。参考既有全部季及公开详情字段，使用现有 SDK、标准库。

summaries(ids) 只读一批公开详情并投影季数，不把首集预览写入完整剧集缓存；
overview(series_id) 继续独立验证系列成员和选集，resolve 只定位相邻季。

The mobile detail response has ``is_multi_season``, ``related_album_id`` and
``season_index``. Search results are discovery candidates, never season links.
A complete related-plan family is accepted only with explicit pagination end,
known matching content type, a compatible title/album identity and consecutive
season numbers. Next-season jumps still require the immediately following
playable index. No media/account data is retained.
"""
from __future__ import annotations

from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from dataclasses import dataclass
import json
from pathlib import Path
import re
import threading
import time
import unicodedata
from rank_metadata import season_summary


_ID = re.compile(r"[0-9]{8,24}\Z")
_NUMBER = r"(?:[0-9]{1,2}|[零〇一二两三四五六七八九十]{1,3})"
_SUFFIX = re.compile(rf"(?:第\s*({_NUMBER})|(?<![0-9零〇一二两三四五六七八九十百千])({_NUMBER}))\s*(?:季|部)\Z")
_RELATED_SEASON_TAG = re.compile(rf"^第\s*({_NUMBER})\s*季$")
_RELATED_PLAN_PATH = "/reading/bookapi/plan/v1/"
_EXACT_RELATED_COUNT = re.compile(rf"^(?:共|全|总计)({_NUMBER})季$")
_BRACKET = re.compile(r"\(([^()]*)\)\Z")
_DIGIT_SUFFIX = re.compile(r"(?<![0-9])([1-9][0-9]?)\Z")
_SPECIAL = re.compile(r"番外|合集|合辑|花絮|特辑|特别篇|总集篇|剪辑|精编|重制|新版|翻拍|剧场版|真人版|动漫版|漫剧版|AI版", re.I)
_CN = {char: index for index, char in enumerate("零一二三四五六七八九")}
_CN.update({"〇": 0, "两": 2})


class SeasonLookupError(RuntimeError):
    """Fixed diagnostic only; upstream bodies and exceptions are never copied."""


def _integer(value, default=0):
    if isinstance(value, bool):
        return default
    try:
        return max(0, int(value))
    except (TypeError, ValueError, OverflowError):
        return default


def _season_number(text):
    text = text.strip()
    if text.isascii() and text.isdigit():
        value = int(text)
    elif "十" in text:
        if text.count("十") != 1:
            return 0
        tens, units = text.split("十")
        if len(tens) > 1 or len(units) > 1 or (tens and tens not in _CN) or (units and units not in _CN):
            return 0
        value = (_CN[tens] if tens else 1) * 10 + (_CN[units] if units else 0)
    elif len(text) == 1 and text in _CN:
        value = _CN[text]
    else:
        return 0
    return value if 1 <= value <= 99 else 0


@dataclass(frozen=True)
class SeasonTitle:
    base: str
    index: int
    explicit: bool
    safe: bool


def parse_season_title(title) -> SeasonTitle:
    """Remove one terminal season marker, retaining all other title qualifiers."""
    text = unicodedata.normalize("NFKC", str(title or "")).strip()
    if not text or len(text) > 200 or _SPECIAL.search(text):
        return SeasonTitle(text, 1, False, False)
    end = len(text)
    bracket = _BRACKET.search(text)
    marker = bracket.group(1).strip() if bracket else text
    match = _SUFFIX.search(marker)
    if match and (not bracket or match.start() == 0):
        index = _season_number(match.group(1) or match.group(2))
        end = bracket.start() if bracket else match.start()
    elif bracket and re.fullmatch(_NUMBER, marker):
        index, end = _season_number(marker), bracket.start()
    elif not bracket and (match := _DIGIT_SUFFIX.search(text)):
        index, end = _season_number(match.group(1)), match.start()
    else:
        return SeasonTitle(text, 1, False, True)
    base = text[:end].rstrip(" \t-—_:：·")
    if not index or not base:
        return SeasonTitle(text, 1, False, False)
    return SeasonTitle(base, index, True, True)


def _base_key(value):
    return re.sub(r"\s+", " ", unicodedata.normalize("NFKC", value)).strip().casefold()


def _actors(meta):
    source = meta.get("celebrities") or meta.get("actors") or []
    if not isinstance(source, list):
        return []
    names = []
    for actor in source[:20]:
        name = actor.get("nickname") or actor.get("演员") if isinstance(actor, dict) else actor
        if name:
            name = _base_key(str(name))
            if name not in names:
                names.append(name)
    return names


def _kind(meta):
    value = meta.get("content_type") or meta.get("genre") or meta.get("contentType")
    return str(value).strip().casefold() if value not in (None, "", 0, "0") else ""


_ANIMATED_KINDS = {"comic_series", "ai_series", "2", "3", "1004", "1007"}


def _same_kind(current, candidate, *, require_known):
    left, right = _kind(current), _kind(candidate)
    if require_known and (not left or not right):
        return False
    if left and right and left != right:
        # Upcoming comic/AI seasons use content_type 1007 while released ones use 1004.
        if not ({left, right} <= {"1004", "1007"}):
            return False
    # AI adaptations can share the broad content_type with live-action plays.
    left_ai, right_ai = current.get("ai_usage_type"), candidate.get("ai_usage_type")
    if left_ai is not None and right_ai is not None and str(left_ai) != str(right_ai):
        return False
    return True


def _same_cast(current, candidate):
    left, right = _actors(current)[:2], _actors(candidate)[:2]
    if not left and not right:
        # Castless animation is normal; live-action needs positive cast evidence.
        return _kind(current) in _ANIMATED_KINDS
    if not left or not right:
        return False
    return set(left) == set(right)


def _official(meta):
    album = str(meta.get("related_album_id") or "")
    index = _integer(meta.get("season_index"))
    # Some official detail responses omit the switch while retaining album/index.
    # An explicitly disabled switch must not become an official relation.
    enabled = "is_multi_season" not in meta or meta.get("is_multi_season") in (True, 1, "1", "true")
    return (album, index) if enabled and _ID.fullmatch(album) and index else None


def _released_indexes(bundle):
    """Only seasons with playable episodes count as released seasons for tags."""
    return sorted(number for number, member in bundle["members"]
                  if _integer(member["series"].get("totalEpisodes")) > 0)


def _needs_identity_detail(current, candidate):
    """Supplement only plausible identity omissions; a title never proves a link."""
    official = _official(current)
    if not official or _official(candidate) or not _same_kind(current, candidate, require_known=False):
        return False
    if ("is_multi_season" in candidate
            and candidate["is_multi_season"] not in (True, 1, "1", "true")):
        return False
    album = candidate.get("related_album_id") or ""
    if _ID.fullmatch(album):
        return album == official[0] and not candidate["season_index"]
    left, right = parse_season_title(current["title"]), parse_season_title(candidate["title"])
    return left.safe and right.safe and _base_key(left.base) == _base_key(right.base)


def _metadata(sid, raw, *, from_batch=False):
    """Whitelist structural identity fields from the raw mobile response."""
    if (not isinstance(raw, dict) or not raw or not str(raw.get("series_title") or raw.get("title") or "").strip()
            or raw.get("series_id") not in (None, "") and str(raw["series_id"]) != sid):
        raise SeasonLookupError("剧集季信息暂时不可用")
    episodes = [row for name in ("video_list", "video_list_unique")
                for row in (raw[name] if isinstance(raw.get(name), list) else []) if isinstance(row, dict)]
    indexes = {_integer(row.get("vid_index")) for row in episodes}
    indexes.discard(0)
    playable = {_integer(row.get("vid_index")) for row in episodes
                if str(row.get("vid") or row.get("video_id") or "").strip()}
    playable.discard(0)
    total = _integer(raw.get("total_episode")) or len(indexes)
    tags = raw.get("tags") or raw.get("category") or re.findall(r'"name"\s*:\s*"([^"]+)"', str(raw.get("category_schema") or ""))
    if isinstance(tags, str):
        tags = [part.strip() for part in tags.split("/") if part.strip()]
    actors = raw.get("actors") or raw.get("celebrities") or []
    actors = [str(actor.get("演员") or actor.get("nickname") or "") if isinstance(actor, dict)
              else str(actor) for actor in actors] if isinstance(actors, list) else []
    cover = str(raw.get("series_cover") or raw.get("cover") or raw.get("thumb_url") or "")
    series = {"id": sid, "title": str(raw.get("series_title") or raw.get("title") or "")[:200],
              "cover": cover if cover.startswith("https://") else "",
              "intro": str(raw.get("series_intro") or raw.get("intro") or "")[:2000],
              "totalEpisodes": total, "tags": [str(tag)[:80] for tag in tags[:12]] if isinstance(tags, list) else [],
              "actors": [actor for actor in actors if actor][:20], "score": str(raw.get("score") or "")[:20]}
    return {"id": sid, "title": str(raw.get("series_title") or raw.get("title") or "")[:200],
            "content_type": raw.get("content_type"), "genre": raw.get("genre"),
            "ai_usage_type": raw.get("ai_usage_type"),
            **({"is_multi_season": raw["is_multi_season"]} if "is_multi_season" in raw else {}),
            "related_album_id": str(raw.get("related_album_id") or ""),
            "season_index": _integer(raw.get("season_index")),
            "season_summary": season_summary(raw),
            "celebrities": [{"nickname": name} for name in _actors(raw)], "series": series,
            "first_episode": min(playable) if playable else None,
            # A batch may return only preview episode rows. Count them only after
            # a matched season has been read as a single full-series response.
            "total_complete": not from_batch or bool(_integer(raw.get("total_episode")))}


def _related_metadata(sid, row, number, album):
    """Project one verified 相关作品 season row into the same metadata shape."""
    title = str(row.get("title") or row.get("series_title") or "").strip()[:200]
    if not title:
        return None
    cover = str(row.get("cover") or row.get("series_cover") or row.get("horiz_cover") or "")
    intro = str(row.get("video_desc") or row.get("series_intro") or "")[:2000]
    episode_count = _integer(row.get("episode_cnt") or row.get("total_episode"))
    series = {
        "id": sid, "title": title,
        "cover": cover if cover.startswith("https://") else "",
        "intro": intro, "totalEpisodes": episode_count,
        "tags": [], "actors": [], "score": str(row.get("score") or "")[:20],
    }
    return {
        "id": sid, "title": title,
        "content_type": row.get("content_type"), "genre": row.get("genre"),
        "ai_usage_type": row.get("ai_usage_type"),
        "is_multi_season": True,
        "related_album_id": album,
        "season_index": number,
        "season_summary": {"multiSeason": True, "seasonIndex": number},
        "celebrities": [], "series": series,
        "first_episode": 1 if episode_count > 0 else None,
        "total_complete": True,
    }


class SeasonResolver:
    """Read-only overview and next-season discovery share one candidate snapshot.

    Found results live for ten minutes, partial/empty results for two minutes.
    Mandatory-read failures propagate without replacing successful snapshots.
    Refresh callers bypass cached results and join any lookup already in flight.
    """
    def __init__(self, sdk, detail, read, *, capacity=128, ttl=600, empty_ttl=120, clock=time.monotonic,
                 search_fallback=None, store_path=None, summary_ttl=86400):
        self.sdk, self.detail, self.read = sdk, detail, read
        self.search_fallback = search_fallback
        self.capacity = max(1, min(256, int(capacity)))
        self.ttl = max(1, min(3600, float(ttl)))
        self.empty_ttl = max(1, min(self.ttl, float(empty_ttl)))
        self.clock = clock
        self.values = OrderedDict()
        self.running = {}
        self._sequence = 0
        self.condition = threading.Condition()
        self._store_path = Path(store_path) if store_path else None
        self._summary_ttl = max(60.0, float(summary_ttl))
        self._summary_store = OrderedDict()
        self._summary_store_lock = threading.Lock()
        self._summary_io_lock = threading.Lock()
        self._summary_meta = OrderedDict()
        self._summary_meta_ttl = 30.0
        self._load_summary_store()

    def _load_summary_store(self):
        if self._store_path is None or not self._store_path.is_file():
            return
        try:
            raw = json.loads(self._store_path.read_text(encoding="utf-8"))
            if not isinstance(raw, dict) or raw.get("version") != 2:
                return
            entries = raw.get("entries")
            if not isinstance(entries, dict):
                return
            now = time.time()
            for sid, item in entries.items():
                if not isinstance(sid, str) or not _ID.fullmatch(sid) or not isinstance(item, dict):
                    continue
                at = item.get("at")
                summary = item.get("summary")
                if (not isinstance(at, (int, float)) or at > now + 300 or now - at > self._summary_ttl
                        or not isinstance(summary, dict) or not summary):
                    continue
                self._summary_store[sid] = (float(at), dict(summary))
            while len(self._summary_store) > 2048:
                self._summary_store.popitem(last=False)
        except Exception:
            self._summary_store.clear()

    def _persist_summaries(self, updates):
        if self._store_path is None or not updates:
            return
        now = time.time()
        with self._summary_io_lock:
            with self._summary_store_lock:
                for sid, summary in updates.items():
                    if not isinstance(sid, str) or not _ID.fullmatch(sid) or not isinstance(summary, dict) or not summary:
                        continue
                    summary = dict(summary)
                    # Freshness is an in-memory property. A persisted count is only
                    # a hint after restart and must be revalidated by the client.
                    summary.pop("seasonVerified", None)
                    self._summary_store.pop(sid, None)
                    self._summary_store[sid] = (now, summary)
                while len(self._summary_store) > 2048:
                    self._summary_store.popitem(last=False)
                snapshot = {sid: {"at": at, "summary": summary}
                            for sid, (at, summary) in self._summary_store.items()
                            if now - at <= self._summary_ttl}
            try:
                self._store_path.parent.mkdir(parents=True, exist_ok=True)
                part = self._store_path.with_name(self._store_path.name + ".part")
                part.write_text(json.dumps({"version": 2, "entries": snapshot}, ensure_ascii=False), encoding="utf-8")
                part.replace(self._store_path)
            except Exception:
                pass

    def _persisted_summary(self, sid):
        if self._store_path is None:
            return None
        with self._summary_store_lock:
            item = self._summary_store.get(sid)
            if not item:
                return None
            if time.time() - item[0] > self._summary_ttl:
                self._summary_store.pop(sid, None)
                return None
            self._summary_store.move_to_end(sid)
            return dict(item[1])

    def _remember_summary_meta(self, rows):
        now = time.monotonic()
        with self.condition:
            for sid, meta in rows.items():
                if not _ID.fullmatch(str(sid or "")) or not isinstance(meta, dict):
                    continue
                self._summary_meta.pop(sid, None)
                self._summary_meta[sid] = (now, deepcopy(meta))
            while len(self._summary_meta) > 256:
                self._summary_meta.popitem(last=False)

    def _summary_current(self, sid):
        with self.condition:
            item = self._summary_meta.get(sid)
            if not item:
                return None
            at, meta = item
            if time.monotonic() - at > self._summary_meta_ttl:
                self._summary_meta.pop(sid, None)
                return None
            self._summary_meta.move_to_end(sid)
            return deepcopy(meta)

    def clear(self):
        with self.condition:
            self.values.clear()
            self._summary_meta.clear()
            for flight in self.running.values():
                flight["superseded"] = True

    def resolve(self, series_id, *, refresh=False):
        return self._lookup(series_id, "resolve", "查找下一季", self._resolve, refresh)

    def overview(self, series_id, refresh=False, *, summary_only=False):
        if summary_only:
            return self._lookup(series_id, "summary_overview", "读取全部季",
                                lambda sid, bundle: self._overview(sid, bundle, summary_only=True),
                                refresh, require_episode_totals=False)
        return self._lookup(series_id, "overview", "读取全部季", self._overview, refresh)

    def summaries(self, ids):
        """A viewport needs at most one detail batch; never search for every card."""
        if not 1 <= len(ids) <= 20 or any(not isinstance(sid, str) or not _ID.fullmatch(sid) for sid in ids):
            raise ValueError("剧集列表不正确")
        ids = list(dict.fromkeys(ids))
        result = {}
        with self.condition:
            for sid in ids:
                entry = self.values.get(sid)
                if not entry or entry[0] <= self.clock():
                    continue
                bundle = entry[1]
                if bundle["ambiguous"] or not bundle["safe"]:
                    continue
                indexes = _released_indexes(bundle)
                all_indexes = sorted(number for number, _ in bundle["members"])
                contiguous = all_indexes == list(range(1, len(all_indexes) + 1))
                if bundle["complete"] and contiguous and indexes:
                    result[sid] = {"seasonCount": len(indexes), "seasonVerified": True}
                elif bundle["current"]["season_summary"] and (
                        "seasonCount" in bundle["current"]["season_summary"]
                        or "seasonLabel" in bundle["current"]["season_summary"]):
                    result[sid] = dict(bundle["current"]["season_summary"])
                elif len(indexes) > 1 and max(indexes) <= 999:
                    result[sid] = {"multiSeason": True, "seasonIndex": max(indexes)}
                elif bundle["current"]["season_summary"]:
                    result[sid] = dict(bundle["current"]["season_summary"])
            for sid in ids:
                if sid in result:
                    continue
                persisted = self._persisted_summary(sid)
                if persisted:
                    result[sid] = persisted
        missing = [sid for sid in ids if sid not in result]
        if missing:
            # Do not use get_episodes_batch: it can cache the one-episode previews.
            rows = self.read("读取季数", lambda: self._details(missing, errors={}))
            self._remember_summary_meta(rows)
            persist_updates = {}
            for sid, meta in rows.items():
                summary = meta["season_summary"]
                if summary:
                    result[sid] = summary
                    if "seasonCount" in summary or "seasonLabel" in summary:
                        persist_updates[sid] = summary
            if persist_updates:
                self._persist_summaries(persist_updates)
        return result

    def _lookup(self, series_id, operation, label, build, refresh, *, require_episode_totals=True):
        sid = str(series_id or "")
        if not _ID.fullmatch(sid):
            raise ValueError("剧集标识不正确")
        with self.condition:
            joined = None
            while sid in self.running:
                joined = self.running[sid]
                while not joined["done"]:
                    self.condition.wait(timeout=30)
                if joined.get("error") is not None:
                    raise joined["error"]
                if operation in joined["bundle"]["results"]:
                    return deepcopy(joined["bundle"]["results"][operation])
                if operation == "summary_overview" and "overview" in joined["bundle"]["results"]:
                    return deepcopy(joined["bundle"]["results"]["overview"])
            entry = self.values.get(sid)
            if joined is not None and (not require_episode_totals or joined["bundle"].get("episode_totals_ready", True)):
                # Even refresh callers consume the discovery they joined. Its
                # result survives cache eviction until all waiters have read it.
                bundle = deepcopy(joined["bundle"])
                deadline = joined["deadline"]
            elif not refresh and entry and entry[0] > self.clock() and (
                    not require_episode_totals or entry[1].get("episode_totals_ready", True)):
                self.values.move_to_end(sid)
                if operation in entry[1]["results"]:
                    return deepcopy(entry[1]["results"][operation])
                if operation == "summary_overview" and "overview" in entry[1]["results"]:
                    return deepcopy(entry[1]["results"]["overview"])
                bundle = deepcopy(entry[1])
                deadline = entry[0]
            else:
                bundle = None
                deadline = None
            new_snapshot = bundle is None
            previous = deepcopy(entry[1]) if entry is not None else None
            if new_snapshot:
                self._sequence += 1
                generation = self._sequence
            else:
                generation = bundle["_generation"]
            flight = {"done": False, "generation": generation, "working": bundle,
                      "previous": previous, "pending_families": [],
                      "superseded": bool(joined and joined.get("superseded"))}
            self.running[sid] = flight
        try:
            def load():
                nonlocal bundle
                if bundle is None:
                    bundle = self._collect(sid, previous=previous, flight=flight,
                                           require_episode_totals=require_episode_totals)
                    bundle["_generation"] = generation
                result = build(sid, bundle)
                if self._retain_members(bundle, previous):
                    result = build(sid, bundle)
                return result
            result = self.read(label, load)
            bundle["results"][operation] = deepcopy(result)
            members_changed = previous is not None and {
                (number, member["id"]) for number, member in previous["members"]} != {
                (number, member["id"]) for number, member in bundle["members"]}
            with self.condition:
                now = self.clock()
                # Views filled from an older cached family retain that family's
                # generation. They cannot overwrite a refresh from another sid.
                flight["superseded"] = flight["superseded"] or any(
                    cached[1]["_generation"] > generation and self._related_snapshot(cached[1], bundle, previous)
                    for cached in self.values.values())
                for key in list(self.values):
                    cached = self.values[key]
                    if (cached[0] <= now or not flight["superseded"] and (new_snapshot or members_changed) and
                            (self._same_family(cached[1], bundle) or previous is not None
                             and self._same_family(cached[1], previous))):
                        self.values.pop(key)
                duration = self.ttl if bundle.get("complete", True) and any(
                    value["status"] == "found" for value in bundle["results"].values()) else self.empty_ttl
                expires = min(deadline, now + duration) if deadline is not None else now + duration
                if bundle.get("verified_until"):
                    expires = min(expires, *(bundle["verified_until"][member["id"]]
                                            for _, member in bundle["members"]))
                if expires > now and not flight["superseded"]:
                    self._supersede_older_flights(flight, bundle, previous)
                    official = _official(bundle["current"])
                    if official and not bundle["ambiguous"]:
                        # A verified public album snapshot can be viewed from any
                        # member without searching and reading every season again.
                        for number, member in bundle["members"]:
                            if member["id"] == sid or (_official(member) or (None,))[0] != official[0]:
                                continue
                            # Cached public snapshots are copied before reading;
                            # aliases can share immutable members without storing
                            # the same large family once per season in memory.
                            alias = dict(bundle)
                            alias.update(current=member, index=number,
                                         safe=parse_season_title(member["title"]).safe, results={})
                            self.values[member["id"]] = (expires, alias)
                            self.values.move_to_end(member["id"])
                    self.values[sid] = (expires, deepcopy(bundle))
                    self.values.move_to_end(sid)
                while len(self.values) > self.capacity:
                    self.values.popitem(last=False)
                flight.update(bundle=bundle, deadline=expires)
                if expires > now and not flight["superseded"] and not bundle["ambiguous"] and bundle["safe"]:
                    indexes = _released_indexes(bundle)
                    all_indexes = sorted(number for number, _ in bundle["members"])
                    contiguous = all_indexes == list(range(1, len(all_indexes) + 1))
                    persist_summary = None
                    if bundle.get("complete", True) and contiguous and indexes:
                        persist_summary = {"seasonCount": len(indexes), "seasonVerified": True}
                    elif len(indexes) > 1 and max(indexes) <= 999:
                        persist_summary = {"multiSeason": True, "seasonIndex": max(indexes)}
                    if persist_summary:
                        official = _official(bundle["current"])
                        updates = {sid: persist_summary}
                        if official:
                            for _, member in bundle["members"]:
                                if (_official(member) or (None,))[0] == official[0]:
                                    updates[member["id"]] = persist_summary
                        self._persist_summaries(updates)
            return result
        except Exception as error:
            flight["error"] = error
            raise
        finally:
            with self.condition:
                flight["done"] = True
                self.running.pop(sid, None)
                self.condition.notify_all()

    def _track_snapshot(self, flight, bundle):
        if flight is None:
            return
        with self.condition:
            flight["working"] = bundle
            if any(self._related_snapshot(newer, bundle, flight["previous"])
                   for newer in flight["pending_families"]):
                flight["superseded"] = True
            flight["pending_families"].clear()

    def _supersede_older_flights(self, flight, bundle, previous):
        # Keep publication order in the active flights themselves. No historical
        # family/generation map survives cache eviction. A mandatory detail read
        # may still be pending, so retain bounded structural family identities
        # until its response identifies that flight's family.
        families = [self._family_identity(bundle)]
        if previous is not None and not self._same_family(bundle, previous):
            families.append(self._family_identity(previous))
        for other in self.running.values():
            if other is flight or other["generation"] >= flight["generation"] or other["superseded"]:
                continue
            for family in families:
                if self._related_snapshot(family, other["working"], other["previous"]):
                    other["superseded"] = True
                    other["pending_families"].clear()
                    break
                if other["working"] is None:
                    pending = other["pending_families"]
                    if len(pending) >= 256:
                        # An indefinitely stalled, unidentified read must not
                        # turn completed publications into an unbounded journal.
                        other["superseded"] = True
                        pending.clear()
                        break
                    pending.append(family)

    @staticmethod
    def _family_identity(bundle):
        keys = ("title", "related_album_id", "season_index", "is_multi_season",
                "content_type", "genre", "ai_usage_type", "celebrities", "actors")
        return {"current": {key: deepcopy(bundle["current"][key])
                            for key in keys if key in bundle["current"]}}

    def _related_snapshot(self, candidate, bundle, previous):
        return (bundle is not None and self._same_family(candidate, bundle)
                or previous is not None and self._same_family(candidate, previous))

    def _details(self, ids, *, errors=None):
        # The current series is mandatory. Discovery candidates are optional:
        # callers supplying an error map can retain every successful batch/row.
        result = {}
        ids = list(dict.fromkeys(ids))
        for start in range(0, len(ids), 20):
            batch = ids[start:start + 20]
            try:
                raw = self.sdk.api("POST", "/novel/player/multi_video_detail/v1/",
                                   body=self.sdk._episodes_body(",".join(batch)))
                data = raw.get("data") if isinstance(raw, dict) else None
                if not isinstance(data, dict):
                    raise SeasonLookupError("剧集季信息暂时不可用")
            except Exception as error:
                if errors is None:
                    raise
                errors.update((sid, error) for sid in batch)
                continue
            for sid in batch:
                try:
                    entry = data.get(sid)
                    video = entry.get("video_data") if isinstance(entry, dict) else None
                    result[sid] = _metadata(sid, video, from_batch=len(batch) > 1)
                except Exception as error:
                    if errors is None:
                        raise
                    errors[sid] = error
        return result

    def _search(self, query):
        # The current title is already verified metadata. Search its main/base
        # title once and let _collect validate all candidates against the album.
        # Import here because public search reuses this module's title parser.
        from search import fallback_query
        discovery = fallback_query(query) or query
        # Question-and-subtitle titles behave like colon subtitles upstream.
        # A terminal grammatical particle can hide the related search family;
        # dropping it changes discovery only, never the official album check.
        split = re.split(r"[？?]", discovery, maxsplit=1)
        if len(split) == 2 and split[1].strip() and len(split[0].strip()) >= 3:
            discovery = split[0].strip()
            if discovery.endswith("的"):
                discovery = discovery[:-1]
        try:
            mobile = self._search_query(discovery, family_base=query)
        except Exception as original:
            if self.search_fallback is None:
                raise
            try:
                supplemental = self._fallback_candidates(query)
            except Exception:
                raise original from None
            if not supplemental:
                raise original from None
            # Website suggestions are bounded discovery candidates, not a claim
            # that every official season has been enumerated.
            from search import SearchRows
            return SearchRows(supplemental, complete=False)
        family = _base_key(parse_season_title(query).base)
        indexes = {parsed.index for row in mobile if (parsed := parse_season_title(row["title"])).safe
                   and _base_key(parsed.base) == family}
        gaps = bool(indexes) and (min(indexes) > 1 or max(indexes) - min(indexes) + 1 > len(indexes))
        if self.search_fallback is None or getattr(mobile, "complete", True) and len(indexes) > 1 and not gaps:
            return mobile
        from search import SearchRows
        try:
            supplemental = self._fallback_candidates(query)
        except Exception:
            if not mobile:
                raise SeasonLookupError("关联季的搜索来源暂时不可用") from None
            return SearchRows(mobile, complete=False)
        merged = list(mobile)
        seen = {row["id"] for row in merged}
        for row in supplemental:
            if row["id"] in seen:
                continue
            merged.append(row)
            seen.add(row["id"])
            if len(merged) == 128:
                break
        return SearchRows(merged, complete=False)

    def _fallback_candidates(self, query):
        rows = self.search_fallback(query)
        if not isinstance(rows, list):
            raise SeasonLookupError("关联季的搜索来源暂时不可用")
        result, seen = [], set()
        for row in rows[:128]:
            if not isinstance(row, dict):
                continue
            sid = str(row.get("series_id") or row.get("id") or "")
            title = str(row.get("title") or "").strip()
            if not _ID.fullmatch(sid) or not title or sid in seen:
                continue
            result.append({"id": sid, "title": title[:200]})
            seen.add(sid)
        return result

    def _search_query(self, query, *, family_base=""):
        from search import SearchRows
        from search_protocol import select_search_tab
        results, seen = [], set()
        offset, passback, search_id = 0, "", ""
        cursors = {("0", "", "")}
        family = _base_key(parse_season_title(family_base).base) if family_base else ""
        matched_family, empty_family_pages = False, 0
        complete = True
        for _ in range(12):
            params = {"query": query, "tab_name": "feed", "tab_type": "29", "search_source": "1", "offset": str(offset),
                      "count": "0", "use_correct": "false"}
            if passback:
                params["passback"] = passback
            if search_id:
                params["search_id"] = search_id
            try:
                raw = self.sdk.api("GET", "/reading/bookapi/search/tab/v", extra_query=params)
                try:
                    tab = select_search_tab(raw)
                except RuntimeError:
                    raise SeasonLookupError("下一季搜索结果暂时不可用") from None
                rows = tab['data']
            except Exception:
                if not results:
                    raise
                complete = False
                break
            family_in_page = 0
            for cell in rows:
                if not isinstance(cell, dict):
                    complete = False
                    continue
                try:
                    item = self.sdk._parse_search_cell(cell)
                except (TypeError, ValueError, AttributeError):
                    complete = False
                    continue
                if not item:
                    continue
                if family and _base_key(parse_season_title(item.get("title")).base) == family:
                    family_in_page += 1
                sid = str(item.get("series_id") or "")
                if not _ID.fullmatch(sid) or sid in seen:
                    continue
                seen.add(sid)
                results.append({"id": sid, "title": str(item.get("title") or "")[:200]})
                if len(results) == 128:
                    return SearchRows(results, complete=False)
            if not tab.get("has_more"):
                break
            matched_family = matched_family or family_in_page > 0
            empty_family_pages = 0 if family_in_page else empty_family_pages + 1
            if not rows:
                complete = False
                break
            if matched_family and empty_family_pages >= 2:
                complete = False
                break
            next_offset = tab.get("next_offset")
            next_passback = tab.get("passback") or passback
            next_search_id = tab.get("search_id") or search_id
            cursor = (str(next_offset), str(next_passback), str(next_search_id))
            if next_offset is None or cursor in cursors:
                if not results:
                    raise SeasonLookupError("下一季搜索分页暂时不可用")
                complete = False
                break
            cursors.add(cursor)
            offset, passback = next_offset, next_passback
            search_id = next_search_id
        else:
            complete = False
        return SearchRows(results, complete=complete)

    @staticmethod
    def _result(sid, index, status="none", *, next_series=None, next_index=None, source=None, first_episode=None):
        return {"seriesId": sid, "status": status, "season": index, "nextSeason": next_index,
                "next": next_series, "source": source, "firstEpisode": first_episode}

    @staticmethod
    def _same_family(left, right):
        before, current = left["current"], right["current"]
        old_title, title = parse_season_title(before["title"]), parse_season_title(current["title"])
        if not old_title.safe or not title.safe:
            return False
        old_official, official = _official(before), _official(current)
        if old_official or official:
            return bool(old_official and official and old_official[0] == official[0]
                        and _same_kind(before, current, require_known=False))
        return (_base_key(old_title.base) == _base_key(title.base)
                and _same_kind(before, current, require_known=True) and _same_cast(before, current))

    def _retain_members(self, bundle, previous):
        if (not previous or bundle.get("complete", True) or not self._same_family(previous, bundle)):
            return False
        present = {member["id"] for _, member in bundle["members"]}
        rejected = bundle.get("rejected", set())
        deadlines = bundle.setdefault("verified_until", {})
        retained = False
        for number, member in previous["members"]:
            target = member["id"]
            expires = previous.get("verified_until", {}).get(target, 0)
            if target in present or target in rejected or expires <= self.clock():
                continue
            if not member["series"]["totalEpisodes"] and target not in previous["details"]:
                continue
            if len(bundle["members"]) >= 129:
                break
            bundle["members"].append((number, deepcopy(member)))
            deadlines[target] = expires
            if target in previous["details"]:
                bundle["details"][target] = deepcopy(previous["details"][target])
            present.add(target)
            retained = True
        if retained:
            bundle["members"].sort(key=lambda item: item[0])
            indexes = [number for number, _ in bundle["members"]]
            bundle["ambiguous"] = len(indexes) != len(set(indexes))
        return retained

    def _related_bundle(self, sid, current, official, title, flight, *, require_episode_totals=True):
        """Resolve a complete official-album family in one 相关作品 request when available."""
        if not getattr(self.sdk, "SUPPORTS_RELATED_PLAN", False):
            return None
        if not title.safe or not 1 <= len(title.base) <= 80:
            return None
        current_index = official[1] if official else title.index
        multi_signal = bool(official) or current.get("is_multi_season") in (True, 1, "1", "true") \
            or current_index > 1
        if not multi_signal:
            return None
        try:
            raw = self.sdk.api("GET", _RELATED_PLAN_PATH,
                               extra_query={"scene": "10", "from": "detail_page_more_related", "book_id": sid},
                               max_retries=1)
        except Exception:
            return None
        if not isinstance(raw, dict) or raw.get("code") not in (0, None):
            return None
        cells = raw.get("data")
        if not isinstance(cells, list):
            return None
        cell = next((item for item in cells if isinstance(item, dict)
                     and (item.get("show_type") == 547 or item.get("cell_name") == "相关作品")), None)
        has_more = cell.get("has_more") if cell is not None else None
        if not (has_more is False or has_more == 0 or has_more == "0"
                or (isinstance(has_more, str) and has_more.strip().casefold() == "false")):
            return None
        rows = cell.get("video_data")
        if isinstance(rows, dict):
            rows = [rows]
        if not isinstance(rows, list) or not rows:
            return None
        album = official[0] if official else ""
        related = {}
        used_ids = {sid}
        for row in rows:
            if not isinstance(row, dict):
                continue
            target = str(row.get("series_id") or "")
            if not _ID.fullmatch(target) or target == sid or target in used_ids:
                continue
            row_title = str(row.get("title") or row.get("series_title") or "").strip()
            parsed_row = parse_season_title(row_title)
            if not parsed_row.safe:
                continue
            same_base = parsed_row.explicit and _base_key(parsed_row.base) == _base_key(title.base)
            if not official and not same_base:
                continue
            if official:
                row_album = str(row.get("related_album_id") or "")
                if row_album and row_album != album:
                    continue
                if not _kind(row) and not same_base:
                    continue
            tag_info = row.get("tag_info") if isinstance(row.get("tag_info"), dict) else {}
            label = unicodedata.normalize("NFKC", str(tag_info.get("text") or "")).strip()
            match = _RELATED_SEASON_TAG.fullmatch(label)
            if not match:
                continue
            number = _season_number(match.group(1))
            if not number or number >= 1000:
                continue
            raw_index = _integer(row.get("season_index"))
            if raw_index != number:
                continue
            if not _same_kind(current, row, require_known=False):
                continue
            if number == current_index:
                return None
            if any(existing[0] == number for existing in related.values()):
                return None
            meta = _related_metadata(target, row, number, album)
            if meta is None:
                continue
            related[target] = (number, meta)
            used_ids.add(target)
        if not related:
            return None
        members = sorted([(current_index, current), *related.values()], key=lambda item: item[0])
        indexes = [number for number, _ in members]
        if len(indexes) < 2 or len(set(indexes)) != len(indexes):
            return None
        if indexes != list(range(1, len(indexes) + 1)):
            return None
        total = len(indexes)
        hint = current.get("season_summary")
        hinted_count = hint.get("seasonCount") if isinstance(hint, dict) else None
        if not isinstance(hinted_count, int) and isinstance(hint, dict):
            label = unicodedata.normalize("NFKC", str(hint.get("seasonLabel") or ""))
            match = _EXACT_RELATED_COUNT.fullmatch(re.sub(r"\s+", "", label))
            if match:
                hinted_count = _season_number(match.group(1))
        if isinstance(hinted_count, int) and not isinstance(hinted_count, bool) and hinted_count != total:
            return None
        released = sum(1 for _, member in members if member["series"]["totalEpisodes"] > 0)
        summary = {"seasonCount": released} if released > 1 else {}
        for _, member in members:
            member["season_summary"] = deepcopy(summary)
            if member["series"]["totalEpisodes"] == 0:
                member["total_complete"] = True
        bundle = {
            "current": current, "index": current_index, "safe": True,
            "source": "official" if official else "title",
            "members": members, "ambiguous": False, "details": {}, "results": {},
            "complete": True, "episode_totals_ready": bool(require_episode_totals),
            "verified_until": {member["id"]: self.clock() + self.ttl for _, member in members},
        }
        for _, member in members:
            if member["series"]["totalEpisodes"] == 0:
                bundle["details"][member["id"]] = {"series": deepcopy(member["series"]), "indexes": []}
        self._track_snapshot(flight, bundle)
        return bundle

    def _collect(self, sid, *, previous=None, flight=None, require_episode_totals=True):
        current = self._summary_current(sid) if not require_episode_totals else None
        if current is None:
            current = self._details([sid])[sid]
        title = parse_season_title(current["title"])
        official = _official(current)
        index = official[1] if official else title.index
        related = self._related_bundle(sid, current, official, title, flight,
                                       require_episode_totals=require_episode_totals)
        if related is not None:
            return related
        bundle = {"current": current, "index": index, "safe": title.safe,
                  "source": "official" if official else "title", "members": [(index, current)],
                  "ambiguous": False, "details": {}, "results": {}, "complete": True,
                  "episode_totals_ready": bool(require_episode_totals),
                  "verified_until": {sid: self.clock() + self.ttl}}
        self._track_snapshot(flight, bundle)
        if not title.safe or not 1 <= len(title.base) <= 80:
            return bundle
        search = self._search(title.base)
        bundle["complete"] = getattr(search, "complete", True)
        discovered = [row for row in search if row["id"] != sid]
        if not official:
            discovered = [row for row in discovered if (parsed := parse_season_title(row["title"])).safe
                          and _base_key(parsed.base) == _base_key(title.base)]
        if not discovered:
            return bundle
        errors = {}
        candidates = self._details([row["id"] for row in discovered], errors=errors)
        def match(candidate):
            if _needs_identity_detail(current, candidate):
                candidate = self._details([candidate["id"]])[candidate["id"]]
            parsed = parse_season_title(candidate["title"])
            if not parsed.safe or not _same_kind(current, candidate, require_known=not official):
                return None
            if official:
                link = _official(candidate)
                if not link or link[0] != official[0]:
                    return None
                if require_episode_totals and (not candidate["total_complete"] or not candidate["series"]["totalEpisodes"]):
                    candidate = self._details([candidate["id"]])[candidate["id"]]
                    link = _official(candidate)
                    if (not link or link[0] != official[0]
                            or not parse_season_title(candidate["title"]).safe
                            or not _same_kind(current, candidate, require_known=False)):
                        return None
                candidate_index = link[1]
            else:
                if (_base_key(parsed.base) != _base_key(title.base) or not _same_cast(current, candidate)):
                    return None
                # A separately numbered official first season is a remake, not part two.
                if candidate["season_index"] and candidate["season_index"] != parsed.index:
                    return None
                if require_episode_totals and not candidate["total_complete"]:
                    candidate = self._details([candidate["id"]])[candidate["id"]]
                    parsed = parse_season_title(candidate["title"])
                    if (not parsed.safe or not _same_kind(current, candidate, require_known=True)
                            or _base_key(parsed.base) != _base_key(title.base)
                            or not _same_cast(current, candidate)
                            or candidate["season_index"] and candidate["season_index"] != parsed.index):
                        return None
                candidate_index = parsed.index
            return candidate_index, candidate
        def isolated_match(candidate):
            try:
                return candidate["id"], match(candidate), None
            except Exception as error:
                return candidate["id"], None, error
        if len(candidates) > 8:
            with ThreadPoolExecutor(max_workers=2, thread_name_prefix="season-detail") as pool:
                checked = list(pool.map(isolated_match, candidates.values()))
        else:
            checked = [isolated_match(candidate) for candidate in candidates.values()]
        bundle["rejected"] = {target for target, member, error in checked if member is None and error is None}
        errors.update((target, error) for target, _, error in checked if error is not None)
        bundle["members"].extend(member for _, member, _ in checked if member is not None)
        bundle["verified_until"] = {member["id"]: self.clock() + self.ttl for _, member in bundle["members"]}
        if errors:
            bundle["complete"] = False
            self._retain_members(bundle, previous)
            # Do not cache an unverified single-season answer when no related
            # member could be checked. Existing successes remain untouched.
            if len(bundle["members"]) == 1:
                raise next(iter(errors.values()))
        bundle["members"].sort(key=lambda item: item[0])
        indexes = [number for number, _ in bundle["members"]]
        bundle["ambiguous"] = len(indexes) != len(set(indexes))
        return bundle

    def _validated_detail(self, target, bundle):
        if target in bundle["details"]:
            detail = bundle["details"][target]
            return detail if detail.get("indexes") else None
        member = next((meta for _, meta in bundle["members"] if meta["id"] == target), None)
        if member is not None and member["first_episode"] and member["series"]["totalEpisodes"]:
            result = {"series": deepcopy(member["series"]), "indexes": [member["first_episode"]]}
            bundle["details"][target] = result
            return result
        try:
            detail = self.detail(target)
        except Exception as error:
            if getattr(error, "code", "") == "SERIES_NOT_FOUND":
                return None
            raise
        episodes = detail.get("episodes") if isinstance(detail, dict) else None
        series = detail.get("series") if isinstance(detail, dict) else None
        indexes = [_integer(row.get("index")) for row in episodes if isinstance(row, dict)] if isinstance(episodes, list) else []
        indexes = [number for number in indexes if number]
        if not isinstance(series, dict) or str(series.get("id")) != target or not indexes:
            return None
        result = {"series": deepcopy(series), "indexes": indexes}
        bundle["details"][target] = result
        return result

    def _series(self, member, bundle, *, allow_upcoming=False):
        series = deepcopy(member["series"])
        if not series["totalEpisodes"]:
            detail = self._validated_detail(member["id"], bundle)
            if detail is None:
                if allow_upcoming and member.get("total_complete"):
                    return series
                raise SeasonLookupError("剧集季信息暂时不可用")
            series = {**series, **detail["series"], "totalEpisodes": len(set(detail["indexes"]))}
        return series

    def _resolve(self, sid, bundle):
        index = bundle["index"]
        if bundle["ambiguous"]:
            return self._result(sid, index, "ambiguous")
        matches = [member for number, member in bundle["members"] if number == index + 1]
        if not matches:
            return self._result(sid, index)
        member = matches[0]
        detail = self._validated_detail(member["id"], bundle)
        if detail is None or not detail.get("indexes"):
            return self._result(sid, index)
        series = {**member["series"], **detail["series"],
                  "totalEpisodes": member["series"]["totalEpisodes"] or len(set(detail["indexes"]))}
        return self._result(sid, index, "found", next_series=series, next_index=index + 1,
                            source=bundle["source"], first_episode=min(detail["indexes"]))

    def _overview(self, sid, bundle, *, summary_only=False):
        members = bundle["members"]
        if bundle["ambiguous"]:
            members = [(bundle["index"], bundle["current"])]
        seasons, unavailable = [], set()
        for number, member in members:
            try:
                series_payload = deepcopy(member["series"]) if summary_only else self._series(member, bundle, allow_upcoming=True)
                seasons.append({"season": number, "series": series_payload})
            except Exception:
                if member["id"] == sid:
                    raise
                unavailable.add(member["id"])
                bundle["complete"] = False
        if unavailable:
            # Share the same gap with resolve(); it must never skip directly to
            # a later known season or immediately repeat the failed detail read.
            bundle["members"] = [(number, member) for number, member in bundle["members"]
                                 if member["id"] not in unavailable]
        seasons = [item for item in seasons
                   if item["series"]["totalEpisodes"] > 0 or item["series"]["id"] == sid]
        status = "ambiguous" if bundle["ambiguous"] else "found" if len(seasons) > 1 else "single"
        return {"seriesId": sid, "status": status,
                "source": bundle["source"] if status != "single" else None,
                "currentSeason": bundle["index"] if bundle["safe"] else None,
                "complete": bundle.get("complete", True),
                **({"warning": "关联季仍可能有遗漏，已保留找到的作品，可刷新继续核对"}
                   if not bundle.get("complete", True) else {}),
                "seasons": seasons if bundle["safe"] else []}
