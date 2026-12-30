import asyncio
import os
import stat
from pathlib import Path

from .access import Refused
from .media import MAX_BYTES

# All user-controlled content travels on stdin. Never interpolate it into source or argv.
SCRIPT = """
use framework "Foundation"
use scripting additions
set inputBytes to current application's NSFileHandle's fileHandleWithStandardInput()'s readDataToEndOfFile()
set details to (current application's NSString's alloc()'s initWithData:inputBytes encoding:(current application's NSUTF8StringEncoding)) as text
set choice to display dialog details with title "Telegram MCP • Подтверждение" buttons {"Отмена", "Подтвердить"} default button "Отмена" cancel button "Отмена" giving up after 90
if not (gave up of choice) and (button returned of choice is "Подтвердить") then return "APPROVED"
return "DENIED"
"""

PICK_FILE = """
set selectedFile to choose file with prompt "Telegram MCP • Выберите один файл. Перед отправкой проверьте получателя в следующем окне."
return POSIX path of selectedFile
"""


async def _dialog(script, data=b""):
    try:
        proc = await asyncio.create_subprocess_exec(
            "/usr/bin/osascript",
            "-e",
            script,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
        )
    except OSError:
        raise Refused("Системное окно недоступно. Действие отменено.") from None
    try:
        async with asyncio.timeout(95):
            result, _ = await proc.communicate(data)
        return result if proc.returncode == 0 else b""
    except TimeoutError:
        return b""
    finally:
        if proc.returncode is None:
            proc.kill()
            await proc.wait()


async def confirm(
    owner: int, chat_id: int, name: str, text: str, *, action="Отправить этот текст?"
) -> bool:
    details = (
        f"От аккаунта {owner}\nЧат ID {chat_id}\nПолучатель «{name}»\n\n{action}\n\n{text}"
    )
    return (await _dialog(SCRIPT, details.encode())).strip() == b"APPROVED"


def _snapshot(path: Path):
    if not path.is_absolute() or not str(path).isprintable() or len(str(path)) > 512:
        raise Refused("Недопустимое имя файла.")
    # macOS rejects O_NOFOLLOW_ANY combined with O_NOFOLLOW.
    flags = os.O_RDONLY | os.O_NONBLOCK | getattr(os, "O_NOFOLLOW_ANY", os.O_NOFOLLOW)
    with os.fdopen(os.open(path, flags), "rb") as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode) or not 0 < info.st_size <= MAX_BYTES:
            raise Refused("Выберите обычный непустой файл до 100 МиБ.")
        data = stream.read(info.st_size + 1)
        if (
            len(data) != info.st_size
            or os.fstat(stream.fileno()).st_mtime_ns != info.st_mtime_ns
        ):
            raise Refused("Файл изменился во время чтения.")
        return data


async def choose_file():
    result = await _dialog(PICK_FILE)
    if not result:
        return None
    path = Path(result.decode().removesuffix("\n"))
    try:
        return path, await asyncio.to_thread(_snapshot, path)
    except OSError:
        raise Refused("Не удалось прочитать выбранный файл.") from None
