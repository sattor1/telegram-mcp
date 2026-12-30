"""Isolated media worker. Input is always bytes on stdin, never a path or URL."""

import base64
import io
import json
import sys

import av
import numpy as np

MAX_SECONDS = 600


def audio(container):
    if not container.streams.audio:
        raise ValueError("No audio stream")
    resampler = av.AudioResampler(format="flt", layout="mono", rate=16000)
    samples = []
    total = 0
    for frame in container.decode(audio=0):
        for block in resampler.resample(frame):
            total += block.samples
            if total > MAX_SECONDS * 16000:
                raise ValueError("Audio too long")
            samples.append(block.to_ndarray().reshape(-1))
    for block in resampler.resample(None):
        samples.append(block.to_ndarray().reshape(-1))
    return np.concatenate(samples)


def frames(container, count):
    stream = container.streams.video[0]
    if not 0 < stream.width * stream.height <= 4096 * 2304:
        raise ValueError("Video dimensions")
    duration = float(
        stream.duration * stream.time_base
        if stream.duration
        else (container.duration or 0) / av.time_base
    )
    if duration <= 0:
        raise ValueError("Missing video duration")
    start = stream.start_time or 0
    pictures = []
    for i in range(count):
        target = start + int((duration * (i + 0.5) / count) / stream.time_base)
        container.seek(target, stream=stream, backward=True)
        selected = None
        for frame in container.decode(stream):
            if frame.pts is not None:
                selected = frame
                if frame.pts >= target:
                    break
        if selected is None:
            continue
        scale = min(1, 768 / max(selected.width, selected.height))
        img = selected.reformat(
            width=max(1, int(selected.width * scale)),
            height=max(1, int(selected.height * scale)),
            format="rgb24",
        ).to_image()
        if selected.rotation:
            img = img.rotate(selected.rotation, expand=True)
        output = io.BytesIO()
        img.save(output, "JPEG", quality=82)
        pictures.append(
            {
                "seconds": round(float((selected.pts - start) * stream.time_base), 2),
                "jpeg": base64.b64encode(output.getvalue()).decode("ascii"),
            }
        )
    if not pictures:
        raise ValueError("No video frames")
    return {"duration": round(duration, 2), "frames": pictures}


def photo(source):
    from PIL import Image, ImageOps

    with Image.open(source, formats=["JPEG", "PNG", "WEBP"]) as image:
        if image.width * image.height > 25_000_000 or getattr(image, "is_animated", False):
            raise ValueError("Unsupported image dimensions or animation")
        image.thumbnail((2048, 2048))
        image = ImageOps.exif_transpose(image).convert("RGB")
        out = io.BytesIO()
        image.save(out, "JPEG", quality=90)
        return {"jpeg": base64.b64encode(out.getvalue()).decode("ascii")}


def document(source, mode, page, offset):
    if mode == "pdf":
        from pypdf import PdfReader

        reader = PdfReader(source)
        if reader.is_encrypted or not 1 <= page <= len(reader.pages):
            raise ValueError("Invalid PDF page")
        pages = len(reader.pages)
        text = reader.pages[page - 1].extract_text()
    else:
        data = source.read()
        encoding = "utf-16" if data.startswith((b"\xff\xfe", b"\xfe\xff")) else "utf-8-sig"
        text = data.decode(encoding)
        if "\x00" in text:
            raise ValueError("Binary data")
        pages = 1
    end = offset + 24000
    return {
        "text": text[offset:end],
        "page": page,
        "pages": pages,
        "next_offset": end if len(text) > end else None,
    }


def decode(source, mode, option, offset="0"):
    if mode == "photo":
        return photo(source)
    if mode in {"pdf", "text"}:
        return document(source, mode, int(option), int(offset))
    with av.open(
        source,
        options={
            "format_whitelist": "ogg,mov,mp4,m4a,3gp,3g2,mj2,matroska,webm,mp3,wav,aac",
            "protocol_whitelist": "pipe",
            "enable_drefs": "0",
        },
    ) as container:
        if mode == "frames":
            return frames(container, int(option))
        pcm = audio(container)
    import mlx_whisper

    result = mlx_whisper.transcribe(
        pcm,
        path_or_hf_repo=option,
        verbose=None,
        condition_on_previous_text=False,
        temperature=0.0,
    )
    return {
        "text": result["text"].strip()[:24000],
        "language": result["language"],
        "seconds": round(len(pcm) / 16000, 2),
    }


if __name__ == "__main__":
    print(json.dumps(decode(io.BytesIO(sys.stdin.buffer.read()), *sys.argv[1:])))
