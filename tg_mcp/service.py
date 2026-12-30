import asyncio
from datetime import UTC, date, datetime, timedelta

from telethon import functions, types, utils

from . import access, actions, media
from .access import Refused, label


def record(message):
    reply = getattr(message, "reply_to", None)
    topic_id = None
    if getattr(reply, "forum_topic", False):
        topic_id = reply.reply_to_top_id or reply.reply_to_msg_id
    kind = next(
        (
            k
            for k in ("voice", "video_note", "video", "audio", "photo", "document")
            if getattr(message, k, None)
        ),
        None,
    )
    return {
        "id": message.id,
        "date": message.date.isoformat(),
        "sender_id": message.sender_id,
        "outgoing": bool(message.out),
        "text": (message.raw_text or "")[:4096],
        "media": kind,
        "reply_to_id": getattr(reply, "reply_to_msg_id", None),
        "topic_id": topic_id,
    }


class Telegram:
    def __init__(self, client, profile: access.Profile):
        self.client = client
        self.profile = profile
        self.grants = {g.chat_id: g for g in profile.grants if g.chat_id != 777000}
        self.sending = asyncio.Lock()
        self.processing = asyncio.Lock()

    def grant(self, chat_id):
        if chat_id not in self.grants:
            raise Refused("Чат не разрешён.")
        return self.grants[chat_id]

    async def dialogs(self, grants, *, drafts=False):
        if not grants:
            return {}
        peers = [types.InputDialogPeer(g.peer()) for g in grants]
        reply = await self.client(functions.messages.GetPeerDialogsRequest(peers))
        names = {utils.get_peer_id(e): label(e) for e in [*reply.users, *reply.chats]}
        result = {}
        requested = {g.chat_id for g in grants}
        for d in reply.dialogs:
            key = utils.get_peer_id(d.peer)
            if key in self.grants and key in requested:
                if drafts:
                    draft = getattr(d, "draft", None)
                    if isinstance(draft, types.DraftMessage):
                        result[key] = {
                            "chat_id": key,
                            "text": draft.message[:4096],
                            "date": draft.date.isoformat() if draft.date else None,
                            "has_media": bool(draft.media),
                        }
                    continue
                result[key] = {
                    "chat_id": key,
                    "title": names.get(key, ""),
                    "unread": d.unread_count,
                    "read_max": d.read_inbox_max_id,
                    "can_request_send": self.grants[key].send,
                }
        return result

    async def chats(self):
        return list((await self.dialogs(list(self.grants.values()))).values())

    async def drafts(self, chat_id=None):
        grants = [self.grant(chat_id)] if chat_id is not None else list(self.grants.values())
        return list((await self.dialogs(grants, drafts=True)).values())

    async def _full_user(self, peer):
        result = await self.client(
            functions.users.GetFullUserRequest(utils.get_input_user(peer))
        )
        if result.full_user.id != peer.user_id:
            raise Refused("Не совпадает ID собеседника.")
        return result.full_user

    @staticmethod
    def _private_protection(details):
        return bool(details.noforwards_my_enabled or details.noforwards_peer_enabled)

    async def allow_copy(self, grant):
        peer = grant.peer()
        if isinstance(peer, types.InputPeerUser):
            protected = self._private_protection(await self._full_user(peer))
        else:
            entity = await self.entity(grant)
            protected = getattr(entity, "noforwards", True)
        if protected:
            raise Refused("Чат запрещает сохранение и пересылку.")

    async def chat(self, chat_id):
        grant = self.grant(chat_id)
        peer = grant.peer()
        entity = await self.entity(grant)
        if isinstance(peer, types.InputPeerUser):
            kind = "user"
            details = await self._full_user(peer)
            expected = peer.user_id
        elif isinstance(peer, types.InputPeerChannel):
            kind = "supergroup" if entity.megagroup else "channel"
            details = (
                await self.client(
                    functions.channels.GetFullChannelRequest(utils.get_input_channel(peer))
                )
            ).full_chat
            expected = peer.channel_id
        else:
            kind = "group"
            details = (
                await self.client(functions.messages.GetFullChatRequest(peer.chat_id))
            ).full_chat
            expected = peer.chat_id
        if details.id != expected:
            raise Refused("Не совпадает ID чата.")
        return {
            "chat_id": chat_id,
            "title": label(entity),
            "type": kind,
            "username": getattr(entity, "username", None),
            "about": (getattr(details, "about", None) or "")[:4096],
            "participants": getattr(details, "participants_count", None)
            or getattr(entity, "participants_count", None),
            "forum": bool(getattr(entity, "forum", False)),
            "protected": self._private_protection(details)
            if kind == "user"
            else bool(getattr(entity, "noforwards", False)),
            "can_request_send": grant.send,
        }

    async def search_all(self, query, limit):
        # Never call Telegram's account-wide search, even when the allowlist is empty.
        results = []
        for key in self.grants:
            access.require_current(self.profile)
            rows = await self.history(key, limit, query=query)
            results.extend({"chat_id": key, **row} for row in rows)
            results.sort(key=lambda row: row["date"], reverse=True)
            del results[limit:]
        return results

    async def history(
        self,
        chat_id,
        limit,
        before=0,
        query=None,
        unread=False,
        *,
        from_date: date | None = None,
        to_date: date | None = None,
        pinned=False,
        topic_id=None,
        with_cursor=False,
    ):
        grant = self.grant(chat_id)
        if from_date and to_date and from_date > to_date:
            raise Refused("Начальная дата позже конечной.")
        options = {}
        if to_date:
            if to_date >= date(2038, 1, 19):
                raise Refused("Дата выходит за пределы времени Telegram.")
            options["offset_date"] = datetime.combine(
                to_date + timedelta(days=1), datetime.min.time(), UTC
            )
        if pinned:
            options["filter"] = types.InputMessagesFilterPinned()
        if topic_id is not None:
            if not getattr(await self.entity(grant), "forum", False):
                raise Refused("В чате нет тем форума.")
            # Telegram ignores search when reply_to is set.
            if query is not None:
                raise Refused("Выберите поиск по тексту или чтение темы.")
            options["reply_to"] = topic_id
        minimum = 0
        if unread:
            dialog = (await self.dialogs([grant])).get(chat_id)
            if not dialog or not dialog["unread"]:
                return {"messages": [], "next_before_id": None} if with_cursor else []
            minimum = dialog["read_max"]
        if query is not None and not query.strip():
            raise Refused("Введите непустой поисковый запрос.")
        messages = await self.client.get_messages(
            grant.peer(), limit=limit, offset_id=before, min_id=minimum, search=query, **options
        )
        rows = []
        cursor = None
        for m in messages:
            if not m or m.chat_id != chat_id or m.id <= minimum or (before and m.id >= before):
                continue
            cursor = m.id
            if unread and m.out:
                continue
            day = m.date.astimezone(UTC).date()
            if (from_date and day < from_date) or (to_date and day > to_date):
                continue
            rows.append(record(m))
        if with_cursor:
            # Advance past outgoing messages even when no incoming rows remain on this page.
            return {
                "messages": rows,
                "next_before_id": cursor if len(messages) == limit else None,
            }
        return rows

    async def topics(self, chat_id, limit, offset_topic=0, offset_id=0, offset_date=None):
        grant = self.grant(chat_id)
        if not getattr(await self.entity(grant), "forum", False):
            raise Refused("В чате нет тем форума.")
        page = await self.client(
            functions.messages.GetForumTopicsRequest(
                peer=grant.peer(),
                offset_date=offset_date,
                offset_id=offset_id,
                offset_topic=offset_topic,
                limit=limit,
            )
        )
        rows = []
        for topic in page.topics:
            if (
                not isinstance(topic, types.ForumTopic)
                or utils.get_peer_id(topic.peer) != chat_id
            ):
                continue
            rows.append(
                {
                    "id": topic.id,
                    "title": topic.title[:256],
                    "unread": topic.unread_count,
                    "closed": bool(topic.closed),
                    "top_message": topic.top_message,
                }
            )
        cursor = None
        if rows and len(page.topics) >= limit:
            last = rows[-1]
            stamp = next(
                (
                    m.date
                    for m in page.messages
                    if m.id == last["top_message"] and m.chat_id == chat_id
                ),
                None,
            )
            cursor = {
                "offset_topic": last["id"],
                "offset_id": last["top_message"],
                "offset_date": stamp.isoformat() if stamp else None,
            }
        return {"topics": rows, "next": cursor}

    async def comments(self, chat_id, message_id, limit, before):
        grant = self.grant(chat_id)
        if not isinstance(grant.peer(), types.InputPeerChannel):
            raise Refused("Нужен пост канала.")
        post = await self.message(chat_id, message_id)
        replies = getattr(post, "replies", None)
        if not replies or not replies.comments or not replies.channel_id:
            return []
        discussion = utils.get_peer_id(types.PeerChannel(replies.channel_id))
        if discussion not in self.grants:
            raise Refused("Добавьте группу обсуждения в разрешённые чаты.")
        messages = await self.client.get_messages(
            grant.peer(), reply_to=message_id, limit=limit, offset_id=before
        )
        return [
            {"chat_id": discussion, **record(m)}
            for m in messages
            if m and m.chat_id == discussion and (not before or m.id < before)
        ]

    async def link(self, chat_id, message_id):
        peer = self.grant(chat_id).peer()
        if not isinstance(peer, types.InputPeerChannel):
            raise Refused("Ссылки доступны только для каналов и супергрупп.")
        await self.message(chat_id, message_id)
        response = await self.client(
            functions.channels.ExportMessageLinkRequest(
                channel=utils.get_input_channel(peer), id=message_id
            )
        )
        return {"link": response.link}

    async def message(self, chat_id, message_id):
        peer = self.grant(chat_id).peer()
        msg = await self.client.get_messages(peer, ids=message_id)
        # Non-channel message IDs alone do not prove chat membership.
        if not msg or msg.id != message_id or msg.chat_id != chat_id:
            raise Refused("Сообщение не найдено в выбранном чате.")
        return msg

    async def context(self, chat_id, message_id, radius):
        anchor = await self.message(chat_id, message_id)
        others = await self.client.get_messages(
            self.grant(chat_id).peer(),
            offset_id=anchor.id,
            add_offset=-radius - 1,
            limit=radius * 2 + 1,
        )
        matched = {m.id: m for m in others if m and m.chat_id == chat_id}
        matched[anchor.id] = anchor
        ids = sorted(matched)
        pos = ids.index(anchor.id)
        return [record(matched[i]) for i in ids[max(0, pos - radius) : pos + radius + 1]]

    async def entity(self, grant):
        entity = await self.client.get_entity(grant.peer())
        if utils.get_peer_id(entity) != grant.chat_id:
            raise Refused("Не совпадает ID чата.")
        return entity

    async def inspect(self, chat_id, message_id, count=None, *, kind=None, page=1, offset=0):
        grant = self.grant(chat_id)
        if self.processing.locked():
            raise Refused("Дождитесь обработки предыдущего вложения.")
        async with self.processing:
            await self.allow_copy(grant)
            msg = await self.message(chat_id, message_id)
            if kind:
                result = await media.inspect_file(self.client, msg, kind, page, offset)
            else:
                data = await media.download(self.client, msg, count is not None)
                result = await media.process(data, count)
            await self.allow_copy(grant)
            return result

    async def send(self, chat_id, text):
        return await actions.send(self, chat_id, text)
