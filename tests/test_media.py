import io
from types import SimpleNamespace as NS
from unittest.mock import Mock

import av
import numpy as np
import pytest

from tg_mcp import media, worker
from tg_mcp.access import Refused


def video():
    out = io.BytesIO()
    with av.open(out, "w", format="mp4") as container:
        stream = container.add_stream("mpeg4", rate=10)
        stream.width = 160
        stream.height = 90
        for i in range(30):
            frame = av.VideoFrame.from_ndarray(
                np.full((90, 160, 3), i * 8, dtype=np.uint8), format="rgb24"
            )
            container.mux(stream.encode(frame))
        container.mux(stream.encode())
    return out.getvalue()


async def test_video_worker():
    data = await media.process(video(), 3)
    assert data["duration"] == 3
    assert [x["seconds"] for x in data["frames"]] == [0.5, 1.5, 2.5]
    assert len({x["jpeg"] for x in data["frames"]}) == 3


async def test_invalid_media():
    with pytest.raises(Refused):
        await media.process(b"invalid", 2)


def test_voice_opus():
    data = io.BytesIO()
    with av.open(data, "w", format="ogg") as out:
        stream = out.add_stream("libopus", rate=48000)
        stream.layout = "mono"
        frame = av.AudioFrame.from_ndarray(
            np.zeros((1, 48000), dtype=np.int16), format="s16", layout="mono"
        )
        frame.sample_rate = 48000
        out.mux(stream.encode(frame))
        out.mux(stream.encode())
    data.seek(0)
    with av.open(data) as container:
        assert len(worker.audio(container)) == 16000


@pytest.mark.parametrize(
    "size,ttl,protected", [(media.MAX_BYTES + 1, None, False), (10, 5, False), (10, None, True)]
)
async def test_download_policy(size, ttl, protected):
    client = Mock()
    item = NS(
        media=NS(ttl_seconds=ttl), noforwards=protected, document=NS(size=size), video=True
    )
    with pytest.raises(Refused):
        await media.download(client, item, True)
    client.iter_download.assert_not_called()


async def test_download_checks_complete_size():
    from contextlib import asynccontextmanager

    async def stream():
        yield b"ab"
        yield b"cd"

    @asynccontextmanager
    async def download(_):
        yield stream()

    client = NS(iter_download=download)
    message = NS(media=NS(), document=NS(size=4), video=False, video_note=True)
    assert await media.download(client, message, True) == b"abcd"
    for size in (3, 5):
        message.document.size = size
        with pytest.raises(Refused):
            await media.download(client, message, True)


async def test_pdf_worker_extracts_one_page_and_rejects_invalid_pages():
    from pypdf import PdfWriter
    from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject

    writer = PdfWriter()
    writer.add_blank_page(width=200, height=100)
    page = writer.add_blank_page(width=200, height=100)
    font = DictionaryObject(
        {
            NameObject("/Type"): NameObject("/Font"),
            NameObject("/Subtype"): NameObject("/Type1"),
            NameObject("/BaseFont"): NameObject("/Helvetica"),
        }
    )
    page[NameObject("/Resources")] = DictionaryObject(
        {NameObject("/Font"): DictionaryObject({NameObject("/F1"): font})}
    )
    stream = DecodedStreamObject()
    stream.set_data(b"BT /F1 12 Tf 10 50 Td (PDF sample) Tj ET")
    page[NameObject("/Contents")] = stream
    data = io.BytesIO()
    writer.write(data)
    result = await media._worker(data.getvalue(), "pdf", "2", "0")
    assert result == {"page": 2, "pages": 2, "text": "PDF sample", "next_offset": None}
    with pytest.raises(Refused):
        await media._worker(data.getvalue(), "pdf", "3", "0")


async def test_text_worker_and_malformed_attachments():
    text = "я" * 24_000 + "tail"
    part = await media._worker(text.encode("utf-16"), "text", "1", "0")
    assert part["next_offset"] == 24_000 and len(part["text"]) == 24_000
    tail = await media._worker(text.encode(), "text", "1", "24000")
    assert tail["text"] == "tail" and tail["next_offset"] is None
    for kind in ["photo", "pdf", "text"]:
        with pytest.raises(Refused):
            await media._worker(b"\0invalid", kind, "1", "0")
