import asyncio
import json
import sys
from pathlib import Path

from telethon import types

from .access import Refused
from .model import model_path

MAX_BYTES = 100 * 1024 * 1024
TEXT_EXTENSIONS = {
    ".txt",
    ".md",
    ".csv",
    ".tsv",
    ".json",
    ".jsonl",
    ".log",
    ".xml",
    ".yaml",
    ".yml",
}


def check_protection(message):
    if (
        getattr(message, "noforwards", False)
        or getattr(message, "ttl_period", None)
        or getattr(getattr(message, "media", None), "ttl_seconds", None)
    ):
        raise Refused("Защищённые и исчезающие вложения недоступны.")


async def _read(client, message, size, maximum=MAX_BYTES):
    if not size or not 0 < size <= maximum:
        raise Refused(f"Размер неизвестен или превышает {maximum // 1024**2} МиБ.")
    data = bytearray()
    async with client.iter_download(message) as parts:
        async for part in parts:
            if len(data) + len(part) > size:
                raise Refused("Размер вложения не совпадает.")
            data.extend(part)
    if len(data) != size:
        raise Refused("Неполная загрузка вложения.")
    return data


async def download(client, message, video_only):
    check_protection(message)
    if not (
        message.video
        or message.video_note
        or (not video_only and (message.voice or message.audio))
    ):
        raise Refused("Вложение неподходящего типа.")
    return await _read(client, message, message.document.size)


async def inspect_file(client, message, kind, page, offset):
    check_protection(message)
    if (
        not isinstance(message.media, (types.MessageMediaPhoto, types.MessageMediaDocument))
        or not message.file
    ):
        raise Refused("Нужна фотография или документ.")
    file = message.file
    mime = (file.mime_type or "").lower()
    suffix = Path(file.name or "").suffix.lower()
    if mime in {"image/jpeg", "image/png", "image/webp"}:
        mode = "photo"
    elif kind == "photo":
        raise Refused("Нужна фотография JPEG, PNG или WebP.")
    elif mime == "application/pdf" or suffix == ".pdf":
        mode = "pdf"
    elif mime.startswith("text/") or mime == "application/json" or suffix in TEXT_EXTENSIONS:
        mode = "text"
    else:
        raise Refused("Поддерживаются изображения, PDF и текстовые файлы.")
    if mode != "pdf" and page != 1:
        raise Refused("Номер страницы доступен только для PDF.")
    if mode == "photo" and offset:
        raise Refused("Для фото нельзя указать смещение текста.")
    data = await _read(client, message, file.size, 20 * 1024**2)
    return await _worker(data, mode, str(page), str(offset))


async def process(data, count=None):
    try:
        args = ("frames", str(count)) if count else ("speech", model_path())
    except FileNotFoundError:
        raise Refused("Установите модель командой setup-model.") from None
    return await _worker(data, *args)


async def _worker(data, mode, *options):
    proc = await asyncio.create_subprocess_exec(
        sys.executable,
        "-I",
        str(Path(__file__).with_name("worker.py")),
        mode,
        *options,
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL,
        env={"HF_HUB_OFFLINE": "1", "HF_HUB_DISABLE_TELEMETRY": "1", "PATH": "/usr/bin:/bin"},
    )
    try:
        async with asyncio.timeout({"speech": 300, "frames": 90}.get(mode, 30)):
            out, _ = await proc.communicate(data)
    except TimeoutError:
        raise Refused("Превышено время обработки вложения.") from None
    finally:
        if proc.returncode is None:
            proc.kill()
            await proc.wait()
    if proc.returncode:
        if mode in {"photo", "pdf", "text"}:
            raise Refused(
                "Не удалось прочитать файл. Проверьте формат, кодировку и номер страницы."
            )
        raise Refused(
            "Не удалось декодировать медиа. Проверьте формат, наличие дорожки и лимит речи 10 минут."
        )
    return json.loads(out)
