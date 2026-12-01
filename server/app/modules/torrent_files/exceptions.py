MAX_REASON_CHARS = 200


class InvalidTorrentFileException(Exception):
    """Érvénytelen torrent fájl.

    A ``reason`` rövid, titokmentes leírás a naplóhoz: a válasz besorolása és mérete,
    vagy a feldolgozó hibaüzenete. A válasz tartalma sosem kerül bele, mert egy
    tracker hibaoldala vagy bejelentkező oldala személyes adatot is tartalmazhat.
    """

    def __init__(self, reason: str = "ismeretlen ok") -> None:
        super().__init__(reason)
        self.reason = reason


def describe_invalid_torrent(data: object, error: BaseException) -> str:
    """Miért nem torrent, amit a tracker adott (a tartalom idézése nélkül)."""
    if not isinstance(data, bytes | bytearray):
        return f"{type(error).__name__}: {str(error)[:MAX_REASON_CHARS]}"
    size = len(data)
    if size == 0:
        return "üres válasz"
    head = bytes(data[:512]).lstrip(b"\xef\xbb\xbf \t\r\n").lower()
    if head.startswith(b"\x1f\x8b"):
        return f"tömörített (gzip) adat jött torrent helyett, {size} bájt"
    if head.startswith(b"<") or b"<html" in head or b"<!doctype" in head:
        return f"HTML-oldal jött torrent helyett, {size} bájt"
    if head.startswith((b"{", b"[")):
        return f"JSON jött torrent helyett, {size} bájt"
    if not head.startswith(b"d"):
        return f"nem torrent (bencode) adat, {size} bájt"
    message = str(error)[:MAX_REASON_CHARS] or "nincs üzenet"
    return f"hibás torrent: {type(error).__name__}: {message}, {size} bájt"
