import asyncio

import pytest

from utils.GrabYtList import yt_proxy_down, ytdlp_options


async def serve(reply):
    """A local stand-in for the tunnel's SOCKS port; `reply` is what it answers to the greeting."""
    async def handle(reader, writer):
        await reader.read(3)
        if (reply is not None):
            writer.write(reply)
            await writer.drain()
        await reader.read()        # until yt_proxy_down hangs up
        writer.close()
    server = await asyncio.start_server(handle, "127.0.0.1", 0)
    return server, server.sockets[0].getsockname()[1]


@pytest.mark.asyncio
async def test_no_proxy_configured(monkeypatch):
    monkeypatch.delenv("YT_PROXY", raising=False)
    assert await yt_proxy_down() is False
    assert "proxy" not in ytdlp_options()


@pytest.mark.asyncio
async def test_proxy_up(monkeypatch):
    server, port = await serve(b"\x05\x00")
    monkeypatch.setenv("YT_PROXY", f"socks5h://127.0.0.1:{port}")
    async with server:
        assert await yt_proxy_down() is False
    assert ytdlp_options()["proxy"] == f"socks5h://127.0.0.1:{port}"


@pytest.mark.asyncio
async def test_proxy_not_listening(monkeypatch):
    server, port = await serve(b"\x05\x00")
    server.close()
    await server.wait_closed()
    monkeypatch.setenv("YT_PROXY", f"socks5h://127.0.0.1:{port}")
    assert await yt_proxy_down() is True


@pytest.mark.asyncio
async def test_proxy_listening_but_pc_asleep(monkeypatch):
    # the server still holds the tunnel's port but nobody answers the SOCKS greeting
    server, port = await serve(None)
    monkeypatch.setenv("YT_PROXY", f"socks5h://127.0.0.1:{port}")
    async with server:
        assert await yt_proxy_down() is True
