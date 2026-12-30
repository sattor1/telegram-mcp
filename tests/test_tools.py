import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, Mock

import pytest
from mcp.server.mcpserver.exceptions import ToolError
from telethon import functions, types, utils

from tg_mcp import access, approval
from tg_mcp.server import create_server
from tg_mcp.service import Telegram

CHAT = 11
SOURCE = -1000000000022
GROUP = -1000000000033
NOW = datetime(2026, 1, 2, tzinfo=UTC)
TARGET = {"chat_id": CHAT, "message_id": 9}


def message(i=9, chat=CHAT, text="literal **text**", **kwargs):
    peer = types.PeerUser(chat) if chat > 0 else types.PeerChannel(utils.resolve_id(chat)[0])
    return types.Message(i, peer, message=text, date=kwargs.pop("date", NOW), **kwargs)


def channel(chat, **kwargs):
    return types.Channel(
        utils.resolve_id(chat)[0], "Channel", types.ChatPhotoEmpty(), NOW, **kwargs
    )


@pytest.fixture
def env(monkeypatch):
    profile = access.Profile(
        1,
        "test",
        "fake",
        55,
        [access.Grant(CHAT, 1, True), access.Grant(SOURCE, 2), access.Grant(GROUP, 3)],
    )
    monkeypatch.setattr(access, "load", lambda: profile)
    client = AsyncMock()
    client.get_entity.side_effect = lambda peer: (
        types.User(id=CHAT, first_name="Anna")
        if isinstance(peer, types.InputPeerUser)
        else channel(utils.get_peer_id(peer), forum=True, megagroup=True)
    )
    client.get_messages.return_value = message(out=True, from_id=types.PeerUser(55))
    client.send_message.return_value = message(10)
    client.edit_message.return_value = message()
    client.send_file.return_value = message(13)
    client.return_value = True
    confirm = AsyncMock(return_value=True)
    picker = AsyncMock(return_value=(Path("/example/photo.jpg"), b"exact bytes"))
    monkeypatch.setattr(approval, "confirm", confirm)
    monkeypatch.setattr(approval, "choose_file", picker)
    tg = Telegram(client, profile)
    server = create_server(tg)

    async def call(name, args):
        result = await server.call_tool(name, args)
        assert not result.is_error
        return result.content

    return NS(tg=tg, client=client, call=call, confirm=confirm, picker=picker)


async def test_global_never_reads_outside_grants_or_leaks_mismatched_rows(env):
    env.client.get_messages.side_effect = [
        [message(), message(chat=99)],
        [message(chat=SOURCE, date=NOW + timedelta(days=1))],
        [message(chat=GROUP, date=NOW - timedelta(days=1))],
    ]
    result = await env.call("search_global", {"query": "text", "limit": 2})
    assert [json.loads(x.text)["chat_id"] for x in result] == [SOURCE, CHAT]
    calls = env.client.get_messages.await_args_list
    assert [utils.get_peer_id(c.args[0]) for c in calls] == [CHAT, SOURCE, GROUP]
    assert all(c.kwargs["search"] == "text" for c in calls)
    env.tg.grants.clear()
    assert await env.tg.search_all("text", 30) == []
    assert env.client.get_messages.await_count == 3


async def test_date_range_pins_and_topic(env):
    env.client.get_messages.return_value = [
        message(10, date=NOW + timedelta(days=1)),
        message(),
        message(8, date=NOW - timedelta(seconds=1)),
    ]
    args = {"chat_id": CHAT, "from_date": "2026-01-02", "to_date": "2026-01-02"}
    result = await env.call("list_messages", args)
    assert [json.loads(x.text)["id"] for x in result] == [9]
    assert env.client.get_messages.await_args.kwargs["offset_date"] == NOW + timedelta(days=1)
    with pytest.raises(ToolError):
        await env.call("list_messages", {**args, "to_date": "2026-01-01"})
    await env.call("get_pinned_messages", {"chat_id": CHAT, "before_id": 42})
    kwargs = env.client.get_messages.await_args.kwargs
    assert isinstance(kwargs["filter"], types.InputMessagesFilterPinned)
    assert kwargs["offset_id"] == 42
    env.client.get_messages.return_value = [
        message(
            chat=GROUP,
            reply_to=types.MessageReplyHeader(
                forum_topic=True, reply_to_msg_id=8, reply_to_top_id=5
            ),
        )
    ]
    rows = await env.call("list_messages", {"chat_id": GROUP, "topic_id": 5})
    assert json.loads(rows[0].text)["topic_id"] == 5
    assert env.client.get_messages.await_args.kwargs["reply_to"] == 5


async def test_unread_cursor_passes_all_outgoing_page(env):
    env.client.return_value = NS(
        users=[],
        chats=[],
        dialogs=[NS(peer=types.PeerUser(CHAT), unread_count=1, read_inbox_max_id=5)],
    )
    env.client.get_messages.side_effect = [
        [message(9, out=True), message(8, out=True)],
        [message(6), message(5)],
        [],
    ]
    args = {"chat_id": CHAT, "with_cursor": True, "limit": 2}
    page = json.loads((await env.call("get_unread_messages", args))[0].text)
    assert page == {"messages": [], "next_before_id": 8}
    page = json.loads((await env.call("get_unread_messages", {**args, "before_id": 8}))[0].text)
    assert [row["id"] for row in page["messages"]] == [6]
    assert env.client.get_messages.await_args.kwargs["offset_id"] == 8
    assert env.client.get_messages.await_args.kwargs["min_id"] == 5
    env.client.send_read_acknowledge.assert_not_called()


async def test_drafts_are_scoped_and_do_not_expose_files(env):
    env.client.return_value = NS(
        users=[],
        chats=[],
        dialogs=[
            NS(peer=peer, draft=types.DraftMessage("draft", NOW))
            for peer in [types.PeerUser(CHAT), types.PeerChannel(22), types.PeerUser(777000)]
        ],
    )
    assert [row["chat_id"] for row in await env.tg.drafts()] == [CHAT, SOURCE]
    rows = await env.call("get_drafts", {"chat_id": CHAT})
    assert len(rows) == 1 and json.loads(rows[0].text)["text"] == "draft"
    request = env.client.await_args.args[0]
    assert isinstance(request, functions.messages.GetPeerDialogsRequest)
    assert len(request.peers) == 1
    assert utils.get_peer_id(request.peers[0].peer) == CHAT


async def test_chat_details_hide_phone_and_access_hash(env):
    user = types.UserFull(CHAT, None, None, 0, about="bio", noforwards_my_enabled=True)
    env.client.return_value = NS(full_user=user)
    row = json.loads((await env.call("get_chat", {"chat_id": CHAT}))[0].text)
    assert row["about"] == "bio" and row["protected"]
    assert "phone" not in row and "access_hash" not in row
    assert isinstance(env.client.await_args.args[0], functions.users.GetFullUserRequest)
    env.client.return_value = NS(full_chat=NS(id=22, about="group", participants_count=29))
    assert (await env.tg.chat(SOURCE))["participants"] == 29
    with pytest.raises(access.Refused):
        await env.tg.chat(GROUP)


async def test_comments_require_both_grants_and_filter_discussion(env):
    post = message(
        chat=SOURCE, replies=types.MessageReplies(2, 1, comments=True, channel_id=33)
    )
    env.client.get_messages.side_effect = [post, [message(45, GROUP), message(44, CHAT)], post]
    args = {"chat_id": SOURCE, "message_id": 9}
    rows = await env.call("get_post_comments", args)
    assert [json.loads(row.text)["id"] for row in rows] == [45]
    assert env.client.get_messages.await_args.kwargs["reply_to"] == 9
    del env.tg.grants[GROUP]
    with pytest.raises(ToolError, match="группу обсуждения"):
        await env.call("get_post_comments", args)
    assert env.client.get_messages.await_count == 3


async def test_links_and_forum_page(env):
    env.client.get_messages.return_value = message(chat=SOURCE)
    env.client.return_value = NS(link="https://t.me/c/22/9")
    result = await env.call("get_message_link", {"chat_id": SOURCE, "message_id": 9})
    assert json.loads(result[0].text)["link"] == "https://t.me/c/22/9"
    assert isinstance(
        env.client.await_args.args[0], functions.channels.ExportMessageLinkRequest
    )
    with pytest.raises(ToolError):
        await env.call("get_message_link", TARGET)
    topic = types.ForumTopic(
        id=5,
        date=NOW,
        peer=types.PeerChannel(33),
        title="topic",
        icon_color=1,
        top_message=9,
        read_inbox_max_id=6,
        read_outbox_max_id=5,
        unread_count=2,
        unread_mentions_count=1,
        unread_reactions_count=0,
        unread_poll_votes_count=0,
        from_id=types.PeerUser(11),
        notify_settings=types.PeerNotifySettings(),
    )
    env.client.return_value = NS(topics=[topic], messages=[message(chat=GROUP)])
    result = await env.call("list_topics", {"chat_id": GROUP, "limit": 1})
    page = json.loads(result[0].text)
    assert page["topics"][0]["id"] == 5
    await env.call("list_topics", {"chat_id": GROUP, **page["next"]})
    req = env.client.await_args.args[0]
    assert req.offset_id == 9 and req.offset_topic == 5 and req.offset_date == NOW
    assert bytes(req)


WRITES = [
    ("reply_to_message", {**TARGET, "text": "reply"}),
    ("save_draft", {"chat_id": CHAT, "text": "draft"}),
    ("send_file", {"chat_id": CHAT, "caption": "photo", "as_photo": True}),
    ("forward_message", {"from_chat_id": SOURCE, "to_chat_id": CHAT, "message_id": 9}),
    ("send_reaction", {**TARGET, "emoji": "👍"}),
    (
        "send_scheduled_message",
        {
            "chat_id": CHAT,
            "text": "later",
            "schedule_at": (datetime.now(UTC) + timedelta(days=1)).isoformat(),
        },
    ),
    ("edit_message", {**TARGET, "text": "edit"}),
]


def assert_no_changes(client):
    for name in [
        "send_message",
        "send_file",
        "upload_file",
        "edit_message",
        "forward_messages",
    ]:
        getattr(client, name).assert_not_called()
    client.assert_not_called()


@pytest.mark.parametrize("tool,args", WRITES)
async def test_every_write_checks_permissions_and_requires_confirmation(env, tool, args):
    key = "to_chat_id" if tool == "forward_message" else "chat_id"
    for denied in [GROUP, 777000, 99]:
        with pytest.raises(ToolError):
            await env.call(tool, {**args, key: denied})
    env.client.get_entity.assert_not_called()
    env.picker.assert_not_called()
    env.confirm.assert_not_called()
    env.confirm.return_value = False
    if tool == "forward_message":
        env.client.get_messages.return_value = message(chat=SOURCE)
    result = await env.call(tool, {**args, "approved": True})
    assert json.loads(result[0].text)["status"] == "cancelled"
    env.confirm.assert_awaited_once()
    assert env.confirm.await_args.args[:3] == (55, CHAT, "Anna")
    assert_no_changes(env.client)


@pytest.mark.parametrize("tool,args", WRITES)
async def test_every_write_checks_revocation_after_consent(env, monkeypatch, tool, args):
    def revoke(*_, **kwargs):
        monkeypatch.setattr(access, "load", lambda: None)
        return True

    if tool == "forward_message":
        env.client.get_messages.return_value = message(chat=SOURCE)
    env.confirm.side_effect = revoke
    with pytest.raises(ToolError, match="Доступ изменился"):
        await env.call(tool, args)
    assert_no_changes(env.client)


async def test_write_requests_match_confirmation(env):
    for tool, args in WRITES:
        if tool == "forward_message":
            env.client.get_messages.return_value = message(chat=SOURCE)
        else:
            env.client.get_messages.return_value = message(out=True, from_id=types.PeerUser(55))
        await env.call(tool, args)
        detail = env.confirm.await_args
        if "text" in args:
            assert detail.args[-1] == args["text"]
        if tool in {"save_draft", "send_reaction"}:
            req = env.client.await_args.args[0]
            assert bytes(req) and utils.get_peer_id(req.peer) == CHAT
            if tool == "save_draft":
                assert req.message == "draft" and req.no_webpage
            else:
                assert req.msg_id == 9 and req.reaction[0].emoticon == detail.args[-1] == "👍"
        if tool == "send_file":
            assert "photo.jpg" in detail.kwargs["action"]
            env.client.upload_file.assert_awaited_once_with(
                b"exact bytes", file_name="photo.jpg"
            )
            assert isinstance(
                env.client.send_file.await_args.args[1], types.InputMediaUploadedPhoto
            )
            assert env.client.send_file.await_args.kwargs == {
                "caption": "photo",
                "parse_mode": None,
            }
        if tool == "forward_message":
            assert detail.args[-1] == "literal **text**"
            assert str(SOURCE) in detail.kwargs["action"]
            env.client.forward_messages.assert_not_called()
            assert env.client.send_message.await_args.args[1] == detail.args[-1]
    assert env.confirm.await_count == len(WRITES)
    reply, forwarded, scheduled = env.client.send_message.await_args_list
    assert utils.get_peer_id(forwarded.args[0]) == CHAT
    assert forwarded.kwargs == {"parse_mode": None, "link_preview": False}
    assert reply.kwargs == {"reply_to": 9, "parse_mode": None, "link_preview": False}
    assert scheduled.kwargs["schedule"].tzinfo and scheduled.args[1] == "later"
    assert env.client.edit_message.await_args.args[1:] == (9, "edit")
    assert env.client.edit_message.await_args.kwargs == {
        "link_preview": False,
        "parse_mode": None,
    }


async def test_invalid_targets_and_text_fail_before_approval(env):
    env.client.get_messages.return_value = message(chat=99)
    for tool in ["reply_to_message", "edit_message", "send_reaction"]:
        with pytest.raises(ToolError):
            await env.call(tool, {**TARGET, "text": "text", "emoji": "👍"})
    env.client.get_messages.return_value = message()
    for tool, args in [
        ("edit_message", {**TARGET, "text": "not mine"}),
        ("save_draft", {"chat_id": CHAT, "text": "line\n" * 10}),
        ("send_reaction", {**TARGET, "emoji": "paid"}),
        ("send_file", {"chat_id": CHAT, "caption": "\u202eabc"}),
        (
            "send_scheduled_message",
            {"chat_id": CHAT, "text": "test", "schedule_at": "2030-01-01T00:00:00"},
        ),
        (
            "send_scheduled_message",
            {"chat_id": CHAT, "text": "test", "schedule_at": "2020-01-01T00:00:00Z"},
        ),
    ]:
        with pytest.raises(ToolError):
            await env.call(tool, args)
    env.confirm.assert_not_called()
    env.picker.assert_not_called()
    assert_no_changes(env.client)


async def test_forward_denies_attachments_protected_and_changed_source(env):
    args = {"from_chat_id": SOURCE, "to_chat_id": CHAT, "message_id": 9}
    for kwargs in [
        {"media": types.MessageMediaPhoto()},
        {"noforwards": True},
        {"ttl_period": 20},
        {"entities": [types.MessageEntityBold(0, 2)]},
    ]:
        env.client.get_messages.return_value = message(chat=SOURCE, **kwargs)
        with pytest.raises(ToolError):
            await env.call("forward_message", args)
    env.confirm.assert_not_called()
    env.client.get_messages.side_effect = [
        message(chat=SOURCE),
        message(chat=SOURCE, text="changed"),
    ]
    with pytest.raises(ToolError, match="изменилось"):
        await env.call("forward_message", args)
    env.confirm.assert_awaited_once()
    assert_no_changes(env.client)


async def test_picker_cancel_and_revoke_during_upload(env, monkeypatch):
    env.picker.return_value = None
    await env.call("send_file", {"chat_id": CHAT, "file_path": "/ignored"})
    env.picker.assert_awaited_once_with()
    env.confirm.assert_not_called()
    assert_no_changes(env.client)
    env.picker.return_value = (Path("/test.pdf"), b"test")
    env.client.upload_file.side_effect = lambda *a, **kw: monkeypatch.setattr(
        access, "load", lambda: None
    )
    with pytest.raises(ToolError, match="Доступ изменился"):
        await env.call("send_file", {"chat_id": CHAT})
    env.client.send_file.assert_not_called()


def test_snapshot_refuses_links_and_keeps_original_bytes(tmp_path):
    path = tmp_path / "example.txt"
    path.write_bytes(b"before")
    data = approval._snapshot(path)
    path.write_bytes(b"after")
    assert data == b"before"
    link = tmp_path / "link"
    link.symlink_to(path)
    with pytest.raises(OSError):
        approval._snapshot(link)
    path.write_bytes(b"")
    with pytest.raises(access.Refused):
        approval._snapshot(path)


async def test_restrictions_on_private_chats_and_after_download(env, monkeypatch):
    env.client.iter_download = Mock()
    for flag in ["noforwards_peer_enabled", "noforwards_my_enabled"]:
        env.client.return_value = NS(
            full_user=types.UserFull(CHAT, None, None, 0, **{flag: True})
        )
        with pytest.raises(ToolError, match="запрещает"):
            await env.call("open_photo", TARGET)
    env.client.iter_download.assert_not_called()
    env.client.side_effect = [
        NS(full_user=types.UserFull(CHAT, None, None, 0)),
        env.client.return_value,
    ]
    monkeypatch.setattr(
        "tg_mcp.media.inspect_file", AsyncMock(return_value={"text": "sensitive"})
    )
    with pytest.raises(ToolError, match="запрещает"):
        await env.call("inspect_document", TARGET)


async def test_mcp_photo_and_document_in_memory(env):
    import base64
    import io
    from contextlib import asynccontextmanager

    from PIL import Image

    photo = io.BytesIO()
    Image.new("RGB", (2400, 1200), color="teal").save(photo, "PNG")
    data = photo.getvalue()

    @asynccontextmanager
    async def download(_):
        async def chunks():
            yield data

        yield chunks()

    env.client.iter_download = download
    env.client.return_value = NS(full_user=types.UserFull(CHAT, None, None, 0))
    env.client.get_messages.return_value = message(
        media=types.MessageMediaPhoto(
            photo=types.Photo(1, 2, b"", NOW, [types.PhotoSize("x", 2400, 1200, len(data))], 1)
        )
    )
    result = await env.call("open_photo", TARGET)
    assert result[0].mime_type == "image/jpeg"
    with Image.open(io.BytesIO(base64.b64decode(result[0].data))) as image:
        assert image.size == (2048, 1024)
    data = b"key,value\n1,2"
    doc = types.Document(
        1, 2, b"", NOW, "text/csv", len(data), 1, [types.DocumentAttributeFilename("file.csv")]
    )
    env.client.get_messages.return_value = message(
        media=types.MessageMediaDocument(document=doc)
    )
    result = await env.call("inspect_document", TARGET)
    assert json.loads(result[0].text)["text"] == data.decode()
    with pytest.raises(ToolError):
        await env.call("open_photo", TARGET)
    env.client.iter_download = Mock()
    for media in [
        types.MessageMediaDocument(document=doc, ttl_seconds=2),
        types.MessageMediaPhoto(ttl_seconds=1),
    ]:
        env.client.get_messages.return_value = message(media=media)
        with pytest.raises(ToolError, match="исчезающие"):
            await env.call("inspect_document", TARGET)
    env.client.iter_download.assert_not_called()


async def test_write_lock_and_no_automatic_retry(env):
    async with env.tg.sending:
        with pytest.raises(ToolError, match="подтверждение"):
            await env.call("save_draft", {"chat_id": CHAT, "text": "draft"})
    env.confirm.assert_not_called()
    env.client.send_message.side_effect = ValueError("private")
    with pytest.raises(ToolError, match="не повторяйте") as caught:
        await env.call("reply_to_message", {**TARGET, "text": "reply"})
    assert "private" not in str(caught.value)
    env.confirm.assert_awaited_once()
    env.client.send_message.assert_awaited_once()


async def test_unpermitted_reads_fail_without_network(env):
    for tool in [
        "get_chat",
        "list_messages",
        "get_pinned_messages",
        "get_post_comments",
        "get_message_link",
        "list_topics",
        "open_photo",
        "inspect_document",
        "get_drafts",
    ]:
        with pytest.raises(ToolError, match="Чат не разрешён"):
            await env.call(tool, {"chat_id": 777000, "message_id": 5})
    env.client.assert_not_called()
    env.client.get_entity.assert_not_called()
    env.client.get_messages.assert_not_called()


async def test_document_upload_uses_basename_only(env):
    env.picker.return_value = (Path("/private/secret-dir/doc.pdf"), b"sample")
    env.client.upload_file.return_value = types.InputFile(7, 1, "doc.pdf", "")
    await env.call("send_file", {"chat_id": CHAT})
    env.client.upload_file.assert_awaited_once_with(b"sample", file_name="doc.pdf")
    item = env.client.send_file.await_args.args[1]
    assert isinstance(item, types.InputMediaUploadedDocument) and item.force_file
    assert item.attributes[0].file_name == "doc.pdf"
    assert b"secret-dir" not in bytes(item)


async def test_schedule_rechecks_time_after_approval(env, monkeypatch):
    from tg_mcp import actions

    clock = Mock()
    clock.now.side_effect = [NOW, NOW + timedelta(seconds=50)]
    monkeypatch.setattr(actions, "datetime", clock)
    with pytest.raises(ToolError, match="30 секунд"):
        await env.call(
            "send_scheduled_message",
            {
                "chat_id": CHAT,
                "text": "later",
                "schedule_at": (NOW + timedelta(minutes=1)).isoformat(),
            },
        )
    env.confirm.assert_awaited_once()
    assert_no_changes(env.client)
