"""Each write prepares one immutable operation before the native confirmation."""

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from functools import wraps

from telethon import functions, types

from . import access, approval, media
from .access import Refused, label


@dataclass(frozen=True)
class Change:
    text: str
    execute: Callable[[], Awaitable]
    action: str | None = None
    status: str = "sent"


def confirmed(prepare):
    @wraps(prepare)
    async def run(tg, chat_id, *args):
        grant = tg.grant(chat_id)
        if not grant.send:
            raise Refused("Отправка в этот чат отключена.")
        if tg.sending.locked():
            raise Refused("Уже ожидается подтверждение.")
        async with tg.sending:
            entity = await tg.entity(grant)
            change = await prepare(tg, grant, *args)
            if change is None:
                return {"status": "cancelled"}
            options = {"action": change.action} if change.action else {}
            access.require_current(tg.profile)
            if not await approval.confirm(
                tg.profile.owner, chat_id, label(entity), change.text, **options
            ):
                return {"status": "cancelled"}
            access.require_current(tg.profile)
            try:
                result = await change.execute()
                if result is None or result is False:
                    raise ValueError("Missing Telegram acknowledgement")
                response = {"status": change.status}
                if change.status in {"sent", "edited", "scheduled"}:
                    response["message_id"] = result.id
                return response
            except Refused:
                raise
            except Exception:  # noqa: BLE001 - never expose library details or retry a write
                raise Refused(
                    "Статус действия неизвестен. Проверьте Telegram, не повторяйте автоматически."
                ) from None

    return run


def plain(text):
    if (
        not text.strip()
        or len(text) > 500
        or text.count("\n") > 9
        or any(not c.isprintable() and c != "\n" for c in text)
    ):
        raise Refused("Допустим обычный текст до 500 символов и 10 строк без скрытых знаков.")
    return text


def _send(tg, grant, text, **options):
    return tg.client.send_message(
        grant.peer(), text, parse_mode=None, link_preview=False, **options
    )


@confirmed
async def send(tg, grant, text):
    return Change(plain(text), lambda: _send(tg, grant, text))


@confirmed
async def reply(tg, grant, message_id, text):
    await tg.message(grant.chat_id, message_id)
    return Change(
        plain(text),
        lambda: _send(tg, grant, text, reply_to=message_id),
        f"Ответить на сообщение ID {message_id}?",
    )


@confirmed
async def save_draft(tg, grant, text):
    request = functions.messages.SaveDraftRequest(
        peer=grant.peer(), message=plain(text), no_webpage=True
    )
    return Change(
        text,
        lambda: tg.client(request),
        "Сохранить черновик в Telegram? Существующий черновик будет заменён.",
        "saved",
    )


@confirmed
async def edit(tg, grant, message_id, text):
    msg = await tg.message(grant.chat_id, message_id)
    if not msg.out or msg.sender_id != tg.profile.owner or getattr(msg, "fwd_from", None):
        raise Refused("Можно изменить только собственное сообщение.")
    if getattr(msg, "media", None) and not isinstance(
        msg.media,
        (types.MessageMediaPhoto, types.MessageMediaDocument, types.MessageMediaWebPage),
    ):
        raise Refused("Нельзя редактировать этот тип сообщения.")
    return Change(
        plain(text),
        lambda: tg.client.edit_message(
            grant.peer(), message_id, text, parse_mode=None, link_preview=False
        ),
        f"Заменить текст или подпись сообщения ID {message_id} на следующий текст?",
        "edited",
    )


@confirmed
async def reaction(tg, grant, message_id, emoji):
    # Only ordinary emoji. Never send a paid or custom reaction.
    if emoji not in REACTIONS:
        raise Refused("Выберите одну стандартную реакцию Telegram.")
    await tg.message(grant.chat_id, message_id)
    request = functions.messages.SendReactionRequest(
        peer=grant.peer(), msg_id=message_id, reaction=[types.ReactionEmoji(emoji)]
    )
    return Change(
        emoji,
        lambda: tg.client(request),
        f"Установить реакцию на сообщение ID {message_id} вместо прежних реакций?",
        "reacted",
    )


REACTIONS = frozenset(
    "👍 👎 ❤ ❤️ 🔥 🥰 👏 😁 🤔 🤯 😱 🤬 😢 🎉 🤩 🤮 💩 🙏 👌 🕊 🤡 🥱 🥴 😍 🐳 ❤‍🔥 "  # noqa: SIM905
    "🌚 🌭 💯 🤣 ⚡ 🍌 🏆 💔 🤨 😐 🍓 🍾 💋 🖕 😈 😴 😭 🤓 👻 👨‍💻 👀 🎃 🙈 😇 😨 "
    "🤝 ✍ 🤗 🫡 🎅 🎄 ☃ 💅 🤪 🗿 🆒 💘 🙉 🦄 😘 💊 🙊 😎 👾 🤷‍♂ 🤷 🤷‍♀ 😡".split()
)


def _check_time(when):
    if (
        when.tzinfo is None
        or when <= datetime.now(UTC) + timedelta(seconds=30)
        or when.year >= 2038
    ):
        raise Refused("Укажите время с часовым поясом минимум на 30 секунд позже текущего.")


@confirmed
async def schedule(tg, grant, when, text):
    when = when.replace(microsecond=0)
    _check_time(when)

    async def execute():
        # Telegram can send a near-expired schedule immediately.
        _check_time(when)
        return await _send(tg, grant, text, schedule=when)

    return Change(
        plain(text),
        execute,
        f"Запланировать отправку на {when.isoformat()}? Telegram отправит её без нового подтверждения.",
        "scheduled",
    )


async def _forward_text(tg, source, message_id):
    await tg.allow_copy(source)
    message = await tg.message(source.chat_id, message_id)
    media.check_protection(message)
    if any(
        getattr(message, key, None)
        for key in ("media", "entities", "reply_markup", "rich_message", "action", "via_bot_id")
    ):
        raise Refused("Пересылка доступна только для обычного текста без вложений и разметки.")
    return plain(message.raw_text or "")


@confirmed
async def forward(tg, grant, from_chat_id, message_id):
    source = tg.grant(from_chat_id)
    text = await _forward_text(tg, source, message_id)

    async def execute():
        if await _forward_text(tg, source, message_id) != text:
            raise Refused("Сообщение изменилось. Пересылка отменена.")
        access.require_current(tg.profile)
        # ForwardMessages takes only an ID. A concurrent edit could otherwise
        # replace the text after the last check. Send only the approved snapshot.
        return await _send(tg, grant, text)

    return Change(
        text,
        execute,
        f"Переслать копию текста сообщения ID {message_id} из чата ID {from_chat_id}? "
        "Текст будет отправлен от вашего имени без отметки о пересылке.",
    )


@confirmed
async def send_file(tg, grant, caption, as_photo):
    if caption:
        plain(caption)
    selection = await approval.choose_file()
    if selection is None:
        return None
    path, data = selection
    if as_photo and path.suffix.lower() not in {".jpg", ".jpeg", ".png"}:
        raise Refused("Для отправки как фото выберите JPEG или PNG.")

    async def execute():
        uploaded = await tg.client.upload_file(data, file_name=path.name)
        access.require_current(tg.profile)
        if as_photo:
            item = types.InputMediaUploadedPhoto(uploaded)
        else:
            item = types.InputMediaUploadedDocument(
                file=uploaded,
                mime_type="application/octet-stream",
                attributes=[types.DocumentAttributeFilename(path.name)],
                force_file=True,
            )
        return await tg.client.send_file(grant.peer(), item, caption=caption, parse_mode=None)

    mode = "фото" if as_photo else "документ"
    return Change(
        caption, execute, f"Отправить как {mode} ({len(data)} байт)?\n{path}\nПодпись:"
    )
