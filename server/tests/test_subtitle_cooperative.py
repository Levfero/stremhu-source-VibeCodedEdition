"""A folyamból dolgozó ASS → VTT konverzió azonos az egyben futóval, és nem tartja fel az event loopot."""

import asyncio

import pytest

from app.modules.stream.utils import subtitles
from app.modules.stream.utils.subtitles import (
    SubtitleTooLargeError,
    ass_chunks_to_vtt,
    ass_to_vtt,
    decode_subtitle_text,
)

HEADER = "[Script Info]\nTitle: x\n\n[V4+ Styles]\nStyle: Default,Arial\n\n[Events]\nFormat: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n"
NO_LIMIT = 10**9


def ass(newline: str) -> str:
    lines = []
    for i in range(300):
        text = f"{{\\i1}}Sor {i}, árvíztűrő\\Nmásodik{{\\i0}}" if i % 3 else f"{{\\p1}}m 0 0 l {i} 0{{\\p0}}"
        lines.append(f"Dialogue: 0,0:00:{i % 60:02d}.{i % 100:02d},0:01:00.00,Default,,0,0,0,,{text}")
        if i == 150:
            lines.append("[Fonts]")
            lines.append("Dialogue: 0,0:00:01.00,0:00:02.00,Default,,0,0,0,,outside events")
            lines.append("[Events]")
    return HEADER.replace("\n", newline) + newline.join(lines) + newline


def chunked(raw: bytes, size: int, opened: list[int] | None = None):
    async def open_chunks():
        if opened is not None:
            opened.append(1)
        for start in range(0, len(raw), size):
            yield raw[start : start + size]

    return open_chunks


@pytest.mark.anyio
@pytest.mark.parametrize("newline", ["\n", "\r\n", "\r", "\u2028"])
@pytest.mark.parametrize("chunk_size", [1, 7, 64, 4096, 1024 * 1024])
async def test_streamed_conversion_is_identical_to_sync(newline, chunk_size):
    content = ass(newline)
    result = await ass_chunks_to_vtt(chunked(content.encode(), chunk_size), NO_LIMIT)
    assert result == (ass_to_vtt(content), True)


@pytest.mark.anyio
@pytest.mark.parametrize(("raw", "has_content"), [(b"", False), (b" \n ", False), (b"x", True)])
async def test_source_without_cues(raw, has_content):
    assert await ass_chunks_to_vtt(chunked(raw, 1), NO_LIMIT) == ("WEBVTT\n", has_content)


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("raw", "passes"),
    [
        (("\ufeff" + ass("\n")).encode(), 1),
        (ass("\n").encode("cp1250"), 2),
        (ass("\n").encode() + b"\xff", 2),  # csak a legvégén hibás UTF-8
        (ass("\n").encode() + "ő".encode()[:-1], 2),  # félbevágott karakter a végén
    ],
)
async def test_streamed_decoding_follows_the_sync_rule(monkeypatch, raw, passes):
    monkeypatch.setattr(subtitles, "_BYTES_PER_SLICE", 3)
    opened: list[int] = []
    result, _ = await ass_chunks_to_vtt(chunked(raw, 1000, opened), NO_LIMIT)
    assert result == ass_to_vtt(decode_subtitle_text(raw))
    assert len(opened) == passes


@pytest.mark.anyio
async def test_event_loop_runs_between_conversion_slices(monkeypatch):
    monkeypatch.setattr(subtitles, "_BYTES_PER_SLICE", 1024)
    raw = ass("\n").encode()
    beats = 0

    async def heartbeat():
        nonlocal beats
        while True:
            beats += 1
            await asyncio.sleep(0)

    task = asyncio.create_task(heartbeat())
    await asyncio.sleep(0)
    before = beats
    await ass_chunks_to_vtt(chunked(raw, len(raw)), NO_LIMIT)
    during = beats - before
    task.cancel()
    # Szeletenként legalább egy ütem: a konverzió egészére nem állt meg az event loop.
    assert during >= len(raw) // 1024


@pytest.mark.anyio
@pytest.mark.parametrize("raw", [ass("\n").encode(), b"[Events]\n" + b"x" * 5000])
async def test_kept_text_is_bounded(raw):
    with pytest.raises(SubtitleTooLargeError):
        await ass_chunks_to_vtt(chunked(raw, 100), 1000)


def test_layers_and_frames_of_the_same_sign_become_one_cue():
    def line(start: str, end: str, text: str) -> str:
        return f"Dialogue: 0,0:00:{start},0:00:{end},Sign,,0,0,0,,{{\\pos({start},1)}}{text}"

    vtt = ass_to_vtt(
        "\n".join(
            [
                "[Events]",
                line("01.00", "01.04", "Iskola"),
                line("01.00", "01.04", "Iskola"),  # másik réteg
                line("01.04", "01.08", "Iskola"),  # következő képkocka
                line("01.02", "01.06", "Szia"),  # közben más felirat
                line("01.08", "01.12", "Iskola"),
                line("05.00", "06.00", "Iskola"),  # később újra megjelenik
            ]
        )
    )
    assert vtt == (
        "WEBVTT\n\n00:00:01.000 --> 00:00:01.120\nIskola\n"
        "\n00:00:01.020 --> 00:00:01.060\nSzia\n"
        "\n00:00:05.000 --> 00:00:06.000\nIskola\n"
    )
