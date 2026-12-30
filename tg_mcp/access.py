"""Only the interactive setup process writes the account and peer grants."""

import json
import sys
from dataclasses import asdict, dataclass
from getpass import getpass

from keyring.backends.macOS import Keyring
from telethon import TelegramClient, types, utils
from telethon.sessions import StringSession

SERVICE = "personal-telegram-mcp"
ACCOUNT = "telegram"
MAX_CHATS = 50


class Refused(Exception):
    """An error safe to show to the MCP client."""


def label(entity) -> str:
    text = utils.get_display_name(entity) or "Без названия"
    return "".join(c for c in text if c.isprintable())[:96]


@dataclass(frozen=True)
class Grant:
    chat_id: int
    access_hash: int | None
    send: bool = False

    def peer(self):
        ident, kind = utils.resolve_id(self.chat_id)
        if kind is types.PeerChat:
            return types.InputPeerChat(ident)
        if self.access_hash is None:
            raise Refused("Повторите настройку доступа к чату.")
        if kind is types.PeerChannel:
            return types.InputPeerChannel(ident, self.access_hash)
        return types.InputPeerUser(ident, self.access_hash)


@dataclass(frozen=True)
class Profile:
    api_id: int
    api_hash: str
    session: str
    owner: int
    grants: list[Grant]


def require_current(profile: Profile):
    if load() != profile:
        raise Refused("Доступ изменился. Перезапустите MCP-клиент.")


def load() -> Profile | None:
    raw = Keyring().get_password(SERVICE, ACCOUNT)
    if not raw:
        return None
    data = json.loads(raw)
    data["grants"] = [Grant(**g) for g in data["grants"]]
    return Profile(**data)


def new_client(api_id, api_hash, session=""):
    return TelegramClient(
        StringSession(session),
        api_id,
        api_hash,
        device_model="Personal Telegram MCP",
        receive_updates=False,
        flood_sleep_threshold=0,
        request_retries=1,
        connection_retries=1,
    )


async def connect(profile: Profile):
    client = new_client(profile.api_id, profile.api_hash, profile.session)
    try:
        await client.connect()
        me = await client.get_me()
        if not me or me.id != profile.owner:
            raise Refused(
                "Сессия недействительна. Проверьте устройства Telegram и повторите setup."
            )
        return client
    except BaseException:
        await client.disconnect()
        raise


def choose(prompt, available):
    result = {int(x.strip()) for x in input(prompt).split(",") if x.strip()}
    if not result.issubset(available) or len(result) > MAX_CHATS:
        raise Refused("Выберите до 50 ID из показанного списка.")
    return result


async def permissions(client):
    print("Доступны следующие диалоги. Не включайте чаты с кодами входа.")
    peers = {}
    async for dialog in client.iter_dialogs(ignore_migrated=True):
        if dialog.id == 777000:
            continue
        try:
            peer = utils.get_input_peer(dialog.entity, allow_self=False)
        except TypeError:
            continue
        if isinstance(peer, (types.InputPeerUser, types.InputPeerChannel, types.InputPeerChat)):
            peers[dialog.id] = getattr(peer, "access_hash", None)
            print(f"{dialog.id:>16}  {label(dialog.entity)}")
    read = choose("Чтение — ID через запятую (пусто = запретить всё)\n> ", peers)
    send = choose(
        "Отправка, черновики, реакции и редактирование с подтверждением — "
        "ID из выбранных (Enter = отключить)\n> ",
        read,
    )
    print("Чтение", sorted(read), "\nОтправка", sorted(send))
    if input("Заменить все разрешения? Введите да для сохранения\n> ").strip().lower() != "да":
        raise Refused("Настройка отменена.")
    return [Grant(chat, peers[chat], chat in send) for chat in sorted(read)]


async def setup():
    if not sys.stdin.isatty() or not sys.stdout.isatty():
        raise Refused("Запустите setup в интерактивном терминале.")
    current = load()
    if current:
        api_id, api_hash = current.api_id, current.api_hash
        client = await connect(current)
    else:
        print("Получите свои реквизиты на https://my.telegram.org/apps")
        api_id = int(getpass("API ID: "))
        api_hash = getpass("API hash: ").strip()
        client = new_client(api_id, api_hash)
    saved = False
    try:
        if not current:
            await client.start(
                phone=lambda: getpass("Номер телефона с +: "),
                code_callback=lambda: getpass("Код Telegram: "),
                password=lambda: getpass("Пароль 2FA: "),
            )
        owner = await client.get_me()
        if not owner or owner.bot:
            raise Refused("Нужна личная учётная запись Telegram.")
        grants = await permissions(client)
        profile = Profile(api_id, api_hash, client.session.save(), owner.id, grants)
        Keyring().set_password(SERVICE, ACCOUNT, json.dumps(asdict(profile)))
        saved = True
        print("Сохранено в Keychain. Перезапустите MCP-клиент.")
    finally:
        try:
            if (
                not saved
                and not current
                and client.is_connected()
                and await client.is_user_authorized()
            ):
                await client.log_out()
        finally:
            await client.disconnect()


async def logout():
    if not sys.stdin.isatty():
        raise Refused("Запустите logout в терминале.")
    profile = load()
    if not profile:
        return
    client = new_client(profile.api_id, profile.api_hash, profile.session)
    try:
        await client.connect()
        if await client.get_me() and not await client.log_out():
            raise Refused("Не удалось завершить сессию. Отзовите её в Telegram → Устройства.")
        Keyring().delete_password(SERVICE, ACCOUNT)
        print("Локальные данные удалены из Keychain.")
    finally:
        await client.disconnect()
