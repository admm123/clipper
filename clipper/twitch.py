"""Twitch chat replay and viewer clips, straight from Twitch's GraphQL API.

The `chat-downloader` library from the plan is unmaintained, so we talk to the same
API the Twitch website uses. Twitch changes this API without notice: every function
here is best-effort and raises TwitchError with a readable message on failure.
"""

from __future__ import annotations

import json
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from typing import Callable

GQL_URL = "https://gql.twitch.tv/gql"
WEB_CLIENT_ID = "kimne78kx3ncx6brgo4mv6wki5h1ko"   # public client id of twitch.tv itself

COMMENTS_HASH = "b70a3591ff0f4e0313d126c6a1502d79a1c02baebb288227c582044aa76adf6a"
COMMENTS_QUERY = """
query VideoComments($videoID: ID!, $cursor: Cursor, $contentOffsetSeconds: Int) {
  video(id: $videoID) {
    comments(contentOffsetSeconds: $contentOffsetSeconds, after: $cursor) {
      edges { cursor node {
        contentOffsetSeconds
        commenter { login displayName }
        message { fragments { text emote { emoteID } } }
      } }
      pageInfo { hasNextPage }
    }
  }
}"""

CLIPS_QUERY = """
query UserClips($login: String!, $after: Cursor, $period: ClipsPeriod) {
  user(login: $login) {
    clips(first: 100, after: $after, criteria: { period: $period, sort: VIEWS_DESC }) {
      edges { cursor node {
        id slug title viewCount durationSeconds videoOffsetSeconds createdAt
        video { id }
      } }
      pageInfo { hasNextPage }
    }
  }
}"""


class TwitchError(Exception):
    pass


def _gql(payload: dict | list, retries: int = 4) -> dict | list:
    body = json.dumps(payload).encode()
    req = urllib.request.Request(GQL_URL, data=body, method="POST", headers={
        "Client-ID": WEB_CLIENT_ID,
        "Content-Type": "text/plain;charset=UTF-8",
        "User-Agent": "Mozilla/5.0",
    })
    delay = 1.0
    for attempt in range(retries + 1):
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                return json.loads(r.read())
        except urllib.error.HTTPError as e:
            if e.code in (429, 500, 502, 503, 504) and attempt < retries:
                time.sleep(delay)
                delay *= 2
                continue
            raise TwitchError(f"Twitch API returned HTTP {e.code}") from e
        except (urllib.error.URLError, TimeoutError, ConnectionError) as e:
            if attempt < retries:
                time.sleep(delay)
                delay *= 2
                continue
            raise TwitchError(f"Could not reach Twitch ({e}). Is twitch.tv blocked on this network?") from e
    raise TwitchError("unreachable")


def _errors(resp: dict) -> str | None:
    errs = resp.get("errors") if isinstance(resp, dict) else None
    return "; ".join(e.get("message", "?") for e in errs) if errs else None


# ---- chat -------------------------------------------------------------------
class _CommentsClient:
    """Tries the persisted query the website uses first, then a plain query."""

    def __init__(self, video_id: str):
        self.video_id = video_id
        self.mode = "persisted"

    def page(self, *, offset: int | None = None, cursor: str | None = None) -> dict:
        variables: dict = {"videoID": self.video_id}
        if cursor:
            variables["cursor"] = cursor
        else:
            variables["contentOffsetSeconds"] = offset or 0
        if self.mode == "persisted":
            resp = _gql({"operationName": "VideoCommentsByOffsetOrCursor", "variables": variables,
                         "extensions": {"persistedQuery": {"version": 1, "sha256Hash": COMMENTS_HASH}}})
            if not _errors(resp) and (resp.get("data") or {}).get("video") is not None:
                return resp["data"]["video"]
            self.mode = "query"   # integrity check / hash changed: fall back
        resp = _gql({"query": COMMENTS_QUERY, "variables": variables})
        err = _errors(resp)
        if err:
            raise TwitchError(f"Twitch refused the chat request: {err}")
        video = (resp.get("data") or {}).get("video")
        if video is None:
            raise TwitchError("VOD not found (deleted, or sub-only).")
        return video


def download_chat(video_id: str, start: float = 0, end: float | None = None,
                  on_progress: Callable[[float, int], None] | None = None) -> list[dict]:
    """All chat messages of a VOD as [{t, user, text, emotes}] with t in VOD seconds."""
    client = _CommentsClient(video_id)
    out: list[dict] = []
    seen: set[tuple] = set()
    cursor: str | None = None
    span = (end - start) if end else None
    while True:
        video = client.page(offset=int(start), cursor=cursor) if cursor else client.page(offset=int(start))
        comments = video.get("comments") or {}
        edges = comments.get("edges") or []
        last_t = start
        for edge in edges:
            n = edge.get("node") or {}
            t = float(n.get("contentOffsetSeconds") or 0)
            last_t = t
            if t < start or (end is not None and t > end):
                continue
            frags = ((n.get("message") or {}).get("fragments")) or []
            text = "".join(f.get("text") or "" for f in frags)
            user = ((n.get("commenter") or {}).get("login")) or "?"
            key = (t, user, text)
            if key in seen:
                continue
            seen.add(key)
            out.append({"t": t, "user": user, "text": text,
                        "emotes": sum(1 for f in frags if f.get("emote"))})
        if on_progress and span:
            on_progress(min(1.0, (last_t - start) / span), len(out))
        if not edges or not (comments.get("pageInfo") or {}).get("hasNextPage"):
            break
        if end is not None and last_t > end:
            break
        cursor = edges[-1].get("cursor")
        if not cursor:
            break
    out.sort(key=lambda m: m["t"])
    return out


# ---- viewer clips -----------------------------------------------------------
def _period_for(vod_date: float | None) -> str:
    if not vod_date:
        return "ALL_TIME"
    age_days = (datetime.now(timezone.utc).timestamp() - vod_date) / 86400
    if age_days < 1:
        return "LAST_DAY"
    if age_days < 7:
        return "LAST_WEEK"
    if age_days < 30:
        return "LAST_MONTH"
    return "ALL_TIME"


def download_viewer_clips(login: str, video_id: str, vod_timestamp: float | None,
                          max_pages: int = 10) -> list[dict]:
    """Clips viewers made from this VOD: [{t, duration, views, title, slug}].

    A clip is viewers voting "this moment was good", so it is a strong highlight signal."""
    period = _period_for(vod_timestamp)
    out: list[dict] = []
    after: str | None = None
    for _ in range(max_pages):
        resp = _gql({"query": CLIPS_QUERY, "variables": {"login": login, "after": after, "period": period}})
        err = _errors(resp)
        if err:
            raise TwitchError(f"Twitch refused the clips request: {err}")
        user = (resp.get("data") or {}).get("user")
        if not user:
            raise TwitchError(f"Channel {login!r} not found.")
        clips = user.get("clips") or {}
        edges = clips.get("edges") or []
        for e in edges:
            n = e.get("node") or {}
            if str((n.get("video") or {}).get("id")) != str(video_id):
                continue
            if n.get("videoOffsetSeconds") is None:
                continue
            out.append({
                "t": float(n["videoOffsetSeconds"]),
                "duration": float(n.get("durationSeconds") or 30),
                "views": int(n.get("viewCount") or 0),
                "title": n.get("title"),
                "slug": n.get("slug"),
            })
        if not edges or not (clips.get("pageInfo") or {}).get("hasNextPage"):
            break
        after = edges[-1].get("cursor")
    out.sort(key=lambda c: c["t"])
    return out
