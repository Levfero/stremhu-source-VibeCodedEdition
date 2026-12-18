import asyncio
import codecs
import re
from collections.abc import AsyncGenerator, Callable
from contextlib import aclosing

_STYLE_TAG_REGEX = re.compile(r"\{.*?\}")
# Rajzmód váltása: \p1 és nagyobb bekapcsolja, \p0 kikapcsolja (a \pos és a \pbo nem ilyen)
_DRAWING_MODE_REGEX = re.compile(r"\\p(\d+)")
# Ennyi bájt feldolgozása után a konverzió visszaadja a vezérlést az event loopnak.
_BYTES_PER_SLICE = 32 * 1024


class SubtitleTooLargeError(Exception):
    """A konverzió eredménye vagy egyetlen sora túllépte a memóriában tartható méretet."""


def decode_subtitle_text(raw_bytes: bytes) -> str:
    """Explicit dekódolási szabály: UTF-8 (BOM-mal vagy anélkül), ha érvényes;
    különben Windows-1250 (közép-európai, a magyar feliratok tipikus régi kódolása)."""
    try:
        return raw_bytes.decode("utf-8-sig")
    except UnicodeDecodeError:
        return raw_bytes.decode("cp1250", errors="replace")


def _format_ts(ts: str) -> str:
    p = ts.split(":")
    if len(p) < 3:
        return ts
    h = p[0].zfill(2)
    m = p[1].zfill(2)
    s = p[2]
    if "." in s:
        parts_s = s.split(".", 1)
        sec = parts_s[0].zfill(2)
        ms = parts_s[1].ljust(3, "0")[:3]
        return f"{h}:{m}:{sec}.{ms}"
    return f"{h}:{m}:{s.zfill(2)}.000"


def _strip_tags_and_drawings(text: str) -> str:
    """Törli a stíluscímkéket (pl. {\\pos(100,200)}) és a rajzmódban álló szöveget.

    A rajzmódot a címkeblokkon belül bárhol be lehet kapcsolni (pl. {\\an7\\p1}); ami utána
    áll a következő \\p0-ig, az vektorrajz („m 0 0 l 100 0”), nem felirat.
    """
    parts: list[str] = []
    drawing = False
    position = 0
    for tag in _STYLE_TAG_REGEX.finditer(text):
        if not drawing:
            parts.append(text[position : tag.start()])
        levels = _DRAWING_MODE_REGEX.findall(tag.group())
        if levels:
            drawing = int(levels[-1]) > 0
        position = tag.end()
    if not drawing:
        parts.append(text[position:])
    return "".join(parts)


class _AssToVttConverter:
    """Soronként feldolgozó ASS→VTT állapotgép; a szakaszállapot a hívások között megmarad."""

    def __init__(self) -> None:
        self._cues: list[tuple[str, str, str]] = []
        # Szövegenként az utolsó felirat helye: az érintkező ismétlődések összevonásához.
        self._last_by_text: dict[str, int] = {}
        self._in_events = False
        self.text_size = 0

    def feed(self, lines: list[str]) -> None:
        for line in lines:
            clean_line = line.strip()
            if clean_line.startswith("[") and clean_line.endswith("]"):
                self._in_events = clean_line.lower() == "[events]"
                continue
            if not self._in_events:
                continue
            if clean_line.startswith(("Dialogue:", "dialogue:")):
                parts = clean_line.split(",", 9)
                if len(parts) >= 10:
                    start = parts[1].strip()
                    end = parts[2].strip()

                    text = _strip_tags_and_drawings(parts[9])
                    # Sortörések és nem törő szóközök (\h) normalizálása
                    text = (
                        text.replace(r"\h", " ")
                        .replace(r"\N", "\n")
                        .replace(r"\n", "\n")
                        .strip()
                    )

                    if text:
                        self._add(_format_ts(start), _format_ts(end), text)

    def _add(self, start: str, end: str, text: str) -> None:
        """Felveszi a feliratot; az ugyanolyan szövegű, érintkező vagy átfedő előzőt meghosszabbítja.

        A díszített anime-feliratok ugyanazt a táblát több rétegben és képkockánként külön sorban
        írják le. VTT-ben a díszítés elvész, így ezek csak egymásra halmozott másolatok lennének.
        """
        index = self._last_by_text.get(text)
        if index is not None:
            previous_start, previous_end, _ = self._cues[index]
            if previous_start <= start <= previous_end:
                self._cues[index] = (previous_start, max(previous_end, end), text)
                return
        self._last_by_text[text] = len(self._cues)
        self._cues.append((start, end, text))
        self.text_size += len(text)

    def result(self) -> str:
        return "\n".join(["WEBVTT\n", *(f"{start} --> {end}\n{text}\n" for start, end, text in self._cues)])


def ass_to_vtt(content: str) -> str:
    """Konvertálja a SubStation Alpha (.ass / .ssa) szöveges feliratot WebVTT (.vtt) formátumra."""
    converter = _AssToVttConverter()
    converter.feed(content.splitlines())
    return converter.result()


async def ass_chunks_to_vtt(
    open_chunks: Callable[[], AsyncGenerator[bytes]], max_chars: int
) -> tuple[str, bool]:
    """Érkezés közben alakítja át az ASS/SSA bájtfolyamot; a teljes fájl sosem kerül a memóriába.

    Visszatérés: a WebVTT szövege, és hogy volt-e tartalom a forrásban. A kimenet azonos az
    ``ass_to_vtt(decode_subtitle_text(...))`` eredményével. Hibás UTF-8-nál a folyamot elölről
    kezdi Windows-1250 szerint. A szeletek között visszaadja a vezérlést, így az event loop
    nagy feliratnál is kiszolgál más kéréseket. Legfeljebb nagyjából ``max_chars`` karaktert tart meg.
    """
    try:
        return await _convert_chunks(open_chunks, max_chars, "utf-8-sig", "strict")
    except UnicodeDecodeError:
        return await _convert_chunks(open_chunks, max_chars, "cp1250", "replace")


async def _convert_chunks(
    open_chunks: Callable[[], AsyncGenerator[bytes]], max_chars: int, encoding: str, errors: str
) -> tuple[str, bool]:
    decoder = codecs.getincrementaldecoder(encoding)(errors=errors)
    converter = _AssToVttConverter()
    has_content = False
    tail: list[str] = []  # az utolsó, még be nem fejezett sor darabjai
    tail_size = 0

    def feed(data: bytes, final: bool = False) -> None:
        nonlocal tail, tail_size
        text = decoder.decode(data, final)
        # Mindig ``\n`` után vágunk: ez egyetlen kétkarakteres sorvég második fele sem lehet,
        # így a részenkénti ``splitlines`` a teljes szövegével azonos.
        cut = len(text) if final else text.rfind("\n") + 1
        if cut or final:
            converter.feed("".join([*tail, text[:cut]]).splitlines())
            tail, tail_size = [], 0
        if cut < len(text):
            tail.append(text[cut:])
            tail_size += len(text) - cut
        if converter.text_size + tail_size > max_chars:
            raise SubtitleTooLargeError

    async with aclosing(open_chunks()) as chunks:
        async for chunk in chunks:
            has_content = has_content or bool(chunk.strip())
            for start in range(0, len(chunk), _BYTES_PER_SLICE):
                feed(chunk[start : start + _BYTES_PER_SLICE])
                await asyncio.sleep(0)
    feed(b"", final=True)
    return converter.result(), has_content
