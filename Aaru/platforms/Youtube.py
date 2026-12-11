import asyncio
import json
import os
import re
import shlex
import shutil
import time
from concurrent.futures import ThreadPoolExecutor
from typing import Union
import string
import requests
import yt_dlp
from pyrogram.enums import MessageEntityType
from pyrogram.types import Message
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry
from youtubesearchpython.__future__ import VideosSearch
try:
    from youtubesearchpython.__future__ import Recommendations
except ImportError:
    Recommendations = None
import base64
from Aaru import LOGGER
from Aaru.utils.database import is_on_off
from Aaru.utils.formatters import time_to_seconds
from Aaru.utils.url_guard import is_safe_media_url
from Aaru.security import build_subprocess_env
from Aaru.utils.stream.source_status import set_youtube_source_status
from Aaru.utils.played_db import add_played, is_played
from Aaru.utils.esse_autoplay import (
    is_playable_autoplay_metadata,
    select_or_fallback,
    get_recommendations,
)
from config import DURATION_LIMIT, YT_API_KEY, YTPROXY_URL, autoclean

logger = LOGGER(__name__)

# Worker API (kept configurable through env for production overrides)
DEFAULT_WORKER_FALLBACK_API_URL = "https://sky-ytapi.ailuna11880.workers.dev"
LEGACY_WORKER_FALLBACK_API_URL = "https://youtubenewapi.skybotsdeveloper.workers.dev"


def _worker_api_url_from_env():
    value = os.getenv("WORKER_FALLBACK_API_URL", DEFAULT_WORKER_FALLBACK_API_URL).strip()
    # Existing deployment variables may still point to the old worker.
    if value.rstrip("/") == LEGACY_WORKER_FALLBACK_API_URL:
        return DEFAULT_WORKER_FALLBACK_API_URL
    return value


WORKER_FALLBACK_API_URL = _worker_api_url_from_env()
WORKER_FALLBACK_API_KEY = os.getenv("WORKER_FALLBACK_API_KEY", "").strip()
YTPROXY = (YTPROXY_URL or "").strip().rstrip("/")
YT_API_KEY = (YT_API_KEY or "").strip()
ZEFRON_API_KEY = os.getenv("ZEFRON_API_KEY", "").strip()
MIN_CACHED_MEDIA_BYTES = 128 * 1024
DOWNLOAD_CACHE_EXTENSIONS = (".m4a", ".mp3", ".mp4", ".webm")
# Cached songs older than this are deleted automatically (hours). 0 turns the age rule off.
DOWNLOAD_CACHE_MAX_AGE_HOURS = max(0, int(os.getenv("DOWNLOAD_CACHE_MAX_AGE_HOURS", "12") or 0))


def int_env(name: str, default: int) -> int:
    try:
        return int(os.getenv(name, str(default)))
    except (TypeError, ValueError):
        return default


def bool_env(name: str, default: bool = True) -> bool:
    value = os.getenv(name)
    if value is None:
        return default
    return value.strip().lower() not in {"0", "false", "off", "no"}


STREAM_HTTP_PROBE_TIMEOUT = max(2, int_env("YOUTUBE_STREAM_HTTP_PROBE_TIMEOUT", 15))
STREAM_PREFLIGHT_TIMEOUT = max(3, int_env("YOUTUBE_STREAM_PREFLIGHT_TIMEOUT", 15))
STREAM_PREFLIGHT_ENABLED = bool_env("YOUTUBE_STREAM_PREFLIGHT", True)
DOWNLOAD_CACHE_MAX_BYTES = max(0, int_env("DOWNLOAD_CACHE_MAX_MB", 2048)) * 1024 * 1024
DOWNLOAD_CACHE_MIN_FREE_BYTES = max(0, int_env("DOWNLOAD_CACHE_MIN_FREE_MB", 512)) * 1024 * 1024
WORKER_FALLBACK_API_ATTEMPTS = min(3, max(1, int_env("WORKER_FALLBACK_API_ATTEMPTS", 3)))
WORKER_FALLBACK_API_RETRY_DELAY_MS = min(
    5000,
    max(0, int_env("WORKER_FALLBACK_API_RETRY_DELAY_MS", 1000)),
)

def build_yt_dlp_args(args: list[str]) -> list[str]:
    return list(args)


async def check_file_size(link):
    async def get_format_info(link):
        args = build_yt_dlp_args(["yt-dlp"])
        args.extend(["-J", link])
        proc = await asyncio.create_subprocess_exec(
            *args,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            env=build_subprocess_env(),
        )
        stdout, stderr = await proc.communicate()
        if proc.returncode != 0:
            print(f'Error:\n{stderr.decode()}')
            return None
        return json.loads(stdout.decode())

    def parse_size(formats):
        total_size = 0
        for format in formats:
            if 'filesize' in format:
                total_size += format['filesize']
        return total_size

    info = await get_format_info(link)
    if info is None:
        return None
    
    formats = info.get('formats', [])
    if not formats:
        print("No formats found.")
        return None
    
    total_size = parse_size(formats)
    return total_size

async def shell_cmd(cmd):
    if isinstance(cmd, (list, tuple)):
        args = [str(item) for item in cmd]
    else:
        args = shlex.split(str(cmd))
    proc = await asyncio.create_subprocess_exec(
        *args,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        env=build_subprocess_env(),
    )
    out, errorz = await proc.communicate()
    stdout = out.decode("utf-8", errors="replace")
    stderr = errorz.decode("utf-8", errors="replace")
    if stdout and proc.returncode == 0:
        return stdout
    if stderr:
        if "unavailable videos are hidden" in stderr.lower():
            return stdout
        return stderr
    return stdout


async def validate_playable_stream_url(url: str, media_type: str = "audio") -> bool:
    if not url:
        return False

    loop = asyncio.get_running_loop()

    def http_probe():
        session = None
        try:
            session = requests.Session()
            response = session.get(
                url,
                headers={
                    "User-Agent": "Mozilla/5.0",
                    "Range": "bytes=0-0",
                },
                stream=True,
                timeout=STREAM_HTTP_PROBE_TIMEOUT,
            )
            if response.status_code not in {200, 206}:
                return False
            for chunk in response.iter_content(chunk_size=1):
                return bool(chunk)
            return True
        except Exception:
            return False
        finally:
            if session:
                session.close()

    if not await loop.run_in_executor(None, http_probe):
        return False
    if not STREAM_PREFLIGHT_ENABLED:
        return True

    args = [
        "ffmpeg",
        "-hide_banner",
        "-loglevel",
        "error",
        "-nostdin",
        "-i",
        url,
        "-map",
        "0:a:0",
        "-t",
        "1",
        "-f",
        "null",
        "-",
    ]
    proc = None
    try:
        proc = await asyncio.create_subprocess_exec(
            *args,
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.PIPE,
            env=build_subprocess_env(),
        )
        _, stderr = await asyncio.wait_for(
            proc.communicate(),
            timeout=STREAM_PREFLIGHT_TIMEOUT,
        )
        if proc.returncode == 0:
            return True
        reason = (stderr or b"").decode("utf-8", errors="replace").strip()
        if reason:
            reason = reason.splitlines()[-1][:220]
        logger.warning(
            "YouTube stream preflight failed | media=%s | reason=%s",
            media_type,
            reason or f"ffmpeg exited with {proc.returncode}",
        )
        return False
    except asyncio.TimeoutError:
        if proc and proc.returncode is None:
            proc.kill()
            try:
                await proc.communicate()
            except Exception:
                pass
        logger.warning(
            "YouTube stream preflight timed out | media=%s | timeout=%ss",
            media_type,
            STREAM_PREFLIGHT_TIMEOUT,
        )
        return False
    except FileNotFoundError:
        logger.warning("YouTube stream preflight skipped because ffmpeg is not installed.")
        return True
    except Exception as exc:
        logger.warning(
            "YouTube stream preflight failed | media=%s | reason=%s",
            media_type,
            exc,
        )
        return False


class YouTubeAPI:
    def __init__(self):
        self.base = "https://www.youtube.com/watch?v="
        self.regex = r"(?:youtube\.com|youtu\.be)"
        self.status = "https://www.youtube.com/oembed?url="
        self.listbase = "https://youtube.com/playlist?list="
        self.reg = re.compile(r"\x1B(?:[@-Z\\-_]|\[[0-?]*[ -/]*[@-~])")
        self.dl_stats = {
            "total_requests": 0,
            "okflix_downloads": 0,
            "cookie_downloads": 0,
            "existing_files": 0
        }
        self._background_cache_tasks = {}

    def _has_disallowed_url_chars(self, link: str) -> bool:
        return any(char in link for char in [";", "&", "|", "$", "\n", "\r", "`"])

    def _clean_autoplay_query(self, title: str) -> str:
        if not title:
            return ""
        title = re.sub(r"\[[^\]]*\]|\([^\)]*\)", " ", title)
        title = re.sub(
            r"\b(official|video|audio|lyrics?|lyrical|fullscreen|4k|hd|hq|remix|status|song|songs|music|feat\.?|ft\.?|prod\.?|visualizer)\b",
            " ",
            title,
            flags=re.IGNORECASE,
        )
        title = re.sub(r"\s+", " ", title).strip()
        return title[:100]

    def _duration_to_seconds(self, duration: str) -> int:
        if not duration or str(duration) == "None":
            return 0
        try:
            return int(time_to_seconds(duration))
        except Exception:
            return 0

    def _format_autoplay_candidate(
        self,
        result: dict,
        current_videoid: str,
        max_duration: Union[int, None] = None,
    ) -> Union[dict, None]:
        videoid = result.get("id")
        duration_min = result.get("duration")
        if not videoid or videoid == current_videoid:
            return None
        duration_sec = self._duration_to_seconds(duration_min)
        title = result.get("title")
        thumbnails = result.get("thumbnails") or []
        first_thumbnail = thumbnails[0] if thumbnails else None
        thumbnail_url = (
            first_thumbnail.get("url")
            if isinstance(first_thumbnail, dict)
            else None
        )
        thumbnail = thumbnail_url.split("?")[0] if isinstance(thumbnail_url, str) else None
        if not is_playable_autoplay_metadata(
            title,
            videoid,
            duration_sec,
            thumbnail,
            current_videoid,
            DURATION_LIMIT,
            max_duration,
        ):
            return None
        return {
            "title": title,
            "duration_min": duration_min,
            "duration_sec": duration_sec,
            "thumb": thumbnail,
            "vidid": videoid,
            "link": result.get("link") or f"{self.base}{videoid}",
        }


    async def exists(self, link: str, videoid: Union[bool, str] = None):
        if videoid:
            link = self.base + link
        if not is_safe_media_url(link):
            return False
        if re.search(self.regex, link):
            return True
        else:
            return False

    async def url(self, message_1: Message) -> Union[str, None]:
        messages = [message_1]
        if message_1.reply_to_message:
            messages.append(message_1.reply_to_message)
        text = ""
        offset = None
        length = None
        for message in messages:
            if offset:
                break
            if message.entities:
                for entity in message.entities:
                    if entity.type == MessageEntityType.URL:
                        text = message.text or message.caption
                        offset, length = entity.offset, entity.length
                        break
            elif message.caption_entities:
                for entity in message.caption_entities:
                    if entity.type == MessageEntityType.TEXT_LINK:
                        return entity.url
        if offset in (None,):
            return None
        return text[offset : offset + length]

    async def details(self, link: str, videoid: Union[bool, str] = None):
        if videoid:
            link = self.base + link
        if "&" in link:
            link = link.split("&")[0]
        if "?si=" in link:
            link = link.split("?si=")[0]
        elif "&si=" in link:
            link = link.split("&si=")[0]


        results = VideosSearch(link, limit=1)
        for result in (await results.next())["result"]:
            title = result["title"]
            duration_min = result["duration"]
            thumbnail = result["thumbnails"][0]["url"].split("?")[0]
            vidid = result["id"]
            if str(duration_min) == "None":
                duration_sec = 0
            else:
                duration_sec = int(time_to_seconds(duration_min))
        return title, duration_min, duration_sec, thumbnail, vidid

    async def title(self, link: str, videoid: Union[bool, str] = None):
        if videoid:
            link = self.base + link
        if "&" in link:
            link = link.split("&")[0]
        if "?si=" in link:
            link = link.split("?si=")[0]
        elif "&si=" in link:
            link = link.split("&si=")[0]
            
        results = VideosSearch(link, limit=1)
        for result in (await results.next())["result"]:
            title = result["title"]
        return title

    async def duration(self, link: str, videoid: Union[bool, str] = None):
        if videoid:
            link = self.base + link
        if "&" in link:
            link = link.split("&")[0]
        if "?si=" in link:
            link = link.split("?si=")[0]
        elif "&si=" in link:
            link = link.split("&si=")[0]

        results = VideosSearch(link, limit=1)
        for result in (await results.next())["result"]:
            duration = result["duration"]
        return duration

    async def thumbnail(self, link: str, videoid: Union[bool, str] = None):
        if videoid:
            link = self.base + link
        if "&" in link:
            link = link.split("&")[0]
        if "?si=" in link:
            link = link.split("?si=")[0]
        elif "&si=" in link:
            link = link.split("&si=")[0]

        results = VideosSearch(link, limit=1)
        for result in (await results.next())["result"]:
            thumbnail = result["thumbnails"][0]["url"].split("?")[0]
        return thumbnail

    async def video(self, link: str, videoid: Union[bool, str] = None):
        """Do not extract direct YouTube media URLs."""
        if videoid:
            link = self.base + str(link)
        if not is_safe_media_url(link) or not re.search(self.regex, link):
            return 0, "Invalid YouTube URL."
        return 0, (
            "Direct YouTube media streaming is unavailable. Use the official "
            "YouTube watch link or an authorized media source."
        )

    async def playlist(self, link, limit, user_id, videoid: Union[bool, str] = None):
        if videoid:
            link = self.listbase + link
        if "&" in link:
            link = link.split("&")[0]
        if "?si=" in link:
            link = link.split("?si=")[0]
        elif "&si=" in link:
            link = link.split("&si=")[0]
        if self._has_disallowed_url_chars(link):
            return []
        args = build_yt_dlp_args(
            [
                "yt-dlp",
                "-i",
                "--get-id",
                "--flat-playlist",
                "--playlist-end",
                str(limit),
                "--skip-download",
                link,
            ]
        )
        playlist = await shell_cmd(args)
        try:
            result = playlist.split("\n")
            for key in result:
                if key == "":
                    result.remove(key)
        except:
            result = []
        return result

    async def track(self, link: str, videoid: Union[bool, str] = None):
        if videoid:
            link = self.base + link
        if "&" in link:
            link = link.split("&")[0]
        if "?si=" in link:
            link = link.split("?si=")[0]
        elif "&si=" in link:
            link = link.split("&si=")[0]

        results = VideosSearch(link, limit=1)
        for result in (await results.next())["result"]:
            title = result["title"]
            duration_min = result["duration"]
            vidid = result["id"]
            yturl = result["link"]
            thumbnail = result["thumbnails"][0]["url"].split("?")[0]
        track_details = {
            "title": title,
            "link": yturl,
            "vidid": vidid,
            "duration_min": duration_min,
            "thumb": thumbnail,
        }
        return track_details, vidid

    async def _search_autoplay_candidates(self, query: str, limit: int = 20) -> list:
        query = str(query or "").strip()
        if not query:
            return []

        def search():
            options = {
                "quiet": True,
                "no_warnings": True,
                "skip_download": True,
                "extract_flat": True,
                "ignoreerrors": True,
                "playlistend": max(1, min(int(limit), 20)),
            }
            with yt_dlp.YoutubeDL(options) as ydl:
                return ydl.extract_info(
                    f"ytsearch{options['playlistend']}:{query}",
                    download=False,
                ) or {}

        try:
            payload = await asyncio.to_thread(search)
        except Exception as err:
            logger.warning("Auto Play yt-dlp search failed: %s", err)
            return []

        candidates = []
        for item in payload.get("entries") or []:
            if not isinstance(item, dict):
                continue
            video_id = item.get("id")
            title = item.get("title")
            duration = item.get("duration")
            thumbnail = item.get("thumbnail")
            if not thumbnail:
                thumbs = item.get("thumbnails") or []
                thumbnail = next(
                    (thumb.get("url") for thumb in reversed(thumbs)
                     if isinstance(thumb, dict) and thumb.get("url")),
                    None,
                )
            if not thumbnail and video_id:
                thumbnail = f"https://i.ytimg.com/vi/{video_id}/hqdefault.jpg"
            try:
                seconds = int(float(duration))
            except (TypeError, ValueError):
                seconds = 0
            if seconds <= 0:
                duration_text = None
            elif seconds >= 3600:
                duration_text = f"{seconds // 3600}:{(seconds % 3600) // 60:02d}:{seconds % 60:02d}"
            else:
                duration_text = f"{seconds // 60}:{seconds % 60:02d}"
            candidates.append({
                "id": video_id,
                "title": title,
                "duration": duration_text,
                "thumbnails": [{"url": thumbnail}] if thumbnail else [],
                "link": item.get("url") or (
                    f"{self.base}{video_id}" if video_id else None
                ),
            })
        return candidates

    async def autoplay(
        self,
        videoid: str,
        title: str = "",
        max_duration: Union[int, None] = None,
        chat_id: Union[int, None] = None,
    ) -> Union[dict, None]:
        # Remember the seed so alternate uploads of the current song are rejected.
        if chat_id is not None:
            try:
                await add_played(chat_id, videoid, title)
            except Exception as err:
                logger.warning("Auto Play history save failed for %s: %s", chat_id, err)

        if not hasattr(self, "_autoplay_history"):
            self._autoplay_history = {}
        history = self._autoplay_history.setdefault(chat_id, {"artists": []})
        recent_artists = {artist.casefold() for artist in history["artists"][-3:]}

        async def resolve_candidates(candidates):
            for candidate in candidates or []:
                if not isinstance(candidate, dict):
                    continue
                track = await self._resolve_autoplay_candidates(
                    [candidate], videoid, max_duration
                )
                if not track:
                    continue
                if chat_id is not None:
                    try:
                        if await is_played(
                            chat_id,
                            track["vidid"],
                            track["title"],
                            track.get("duration_sec") or track.get("duration_min"),
                        ):
                            continue
                    except Exception as err:
                        logger.warning("Auto Play history check failed for %s: %s", chat_id, err)
                return track
            return None

        async def resolve_esse_candidate(recommendation):
            artist = str(recommendation.get("artist") or "").strip()
            if artist and artist.casefold() in recent_artists:
                return None
            query = f"{str(recommendation.get('title') or '')} {artist}".strip()
            if not query:
                return None
            candidates = await self._search_autoplay_candidates(query, limit=12)
            track = await resolve_candidates(candidates)
            if track and artist:
                track["autoplay_artist"] = artist
            return track

        async def legacy_autoplay():
            candidates = []
            if videoid and Recommendations is not None:
                try:
                    candidates = await Recommendations.get(videoid, timeout=5) or []
                except Exception as err:
                    logger.warning("Autoplay recommendations failed for %s: %s", videoid, err)
            if not candidates:
                query = self._clean_autoplay_query(title)
                if not query:
                    return None
                candidates = await self._search_autoplay_candidates(query, limit=20)
                if not candidates:
                    logger.warning("Autoplay fallback returned no candidates for %s", query)
                    return None
            return await resolve_candidates(candidates)

        try:
            recommendations = await get_recommendations(title)
        except Exception as err:
            logger.warning("Auto Play recommendation lookup failed: %s", err)
            recommendations = []
        selected = None
        for item in recommendations or []:
            selected = await resolve_esse_candidate(item)
            if selected:
                break
        if not selected:
            selected = await legacy_autoplay()

        if selected:
            artist = selected.get("autoplay_artist")
            if artist:
                history["artists"].append(artist)
                history["artists"] = history["artists"][-3:]
            if chat_id is not None:
                try:
                    await add_played(
                        chat_id,
                        selected["vidid"],
                        selected["title"],
                        selected.get("duration_sec") or selected.get("duration_min"),
                    )
                except Exception as err:
                    logger.warning("Auto Play selected-track history save failed: %s", err)
        return selected

    async def _resolve_autoplay_candidates(
        self,
        candidates: list,
        videoid: str,
        max_duration: Union[int, None] = None,
    ) -> Union[dict, None]:
        for candidate in candidates:
            if not isinstance(candidate, dict):
                continue
            formatted = self._format_autoplay_candidate(candidate, videoid, max_duration)
            if formatted:
                return formatted
            candidate_id = candidate.get("id")
            if not candidate_id or candidate_id == videoid:
                continue
            try:
                (
                    resolved_title,
                    duration_min,
                    duration_sec,
                    thumbnail,
                    resolved_videoid,
                ) = await self.details(candidate_id, videoid=True)
            except Exception:
                continue
            if not is_playable_autoplay_metadata(
                resolved_title,
                resolved_videoid,
                duration_sec,
                thumbnail,
                videoid,
                DURATION_LIMIT,
                max_duration,
            ):
                continue
            return {
                "title": resolved_title,
                "duration_min": duration_min,
                "duration_sec": duration_sec,
                "thumb": thumbnail,
                "vidid": resolved_videoid,
                "link": f"{self.base}{resolved_videoid}",
            }
        return None

    async def formats(self, link: str, videoid: Union[bool, str] = None):
        if videoid:
            link = self.base + link
        if "&" in link:
            link = link.split("&")[0]
        if "?si=" in link:
            link = link.split("?si=")[0]
        elif "&si=" in link:
            link = link.split("&si=")[0]
        ytdl_opts = {"quiet": True}
        ydl = yt_dlp.YoutubeDL(ytdl_opts)
        with ydl:
            formats_available = []
            r = ydl.extract_info(link, download=False)
            for format in r["formats"]:
                try:
                    str(format["format"])
                except:
                    continue
                if not "dash" in str(format["format"]).lower():
                    try:
                        format["format"]
                        format["filesize"]
                        format["format_id"]
                        format["ext"]
                        format["format_note"]
                    except:
                        continue
                    formats_available.append(
                        {
                            "format": format["format"],
                            "filesize": format["filesize"],
                            "format_id": format["format_id"],
                            "ext": format["ext"],
                            "format_note": format["format_note"],
                            "yturl": link,
                        }
                    )
        return formats_available, link

    async def slider(self, link: str, query_type: int, videoid: Union[bool, str] = None):
        if videoid:
            link = self.base + link
        if "&" in link:
            link = link.split("&")[0]
        if "?si=" in link:
            link = link.split("?si=")[0]
        elif "&si=" in link:
            link = link.split("&si=")[0]

        try:
            results = []
            search = VideosSearch(link, limit=10)
            search_results = (await search.next()).get("result", [])

            # Filter videos longer than 1 hour
            for result in search_results:
                duration_str = result.get("duration", "0:00")
                try:
                    parts = duration_str.split(":")
                    duration_secs = 0
                    if len(parts) == 3:
                        duration_secs = int(parts[0]) * 3600 + int(parts[1]) * 60 + int(parts[2])
                    elif len(parts) == 2:
                        duration_secs = int(parts[0]) * 60 + int(parts[1])

                    if duration_secs <= 3600:
                        results.append(result)
                except (ValueError, IndexError):
                    continue

            if not results or query_type >= len(results):
                raise ValueError("No suitable videos found within duration limit")

            selected = results[query_type]
            return (
                selected["title"],
                selected["duration"],
                selected["thumbnails"][0]["url"].split("?")[0],
                selected["id"]
            )

        except Exception as e:
            LOGGER(__name__).error(f"Error in slider: {str(e)}")
            raise ValueError("Failed to fetch video details")

    async def download(
        self,
        link: str,
        mystic,
        video: Union[bool, str] = None,
        videoid: Union[bool, str] = None,
        songaudio: Union[bool, str] = None,
        songvideo: Union[bool, str] = None,
        format_id: Union[bool, str] = None,
        title: Union[bool, str] = None,
        stream: Union[bool, str] = None,
    ) -> str:
        """Block YouTube media extraction; metadata/search methods remain enabled.

        Worker/xBit endpoints are not used as media fallbacks because they
        returned extracted YouTube audio/video URLs.
        """
        candidate = f"{self.base}{link}" if videoid else str(link or "")
        if not is_safe_media_url(candidate) or not re.search(self.regex, candidate):
            logger.warning("Rejected invalid YouTube media request.")
            return None, True
        logger.info(
            "YouTube media request unavailable in policy-safe mode | video_id=%s",
            str(link)[:32] if videoid else "-",
        )
        return None, True
