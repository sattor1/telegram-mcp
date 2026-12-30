"""Download weights only through an explicit CLI command, never from an MCP tool."""

import hashlib
import os
from pathlib import Path

REPO = "mlx-community/whisper-large-v3-turbo"
REVISION = "a4aaeec0636e6fef84abdcbe3544cb2bf7e9f6fb"
WEIGHTS = "weights.safetensors"
SHA256 = "951ed3fc1203e6a62467abb2144a96ce7eafca8fa77e3704fdb8635ff3e7f8a6"
CONFIG_SHA256 = "b34fc29e4e11e0a25e812775dd67f4dd16fc2c8eb43d28ae25ff7d660ecb6379"
DIRECTORY = Path.home() / "Library/Caches/personal-telegram-mcp" / REVISION


def install() -> None:
    os.environ["HF_HUB_DISABLE_TELEMETRY"] = "1"
    os.environ["HF_HUB_DISABLE_XET"] = "1"
    from huggingface_hub import snapshot_download

    (DIRECTORY / ".verified").unlink(missing_ok=True)
    snapshot_download(
        REPO,
        revision=REVISION,
        allow_patterns=["config.json", WEIGHTS],
        local_dir=DIRECTORY,
        token=False,
    )
    for name, digest in ((WEIGHTS, SHA256), ("config.json", CONFIG_SHA256)):
        with (DIRECTORY / name).open("rb") as file:
            if hashlib.file_digest(file, "sha256").hexdigest() != digest:
                raise RuntimeError("Whisper checksum mismatch")
    (DIRECTORY / ".verified").touch()
    print("MLX Whisper Large v3 Turbo готова к локальной работе.")


def model_path() -> str:
    if not all((DIRECTORY / name).is_file() for name in (WEIGHTS, "config.json", ".verified")):
        raise FileNotFoundError("Run setup-model first")
    return str(DIRECTORY)
