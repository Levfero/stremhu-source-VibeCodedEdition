from unittest.mock import Mock

import pytest

from app.modules.relay import schemas as relay_schemas
from app.modules.relay.schemas import RelayTorrent


@pytest.fixture(autouse=True)
def clear_total_size_cache():
    relay_schemas._total_size_cache.clear()
    yield
    relay_schemas._total_size_cache.clear()


def handle(total: int):
    status = Mock()
    status.info_hash = "a" * 40
    status.name = "fixture"
    status.download_payload_rate = 0
    status.upload_payload_rate = 0
    status.total_done = 0
    status.all_time_upload = 0
    status.connections_limit = 50
    status.num_connections = 0

    torrent_file = Mock()
    torrent_file.total_size.return_value = total

    native = Mock()
    native.status.return_value = status
    native.torrent_file.return_value = torrent_file
    return native, torrent_file


def test_second_call_reuses_cached_total():
    native, torrent_file = handle(123)

    first = RelayTorrent.from_libtorrent_handle(native)
    second = RelayTorrent.from_libtorrent_handle(native)

    assert first.total == 123
    assert second.total == 123
    torrent_file.total_size.assert_called_once_with()


def test_zero_total_is_not_cached():
    native, torrent_file = handle(0)

    RelayTorrent.from_libtorrent_handle(native)
    RelayTorrent.from_libtorrent_handle(native)

    assert torrent_file.total_size.call_count == 2


def test_cache_is_bounded():
    for index in range(relay_schemas._TOTAL_SIZE_CACHE_MAX + 300):
        relay_schemas.cache_total_size(f"{index:040x}", index + 1)

    assert len(relay_schemas._total_size_cache) <= relay_schemas._TOTAL_SIZE_CACHE_MAX
