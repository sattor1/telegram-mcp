import asyncio
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock

import pytest
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from mcp.server.mcpserver.exceptions import ToolError
from telethon import types, utils

from tg_mcp import access, approval, media
from tg_mcp.access import Grant, Refused
from tg_mcp.server import create_server
from tg_mcp.service import Telegram

READ = {
    "list_chats",
    "get_messages",
    "search_messages",
    "get_message_context",
    "get_unread_messages",
    "transcribe_media",
    "view_video",
    "get_chat",
    "list_messages",
    "search_global",
    "get_pinned_messages",
    "get_post_comments",
    "get_message_link",
    "list_topics",
    "open_photo",
    "inspect_document",
    "get_drafts",
}
WRITE = {
    "request_send_message",
    "reply_to_message",
    "edit_message",
    "forward_message",
    "save_draft",
    "send_scheduled_message",
    "send_reaction",
    "send_file",
}


def msg(i, chat=11):
    return NS(
        id=i,
        chat_id=chat,
        raw_text="test",
        date=datetime.now(UTC),
        sender_id=chat,
        out=False,
    )


@pytest.fixture
def app(monkeypatch):
    client = AsyncMock()
    client.get_entity.return_value = types.User(id=11, first_name="Anna")
    client.return_value = NS(full_user=types.UserFull(11, None, None, 0))
    profile = access.Profile(1, "test", "fake", 55, [Grant(11, 100, True), Grant(-23, None)])
    monkeypatch.setattr(access, "load", lambda: profile)
    return Telegram(client, profile)


async def test_real_stdio_handshake_without_login():
    params = StdioServerParameters(
        command=str(Path(__file__).resolve().parents[1] / "scripts/serve"), args=[], cwd="/"
    )
    async with asyncio.timeout(20):
        async with stdio_client(params) as (r, w), ClientSession(r, w) as session:
            await session.initialize()
            tools = (await session.list_tools()).tools
            assert {t.name for t in tools} == READ | WRITE
            assert {t.name for t in tools if t.annotations.read_only_hint} == READ
            assert all(t.annotations.destructive_hint for t in tools if t.name in WRITE)
            file = next(t for t in tools if t.name == "send_file")
            assert set(file.input_schema["properties"]) == {"chat_id", "caption", "as_photo"}
            send = next(t for t in tools if t.name == "request_send_message")
            assert set(send.input_schema["properties"]) == {"text", "chat_id"}
            assert send.annotations.destructive_hint


def test_signed_ids_are_distinct():
    for key in (11, -11, -1000000000011):
        assert utils.get_peer_id(Grant(key, 42).peer()) == key


async def test_rejects_chats_before_network(app):
    for key in (-11, 23, 777000):
        with pytest.raises(Refused):
            await app.history(key, 5)
        with pytest.raises(Refused):
            await app.inspect(key, 12)
        with pytest.raises(Refused):
            await app.send(key, "text")
    app.client.get_messages.assert_not_called()
    app.client.get_entity.assert_not_called()


async def test_filters_dialogs_and_unread(app):
    app.client.return_value = NS(
        users=[types.User(id=11, first_name="Anna")],
        chats=[],
        dialogs=[
            NS(peer=types.PeerUser(ident), unread_count=2, read_inbox_max_id=4)
            for ident in (11, 77)
        ],
    )
    assert [c["title"] for c in await app.chats()] == ["Anna"]
    outgoing = msg(7)
    outgoing.out = True
    app.client.get_messages.return_value = [outgoing, msg(6, 12), msg(5), msg(4)]
    assert [m["id"] for m in await app.history(11, 15, unread=True)] == [5]
    app.client.send_read_acknowledge.assert_not_called()


async def test_search_context_boundaries(app):
    app.client.get_messages.side_effect = [
        [msg(3), msg(2, 12)],
        msg(3),
        [msg(4), msg(2), msg(5, 12)],
    ]
    assert len(await app.history(11, 10, query="test")) == 1
    assert app.client.get_messages.call_args.kwargs["search"] == "test"
    assert [m["id"] for m in await app.context(11, 3, 1)] == [2, 3, 4]


async def test_wrong_message_chat_cannot_be_downloaded(app):
    app.client.get_messages.return_value = msg(5, 22)
    with pytest.raises(Refused):
        await app.inspect(11, 5)
    app.client.iter_download.assert_not_called()


async def test_send_only_after_exact_confirmation(app, monkeypatch):
    check = AsyncMock(side_effect=[False, True, False])
    monkeypatch.setattr(approval, "confirm", check)
    server = create_server(app)
    args = {"chat_id": 11, "text": "test **literal**"}
    await server.call_tool("request_send_message", {**args, "approved": True})
    app.client.send_message.assert_not_called()
    check.assert_awaited_once_with(55, 11, "Anna", args["text"])
    app.client.send_message.return_value = msg(9)
    await server.call_tool("request_send_message", args)
    await server.call_tool("request_send_message", args)
    app.client.send_message.assert_awaited_once_with(
        types.InputPeerUser(11, 100), args["text"], parse_mode=None, link_preview=False
    )


async def test_deny_unapproved_targets_and_invisible_text(app, monkeypatch):
    check = AsyncMock(return_value=True)
    monkeypatch.setattr(approval, "confirm", check)
    for key, text in ((-23, "test"), (11, "\u202eabc"), (11, "  "), (11, "x" * 501)):
        with pytest.raises(Refused):
            await app.send(key, text)
    app.client.get_entity.return_value = types.User(id=12)
    with pytest.raises(Refused):
        await app.send(11, "test")
    check.assert_not_called()
    app.client.send_message.assert_not_called()


@pytest.mark.parametrize(
    "code,out", [(1, b"APPROVED"), (0, b"DENIED"), (0, b""), (0, b"APPROVED\n")]
)
async def test_native_confirmation_fails_closed(monkeypatch, code, out):
    process = NS(returncode=code, communicate=AsyncMock(return_value=(out, b"")))
    launch = AsyncMock(return_value=process)
    monkeypatch.setattr(asyncio, "create_subprocess_exec", launch)
    assert await approval.confirm(1, 2, "A", "private content") == (
        code == 0 and out == b"APPROVED\n"
    )
    assert "private content" not in str(launch.call_args)
    assert b"private content" in process.communicate.call_args.args[0]


async def test_no_raw_errors_or_invalid_limits(app):
    server = create_server(app)
    with pytest.raises(ToolError):
        await server.call_tool("get_messages", {"chat_id": 11, "limit": 31})
    app.client.get_messages.assert_not_called()
    app.client.get_messages.side_effect = ValueError("sensitive")
    with pytest.raises(ToolError) as caught:
        await server.call_tool("get_messages", {"chat_id": 11})
    assert "sensitive" not in str(caught.value)


async def test_mcp_video_content(app, monkeypatch):
    monkeypatch.setattr(media, "download", AsyncMock(return_value=b"x"))
    monkeypatch.setattr(
        media,
        "process",
        AsyncMock(return_value={"duration": 4, "frames": [{"seconds": 2, "jpeg": "YWJj"}]}),
    )
    app.client.get_messages.return_value = msg(7)
    result = await create_server(app).call_tool("view_video", {"chat_id": 11, "message_id": 7})
    assert result.content[-1].mime_type == "image/jpeg"


async def test_revocation_during_confirmation(app, monkeypatch):
    async def revoke(*_):
        monkeypatch.setattr(access, "load", lambda: None)
        return True

    monkeypatch.setattr(approval, "confirm", revoke)
    with pytest.raises(Refused, match="Доступ изменился"):
        await app.send(11, "test")
    app.client.send_message.assert_not_called()


async def test_revoked_profile_blocks_results(app, monkeypatch):
    async def revoke(*args, **kwargs):
        monkeypatch.setattr(access, "load", lambda: None)
        return [msg(42)]

    app.client.get_messages.side_effect = revoke
    server = create_server(app)
    for _ in range(2):
        with pytest.raises(ToolError, match="Доступ изменился"):
            await server.call_tool("get_messages", {"chat_id": 11})
    app.client.get_messages.assert_awaited_once()


async def test_empty_grants_and_service_account(app):
    for grants in [[], [Grant(777000, 100, True)]]:
        tg = Telegram(app.client, access.Profile(1, "test", "fake", 55, grants))
        assert await tg.chats() == []
        with pytest.raises(Refused):
            await tg.send(777000, "test")
    app.client.assert_not_called()


async def test_unconfigured_server(monkeypatch):
    monkeypatch.setattr(access, "load", lambda: None)
    connect = AsyncMock()
    monkeypatch.setattr(access, "connect", connect)
    with pytest.raises(ToolError, match="setup"):
        await create_server().call_tool("list_chats", {})
    connect.assert_not_called()


async def test_permissions_require_explicit_send(monkeypatch):
    async def dialogs(**_):
        for key in (777000, 11, 22):
            yield NS(id=key, entity=types.User(id=key, access_hash=7))

    answers = iter(["11,22", "11", "да"])
    monkeypatch.setattr("builtins.input", lambda _: next(answers))
    assert await access.permissions(NS(iter_dialogs=dialogs)) == [
        Grant(11, 7, True),
        Grant(22, 7),
    ]


async def test_confirm_timeout(app, monkeypatch):
    process = NS(
        returncode=None,
        communicate=AsyncMock(side_effect=TimeoutError),
        wait=AsyncMock(),
        kill=lambda: None,
    )
    monkeypatch.setattr(asyncio, "create_subprocess_exec", AsyncMock(return_value=process))
    assert await app.send(11, "test") == {"status": "cancelled"}
    process.wait.assert_awaited_once()
    app.client.send_message.assert_not_called()
