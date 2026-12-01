"""YouTube downloads go through yt-relay (https://github.com/OuYangMinOa/yt-relay).

YouTube refuses the server's AWS IP, so the bot never downloads by itself: the hub on
this host hands the job to a worker on a home PC, the worker downloads with yt-dlp over
that PC's network and uploads the file back to the hub, and the bot fetches it from there.

.env:
    YT_RELAY_URL=http://127.0.0.1:9040   (the default: the hub's port on this host)
    YT_RELAY_TOKEN=<the xiaoxia key in CLIENT_TOKENS of yt-relay's secrets.env>

Read at call time because .env is loaded after this module is imported.
"""
import os
import time

import aiofiles
import httpx

DEFAULT_URL  = "http://127.0.0.1:9040"
# the worker downloads first and then uploads over a home connection
WAIT_SECONDS = 15 * 60
POLL_SECONDS = 50

# what to tell the channel when a song can't be downloaded
REASONS = {
    "no_worker"      : "下載 YouTube 用的電腦沒開",
    "no_token"       : "小俠還沒設定 yt-relay 的金鑰",
    "unauthorized"   : "小俠的 yt-relay 金鑰不對",
    "unreachable"    : "連不到 yt-relay",
    "blocked"        : "YouTube 暫時擋下了下載",
    "age_restricted" : "有年齡限制",
    "unavailable"    : "影片不存在或不公開",
    "live"           : "直播沒辦法播放",
    "not_started"    : "直播或首播還沒開始",
    "too_long"       : "影片太長",
    "too_large"      : "檔案太大",
    "timeout"        : "下載太久",
}


class RelayError(Exception):
    """A job failed (or the hub refused it); `code` is yt-relay's error code."""
    def __init__(self, code, message=""):
        super().__init__(f"{code}: {message}" if message else code)
        self.code = code

    @property
    def reason(self):
        return REASONS.get(self.code, "下載失敗")


def _settings():
    """(hub url, headers); raises RelayError("no_token") when .env has no key, instead of sending an empty one."""
    url   = (os.getenv("YT_RELAY_URL") or DEFAULT_URL).rstrip("/")
    token = (os.getenv("YT_RELAY_TOKEN") or "").strip()
    if (token in ("", "None")):    # .env_example ships YT_RELAY_TOKEN=None
        raise RelayError("no_token", "YT_RELAY_TOKEN is not set in .env")
    return url, {"authorization": f"Bearer {token}"}


def _client():
    """The async client every call uses (tests swap in one with a mock transport)."""
    url, headers = _settings()
    return httpx.AsyncClient(base_url=url, headers=headers, timeout=httpx.Timeout(30, read=POLL_SECONDS + 30))


def _sync_client():
    url, headers = _settings()
    return httpx.Client(base_url=url, headers=headers, timeout=httpx.Timeout(30, read=POLL_SECONDS + 30))


def _json(response):
    """The body of a successful answer, or the hub's error as a RelayError."""
    if response.is_success:
        return response.json()
    try:
        error = response.json()["error"]
    except Exception:
        raise RelayError("failed", f"HTTP {response.status_code}")
    raise RelayError(error.get("code") or "failed", error.get("detail") or error.get("message") or "")


def _finished(job):
    if job["status"] == "failed":
        error = job.get("error") or {}
        raise RelayError(error.get("code") or "failed", error.get("detail") or error.get("message") or "")
    return job


async def _run(client, body):
    job      = _json(await client.post("/api/jobs", json=body))
    deadline = time.monotonic() + WAIT_SECONDS
    while job["status"] in ("queued", "running"):
        if time.monotonic() > deadline:
            raise RelayError("timeout")
        job = _json(await client.get(f"/api/jobs/{job['id']}", params={"wait": POLL_SECONDS}))
    return _finished(job)


async def relay_problem():
    """None when a worker that downloads audio is connected; otherwise a RelayError saying why
    songs can't be downloaded right now:

    no_token      YT_RELAY_TOKEN is missing from .env
    unauthorized  the hub doesn't know that key
    unreachable   the hub isn't running
    no_worker     no home PC is connected (or none of them downloads audio)
    """
    try:
        async with _client() as client:
            data = _json(await client.get("/api/workers", timeout=5))
    except RelayError as e:
        return e
    except httpx.HTTPError as e:
        return RelayError("unreachable", f"{type(e).__name__}: {e}")
    except ValueError as e:
        return RelayError("failed", f"bad answer from the hub: {e}")
    if not any("audio" in worker.get("kinds", []) for worker in data.get("workers", [])):
        return RelayError("no_worker")
    return None


async def download_audio(url, folder, filename):
    """Download the audio of the YouTube video `url` to folder/filename.

    The file only appears under its final name once it is complete, so a failed
    download never leaves a broken file that would later count as cached.

    :raises RelayError: the hub or the worker could not download it
    :raises httpx.HTTPError: the hub is unreachable
    """
    os.makedirs(folder, exist_ok=True)
    path = os.path.join(folder, filename)
    temp = path + ".tmpdl"
    try:
        async with _client() as client:
            job = await _run(client, {"kind": "audio", "url": url})
            async with client.stream("GET", f"/api/jobs/{job['id']}/file") as response:
                if (response.status_code != 200):
                    raise RelayError("failed", f"file HTTP {response.status_code}")
                async with aiofiles.open(temp, "wb") as f:
                    async for chunk in response.aiter_bytes(64 * 1024):
                        await f.write(chunk)
        os.replace(temp, path)
        return path
    finally:
        if os.path.isfile(temp):
            try:
                os.remove(temp)
            except OSError:
                pass


def playlist(url, limit):
    """[(title, video url)] of the playlist in `url`, at most `limit` songs (blocking).

    :raises RelayError: the hub or the worker could not read it
    :raises httpx.HTTPError: the hub is unreachable
    """
    with _sync_client() as client:
        job      = _json(client.post("/api/jobs", json={"kind": "info", "url": url, "playlistEnd": limit}))
        deadline = time.monotonic() + WAIT_SECONDS
        while job["status"] in ("queued", "running"):
            if time.monotonic() > deadline:
                raise RelayError("timeout")
            job = _json(client.get(f"/api/jobs/{job['id']}", params={"wait": POLL_SECONDS}))
    entries = _finished(job)["result"].get("entries") or []
    return [(entry.get("title") or entry["id"], f"https://www.youtube.com/watch?v={entry['id']}")
            for entry in entries[:limit]]
