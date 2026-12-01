import json

import httpx
import pytest

import utils.yt_relay as yt_relay


class FakeHub:
    """Answers like yt-relay's hub; `fail` makes every job end with that error code."""
    def __init__(self, fail=None, workers=None):
        self.fail     = fail
        self.workers  = workers if workers is not None else [{"name": "home", "kinds": ["video", "audio", "info"]}]
        self.requests = []

    def __call__(self, request):
        self.requests.append(request)
        path = request.url.path
        if (request.headers["authorization"] != "Bearer secret"):
            return httpx.Response(401, json={"error": {"code": "unauthorized", "message": "金鑰不對"}})
        if (path == "/api/workers"):
            return httpx.Response(200, json={"workers": self.workers})
        if (path == "/api/jobs" and request.method == "POST"):
            body = json.loads(request.content)
            return httpx.Response(202, json={"id": "job1", "kind": body["kind"], "status": "queued"})
        if (path == "/api/jobs/job1"):
            assert request.url.params["wait"] == "50"
            if (self.fail):
                return httpx.Response(200, json={"id": "job1", "status": "failed",
                                                 "error": {"code": self.fail, "message": "x", "detail": "why"}})
            kind = json.loads(self.requests[-2].content)["kind"]
            result = ({"type": "playlist", "entries": [{"id": "aaaaaaaaaaa", "title": "第一首"}, {"id": "bbbbbbbbbbb", "title": ""}]}
                      if kind == "info" else {"id": "jNQXAC9IVRw", "ext": "m4a"})
            return httpx.Response(200, json={"id": "job1", "status": "done", "result": result})
        if (path == "/api/jobs/job1/file"):
            return httpx.Response(200, content=b"audio bytes")
        return httpx.Response(404, json={"error": {"code": "not_found", "message": "x"}})


@pytest.fixture
def hub(monkeypatch):
    monkeypatch.setenv("YT_RELAY_URL", "http://hub.test/")
    monkeypatch.setenv("YT_RELAY_TOKEN", "secret")
    fake = FakeHub()
    url, headers = "http://hub.test", {"authorization": "Bearer secret"}
    monkeypatch.setattr(yt_relay, "_client",
                        lambda: httpx.AsyncClient(base_url=url, headers=headers, transport=httpx.MockTransport(fake)))
    monkeypatch.setattr(yt_relay, "_sync_client",
                        lambda: httpx.Client(base_url=url, headers=headers, transport=httpx.MockTransport(fake)))
    return fake


def test_settings_come_from_env(monkeypatch):
    monkeypatch.delenv("YT_RELAY_URL", raising=False)
    monkeypatch.setenv("YT_RELAY_TOKEN", "secret")
    assert yt_relay._settings() == ("http://127.0.0.1:9040", {"authorization": "Bearer secret"})
    monkeypatch.setenv("YT_RELAY_URL", "http://hub:8080/")
    assert yt_relay._settings()[0] == "http://hub:8080"


@pytest.mark.parametrize("token", [None, "", "None"])
def test_missing_token_is_reported_as_such(monkeypatch, token):
    if (token is None):
        monkeypatch.delenv("YT_RELAY_TOKEN", raising=False)
    else:
        monkeypatch.setenv("YT_RELAY_TOKEN", token)
    with pytest.raises(yt_relay.RelayError) as error:
        yt_relay._settings()
    assert error.value.code == "no_token"
    assert error.value.reason == "小俠還沒設定 yt-relay 的金鑰"


@pytest.mark.asyncio
async def test_downloads_audio(hub, tmp_path):
    path = await yt_relay.download_audio("https://youtu.be/jNQXAC9IVRw", str(tmp_path / "music"), "Song")
    assert path == str(tmp_path / "music" / "Song")
    assert (tmp_path / "music" / "Song").read_bytes() == b"audio bytes"
    assert json.loads(hub.requests[0].content) == {"kind": "audio", "url": "https://youtu.be/jNQXAC9IVRw"}


@pytest.mark.asyncio
async def test_failed_download_leaves_no_file(hub, tmp_path):
    hub.fail = "age_restricted"
    with pytest.raises(yt_relay.RelayError) as error:
        await yt_relay.download_audio("https://youtu.be/jNQXAC9IVRw", str(tmp_path), "Song")
    assert error.value.code == "age_restricted"
    assert error.value.reason == "有年齡限制"
    assert list(tmp_path.iterdir()) == []


def test_reads_playlists(hub):
    songs = yt_relay.playlist("https://www.youtube.com/playlist?list=PLx", 25)
    assert songs == [("第一首", "https://www.youtube.com/watch?v=aaaaaaaaaaa"),
                     ("bbbbbbbbbbb", "https://www.youtube.com/watch?v=bbbbbbbbbbb")]
    assert json.loads(hub.requests[0].content) == {"kind": "info", "url": "https://www.youtube.com/playlist?list=PLx", "playlistEnd": 25}


@pytest.mark.asyncio
async def test_no_problem_while_a_worker_downloads_audio(hub):
    assert await yt_relay.relay_problem() is None


@pytest.mark.asyncio
@pytest.mark.parametrize("workers", [[], [{"name": "old", "kinds": ["info"]}]])
async def test_problem_when_no_worker_downloads_audio(hub, workers):
    hub.workers = workers
    problem = await yt_relay.relay_problem()
    assert problem.code == "no_worker"
    assert problem.reason == "下載 YouTube 用的電腦沒開"


@pytest.mark.asyncio
async def test_problem_when_the_token_is_missing(monkeypatch):
    monkeypatch.delenv("YT_RELAY_TOKEN", raising=False)
    assert (await yt_relay.relay_problem()).code == "no_token"


@pytest.mark.asyncio
async def test_problem_when_the_hub_refuses_the_token(hub, monkeypatch):
    url, headers = "http://hub.test", {"authorization": "Bearer wrong"}
    monkeypatch.setattr(yt_relay, "_client",
                        lambda: httpx.AsyncClient(base_url=url, headers=headers, transport=httpx.MockTransport(hub)))
    problem = await yt_relay.relay_problem()
    assert problem.code == "unauthorized"
    assert problem.reason == "小俠的 yt-relay 金鑰不對"


@pytest.mark.asyncio
async def test_problem_when_the_hub_is_unreachable(monkeypatch):
    def refuse(request):
        raise httpx.ConnectError("connection refused")
    monkeypatch.setattr(yt_relay, "_client", lambda: httpx.AsyncClient(base_url="http://hub.test", transport=httpx.MockTransport(refuse)))
    problem = await yt_relay.relay_problem()
    assert problem.code == "unreachable"
    assert "connection refused" in str(problem)
