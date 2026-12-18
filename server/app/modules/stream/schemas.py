from pydantic import BaseModel

from app.common.schemas.internal import SeriesInfo

# A feliratok tokenjének közös playback_id-ja. Azért állandó, hogy ugyanaz a felirat mindig
# ugyanazt az URL-t kapja: a kliensek az URL alapján vonják össze a streamhez csatolt és a
# külön lekért feliratot. Nem számít lejátszásnak (egyidejűségi korlát, előzmény).
SUBTITLE_PLAYBACK_ID = "subtitle"


class StreamToken(BaseModel):
    indexer_id: str
    torrent_id: str
    file_index: int
    playback_id: str
    imdb_id: str | None = None
    series_info: SeriesInfo | None = None


class ParsedRangeHeader(BaseModel):
    start_byte: int
    end_byte: int
    content_length: int
