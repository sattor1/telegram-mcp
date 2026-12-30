import argparse
import asyncio
import logging
import os
import sys

from . import access


def main():
    os.umask(0o077)
    parser = argparse.ArgumentParser(prog="python -m tg_mcp")
    parser.add_argument("command", choices=["serve", "setup", "setup-model", "logout"])
    command = parser.parse_args().command
    logging.disable(logging.CRITICAL)
    try:
        if command == "serve":
            from .server import create_server

            create_server().run(transport="stdio")
        elif command == "setup-model":
            from .model import install

            install()
        else:
            asyncio.run(access.setup() if command == "setup" else access.logout())
    except access.Refused as exc:
        sys.exit(str(exc))
    except (KeyboardInterrupt, EOFError):
        sys.exit("Отменено.")
    except Exception as exc:  # noqa: BLE001 - never print login or keychain details
        sys.exit(
            f"Ошибка {type(exc).__name__}. Проверьте доступ к Keychain, сеть и параметры команды."
        )


if __name__ == "__main__":
    main()
