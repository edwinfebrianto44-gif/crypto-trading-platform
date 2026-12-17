"""data.binance.vision files: names, checksums, CSV parsing (ms and us), dataset hash, verified cache."""

from __future__ import annotations

import hashlib
import io
import re
import zipfile
from collections.abc import Callable
from datetime import UTC, date, datetime
from itertools import pairwise
from pathlib import Path

import httpx
import pytest

from app.core.resilience.backoff import TransientError
from app.market.candles import CandleValidationError
from app.market.timeframes import DAY_MS, Timeframe
from app.research import binance_vision
from app.research.binance_vision import (
    ChecksumError,
    FileMissingError,
    MonthFile,
    VisionCache,
    VisionDataError,
    VisionError,
    dataset_hash,
    month_files,
    parse_checksum,
    parse_klines_zip,
    verify,
)

DATA = Path(__file__).parent / "data" / "research"
BASE = "https://data.binance.vision"
M15 = 15 * 60_000
T0 = 1_793_491_200_000  # 2026-11-01 00:00 UTC
RECORDED = {
    "BTCUSDT-1d-2026-11.zip": ("df3ba0e39dbec673a17de89459a745efec95e03265146ed73013cce6bfeecc94", 30),
    "BTCUSDT-1d-2024-12.zip": ("82ec90210f492694b9d01722f97f579108ee787968b8485b53d736ea735700da", 31),
}
NOVEMBER_1D = MonthFile("BTCUSDT", "1d", 2026, 11)


def ms(day: date) -> int:
    return int(datetime(day.year, day.month, day.day, tzinfo=UTC).timestamp() * 1000)


def line(open_time: int, o: float, h: float, low: float, c: float, *, us: bool = False) -> str:
    """One CSV line of a 15m candle, times in ms or us."""
    close_time = open_time + M15 - 1
    times = (open_time * 1000, close_time * 1000 + 999) if us else (open_time, close_time)
    return f"{times[0]},{o},{h},{low},{c},10.5,{times[1]},1050.25,42,5.25,525.125,0"


def kline_zip(lines: list[str], *, name: str = "BTCUSDT-15m-2026-11.csv") -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr(name, "\n".join(lines) + "\n")
    return buffer.getvalue()


def recorded(name: str) -> tuple[bytes, str]:
    return (DATA / name).read_bytes(), (DATA / f"{name}.CHECKSUM").read_text(encoding="ascii")


# --------------------------------------------------------------------------- names
def test_month_file_names_and_urls() -> None:
    f = MonthFile("BTCUSDT", "15m", 2026, 1)
    assert f.name == "BTCUSDT-15m-2026-01.zip"
    assert f.url(BASE) == f"{BASE}/data/spot/monthly/klines/BTCUSDT/15m/BTCUSDT-15m-2026-01.zip"
    assert f.checksum_url(BASE + "/") == f.url(BASE) + ".CHECKSUM"
    assert f.first_day == date(2026, 1, 1)


@pytest.mark.parametrize(
    ("symbol", "interval", "year", "month"),
    [
        ("../BTCUSDT", "15m", 2026, 1),
        ("btcusdt", "15m", 2026, 1),
        ("B", "15m", 2026, 1),
        ("BTCUSDT", "15m/../1d", 2026, 1),
        ("BTCUSDT", "3m", 2026, 1),  # a Binance interval the candles table cannot hold
        ("BTCUSDT", "15m", 2026, 13),
        ("BTCUSDT", "15m", 2016, 12),
    ],
)
def test_month_file_rejects_values_that_do_not_name_a_file(
    symbol: str, interval: str, year: int, month: int
) -> None:
    with pytest.raises(ValueError, match=r"symbol|interval|monthly file"):
        MonthFile(symbol, interval, year, month)


def test_month_files_cover_the_period_with_an_exclusive_end() -> None:
    phase2 = month_files("BTCUSDT", "15m", date(2025, 12, 1), date(2026, 12, 1))
    assert [f.name for f in phase2[:2]] == ["BTCUSDT-15m-2025-12.zip", "BTCUSDT-15m-2026-01.zip"]
    assert len(phase2) == 12
    assert phase2[-1].name == "BTCUSDT-15m-2026-11.zip"
    partial = month_files("ETHUSDT", "1h", date(2026, 1, 15), date(2026, 3, 2))
    assert [(f.year, f.month) for f in partial] == [(2026, 1), (2026, 2), (2026, 3)]
    assert len(month_files("ETHUSDT", "1h", date(2026, 2, 1), date(2026, 2, 2))) == 1
    with pytest.raises(ValueError, match="start < end"):
        month_files("ETHUSDT", "1h", date(2026, 2, 1), date(2026, 2, 1))


# --------------------------------------------------------------------------- checksums
def test_parse_checksum_reads_the_published_format() -> None:
    _, text = recorded(NOVEMBER_1D.name)
    assert parse_checksum(text, NOVEMBER_1D.name) == RECORDED[NOVEMBER_1D.name][0]
    digest = "AB" * 32
    assert parse_checksum(f"{digest} *X.zip\r\n", "X.zip") == digest.lower()
    assert parse_checksum(f"\n{digest}  X.zip\n\n", "X.zip") == digest.lower()


@pytest.mark.parametrize(
    "text",
    [
        "",
        f"{'a' * 64}  OTHER.zip",
        f"{'a' * 64}  X.zip\n{'b' * 64}  X.zip",
        f"{'a' * 63}  X.zip",
        f"{'g' * 64}  X.zip",
        f"{'a' * 64}",
        f"{'a' * 64}  X.zip extra",
    ],
)
def test_parse_checksum_rejects_malformed_files_and_other_names(text: str) -> None:
    with pytest.raises(ChecksumError):
        parse_checksum(text, "X.zip")


def test_verify_compares_the_sha256() -> None:
    data = b"kline bytes"
    digest = hashlib.sha256(data).hexdigest()
    verify(data, digest)
    verify(data, digest.upper())
    verify(data, sha256_hex=digest)  # the keyword of the SPEC interface
    with pytest.raises(ChecksumError, match="mismatch"):
        verify(data + b"!", digest)


# --------------------------------------------------------------------------- parsing
@pytest.mark.parametrize(
    ("name", "first_day"),
    [(NOVEMBER_1D.name, date(2026, 11, 1)), ("BTCUSDT-1d-2024-12.zip", date(2024, 12, 1))],
)
def test_recorded_files_verify_and_parse_to_milliseconds(name: str, first_day: date) -> None:
    data, text = recorded(name)
    expected_digest, count = RECORDED[name]
    digest = parse_checksum(text, name)
    assert digest == expected_digest
    verify(data, digest)
    rows = parse_klines_zip(data)
    assert len(rows) == count
    assert rows[0].open_time == ms(first_day)
    assert all(b.open_time - a.open_time == DAY_MS for a, b in pairwise(rows))
    assert all(row.close_time == row.open_time + DAY_MS - 1 for row in rows)
    for row in rows:
        assert row.candle("BTCUSDT", Timeframe.D1).is_complete
        bar = row.bar()
        assert (bar.open_time, bar.open, bar.high, bar.low, bar.close) == (
            row.open_time,
            row.open,
            row.high,
            row.low,
            row.close,
        )


def test_recorded_rows_keep_every_column() -> None:
    data, _ = recorded(NOVEMBER_1D.name)
    first = parse_klines_zip(data)[0]  # BTCUSDT 1d candle of 2026-11-01 (microsecond times in the file)
    assert (first.open_time, first.close_time) == (T0, T0 + DAY_MS - 1)
    assert (first.open, first.high, first.low, first.close) == (77582.02, 78422.23, 77517.2, 78354.0)
    assert (first.volume, first.quote_volume, first.trades) == (6544.36057, 510160451.253063, 1147208)
    assert (first.taker_buy_base, first.taker_buy_quote) == (3400.27887, 265079668.663088)


def test_candle_conversion_validates_against_the_timeframe() -> None:
    data, _ = recorded(NOVEMBER_1D.name)
    row = parse_klines_zip(data)[0]
    with pytest.raises(CandleValidationError, match="close_time"):
        row.candle("BTCUSDT", Timeframe.H1)


def test_parse_normalizes_microseconds_and_skips_a_header() -> None:
    lines = [
        "open_time,open,high,low,close,volume,close_time,quote_volume,count,taker_buy_volume,taker_buy_quote_volume,ignore",
        line(T0, 100.0, 101.0, 99.0, 100.5, us=True),
        line(T0 + M15, 100.5, 102.0, 100.0, 101.5),
        "",
    ]
    rows = parse_klines_zip(kline_zip(lines))
    assert [r.open_time for r in rows] == [T0, T0 + M15]
    assert [r.close_time for r in rows] == [T0 + M15 - 1, T0 + 2 * M15 - 1]
    assert (rows[0].volume, rows[0].quote_volume, rows[0].trades) == (10.5, 1050.25, 42)
    assert (rows[0].taker_buy_base, rows[0].taker_buy_quote) == (5.25, 525.125)


GOOD = line(T0, 100.0, 101.0, 99.0, 100.5)


@pytest.mark.parametrize(
    ("bad", "message"),
    [
        (GOOD.rsplit(",", 1)[0], "11 columns"),
        (GOOD + ",0", "13 columns"),
        (GOOD.replace(",100.0,", ",abc,", 1), "not a number"),
        (GOOD.replace(",100.0,", ",nan,", 1), "not finite"),
        (line(T0, 100.0, 100.2, 99.0, 100.5), "high below"),
        (line(T0, 100.0, 101.0, 100.6, 100.5), "low above"),
        (line(T0, 100.0, 101.0, 0.0, 100.5), "non-positive low"),
        (GOOD.replace(str(T0), str(T0 // 10), 1), "13 digits"),
        (GOOD.replace(",42,", ",-1,", 1), "trade count"),
        (GOOD.replace(",10.5,", ",-10.5,", 1), "negative volume"),
        (GOOD.replace(str(T0 + M15 - 1), str(T0), 1), "close time"),
    ],
)
def test_parse_rejects_invalid_rows_with_their_line_number(bad: str, message: str) -> None:
    with pytest.raises(VisionDataError, match=rf"line 2: .*{message}"):
        parse_klines_zip(kline_zip([line(T0 - M15, 100.0, 101.0, 99.0, 100.0), bad]))


@pytest.mark.parametrize("second", [GOOD, line(T0 - 2 * M15, 100.0, 101.0, 99.0, 100.0)])
def test_parse_rejects_repeated_or_unordered_open_times(second: str) -> None:
    with pytest.raises(VisionDataError, match="line 2: open time not after"):
        parse_klines_zip(kline_zip([GOOD, second]))


def two_members() -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("a.csv", GOOD)
        archive.writestr("b.csv", GOOD)
    return buffer.getvalue()


def empty_zip() -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w"):
        pass
    return buffer.getvalue()


def damaged() -> bytes:
    """A zip whose compressed data was changed: the CRC check fails."""
    data = bytearray(kline_zip([GOOD] * 50))
    data[60] ^= 0xFF
    return bytes(data)


@pytest.mark.parametrize(
    ("make", "message"),
    [
        (lambda: b"not a zip", "readable zip"),
        (two_members, "found 2"),
        (empty_zip, "found 0"),
        (damaged, "readable zip"),
        (lambda: kline_zip(["\u00e9"]), "ASCII"),
    ],
)
def test_parse_rejects_damaged_or_unexpected_zips(make: Callable[[], bytes], message: str) -> None:
    with pytest.raises(VisionDataError, match=message):
        parse_klines_zip(make())


def test_parse_refuses_an_oversized_member(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(binance_vision, "MAX_CSV_BYTES", 100)
    with pytest.raises(VisionDataError, match="limit 100"):
        parse_klines_zip(kline_zip([GOOD, line(T0 + M15, 100.0, 101.0, 99.0, 100.0)]))


# --------------------------------------------------------------------------- dataset hash
def test_dataset_hash_is_the_sha256_of_sorted_lines_and_the_code_version() -> None:
    files = [("B.zip", "BB" * 32), ("A.zip", "aa" * 32)]
    text = f"A.zip {'aa' * 32}\nB.zip {'bb' * 32}\ncode:v1\n"
    assert dataset_hash(files, "v1") == hashlib.sha256(text.encode()).hexdigest()
    assert dataset_hash(list(reversed(files)), "v1") == dataset_hash(files, "v1")
    assert dataset_hash(files, "v2") != dataset_hash(files, "v1")
    assert dataset_hash([("B.zip", "cc" * 32), ("A.zip", "aa" * 32)], "v1") != dataset_hash(files, "v1")
    with pytest.raises(ValueError, match="twice"):
        dataset_hash([("A.zip", "aa" * 32), ("A.zip", "aa" * 32)], "v1")


# --------------------------------------------------------------------------- cache
class FakeVision:
    """data.binance.vision behind httpx.MockTransport: path -> (status, body, headers)."""

    def __init__(self) -> None:
        self.files: dict[str, tuple[int, bytes, dict[str, str]]] = {}
        self.requests: list[str] = []

    def serve(self, f: MonthFile, data: bytes, checksum: bytes) -> None:
        self.files[f"/{f.path}"] = (200, data, {})
        self.files[f"/{f.path}.CHECKSUM"] = (200, checksum, {})

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request.url.path)
        status, body, headers = self.files.get(request.url.path, (404, b"<Error>NoSuchKey</Error>", {}))
        return httpx.Response(status, content=body, headers=headers)


def serve_recorded(fake: FakeVision) -> bytes:
    data, text = recorded(NOVEMBER_1D.name)
    fake.serve(NOVEMBER_1D, data, text.encode())
    return data


def written(root: Path) -> list[str]:
    return sorted(p.relative_to(root).as_posix() for p in root.rglob("*") if p.is_file())


async def test_cache_downloads_verifies_and_then_works_offline(tmp_path: Path) -> None:
    fake = FakeVision()
    data = serve_recorded(fake)
    async with httpx.AsyncClient(transport=httpx.MockTransport(fake.handler)) as http:
        got, digest = await VisionCache(tmp_path, http, base=BASE).get(NOVEMBER_1D)
    assert (got, digest) == (data, RECORDED[NOVEMBER_1D.name][0])
    assert fake.requests == [f"/{NOVEMBER_1D.path}.CHECKSUM", f"/{NOVEMBER_1D.path}"]
    assert written(tmp_path) == [
        "BTCUSDT/1d/BTCUSDT-1d-2026-11.zip",
        "BTCUSDT/1d/BTCUSDT-1d-2026-11.zip.CHECKSUM",
    ]

    def offline(request: httpx.Request) -> httpx.Response:
        raise AssertionError(f"unexpected request {request.url}")

    async with httpx.AsyncClient(transport=httpx.MockTransport(offline)) as http:
        assert await VisionCache(tmp_path, http, base=BASE).get(NOVEMBER_1D) == (data, digest)


async def test_checksum_mismatch_rejects_the_file_and_writes_nothing(tmp_path: Path) -> None:
    fake = FakeVision()
    data, _ = recorded(NOVEMBER_1D.name)
    wrong = hashlib.sha256(b"other").hexdigest()
    fake.serve(NOVEMBER_1D, data, f"{wrong}  {NOVEMBER_1D.name}\n".encode())
    async with httpx.AsyncClient(transport=httpx.MockTransport(fake.handler)) as http:
        with pytest.raises(ChecksumError, match="mismatch"):
            await VisionCache(tmp_path, http, base=BASE).get(NOVEMBER_1D)
    assert written(tmp_path) == []


async def test_checksum_for_another_file_is_rejected_before_the_download(tmp_path: Path) -> None:
    fake = FakeVision()
    data, text = recorded(NOVEMBER_1D.name)
    fake.serve(NOVEMBER_1D, data, text.replace("2026-11", "2026-10").encode())
    async with httpx.AsyncClient(transport=httpx.MockTransport(fake.handler)) as http:
        with pytest.raises(ChecksumError, match=re.escape("expected BTCUSDT-1d-2026-11.zip")):
            await VisionCache(tmp_path, http, base=BASE).get(NOVEMBER_1D)
    assert fake.requests == [f"/{NOVEMBER_1D.path}.CHECKSUM"]
    assert written(tmp_path) == []


async def test_a_damaged_cache_entry_is_downloaded_again(tmp_path: Path) -> None:
    fake = FakeVision()
    data = serve_recorded(fake)
    async with httpx.AsyncClient(transport=httpx.MockTransport(fake.handler)) as http:
        cache = VisionCache(tmp_path, http, base=BASE)
        await cache.get(NOVEMBER_1D)
        cache.path(NOVEMBER_1D).write_bytes(data[:-10])
        got, _ = await cache.get(NOVEMBER_1D)
    assert got == data
    assert len(fake.requests) == 4
    assert cache.path(NOVEMBER_1D).read_bytes() == data
    assert written(tmp_path) == [
        "BTCUSDT/1d/BTCUSDT-1d-2026-11.zip",
        "BTCUSDT/1d/BTCUSDT-1d-2026-11.zip.CHECKSUM",
    ]


async def test_a_month_that_is_not_published_raises_file_missing(tmp_path: Path) -> None:
    fake = FakeVision()
    async with httpx.AsyncClient(transport=httpx.MockTransport(fake.handler)) as http:
        with pytest.raises(FileMissingError, match="not published"):
            await VisionCache(tmp_path, http, base=BASE).get(MonthFile("BTCUSDT", "15m", 2026, 12))


@pytest.mark.parametrize(("status", "retry_after"), [(503, None), (429, 7.0), (418, 120.0)])
async def test_server_side_failures_are_transient(
    tmp_path: Path, status: int, retry_after: float | None
) -> None:
    headers = {"Retry-After": str(int(retry_after))} if retry_after is not None else {}

    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(status, headers=headers)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        with pytest.raises(TransientError) as caught:
            await VisionCache(tmp_path, http, base=BASE).get(NOVEMBER_1D)
    assert caught.value.retry_after_s == retry_after


async def test_network_errors_are_transient_and_other_statuses_are_not(tmp_path: Path) -> None:
    def broken(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("connection refused", request=request)

    async with httpx.AsyncClient(transport=httpx.MockTransport(broken)) as http:
        with pytest.raises(TransientError, match="ConnectError"):
            await VisionCache(tmp_path, http, base=BASE).get(NOVEMBER_1D)
    async with httpx.AsyncClient(transport=httpx.MockTransport(lambda _r: httpx.Response(403))) as http:
        with pytest.raises(VisionError, match="HTTP 403") as caught:
            await VisionCache(tmp_path, http, base=BASE).get(NOVEMBER_1D)
    assert not isinstance(caught.value, FileMissingError | ChecksumError)


async def test_oversized_downloads_are_refused(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    fake = FakeVision()
    serve_recorded(fake)
    monkeypatch.setattr(binance_vision, "MAX_ZIP_BYTES", 1000)
    async with httpx.AsyncClient(transport=httpx.MockTransport(fake.handler)) as http:
        with pytest.raises(VisionError, match="more than 1000 bytes"):
            await VisionCache(tmp_path, http, base=BASE).get(NOVEMBER_1D)
    assert written(tmp_path) == []


async def test_the_base_url_must_use_https(tmp_path: Path) -> None:
    async with httpx.AsyncClient() as http:
        with pytest.raises(ValueError, match="https"):
            VisionCache(tmp_path, http, base="http://data.binance.vision")
