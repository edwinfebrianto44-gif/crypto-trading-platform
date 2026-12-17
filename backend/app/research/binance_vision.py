"""Monthly Binance spot klines from data.binance.vision: file names, SHA-256 checks, CSV parsing, cache.

Files: ``{base}/data/spot/monthly/klines/{SYMBOL}/{interval}/{SYMBOL}-{interval}-{YYYY}-{MM}.zip`` and the
same path + ``.CHECKSUM`` (``<sha256>  <file name>``). A file is used only after its SHA-256 matches the
published value: a mismatch raises ``ChecksumError`` and nothing is cached. The CSV has 12 columns and no
header; open and close times are milliseconds (13 digits) up to 2024 and microseconds (16 digits) from 2025,
and are returned in milliseconds. Invalid rows reject the whole file (``VisionDataError``); nothing is
repaired.
"""

from __future__ import annotations

import asyncio
import csv
import hashlib
import io
import math
import os
import re
import tempfile
import zipfile
import zlib
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, timedelta
from pathlib import Path

import httpx
import structlog

from app.core.resilience.backoff import TransientError
from app.market.candles import Candle
from app.market.timeframes import Timeframe
from app.ta.bars import Bar

log = structlog.get_logger(__name__)

KLINES_PATH = "data/spot/monthly/klines"
# Intervals the ``candles`` table can hold.
INTERVALS = frozenset(timeframe.value for timeframe in Timeframe)
CSV_COLUMNS = 12
# Largest real monthly file: 1m klines, about 2 MB zipped and 7 MB of CSV. The limits stop oversized downloads
# and zip bombs, not real data.
MAX_ZIP_BYTES = 32 * 1024 * 1024
MAX_CSV_BYTES = 128 * 1024 * 1024
MAX_CHECKSUM_BYTES = 1024
CHECKSUM_SUFFIX = ".CHECKSUM"

_SYMBOL = re.compile(r"[A-Z0-9]{2,20}")
_SHA256 = re.compile(r"[0-9a-f]{64}")
_MS_DIGITS = 13
_US_DIGITS = 16


class VisionError(Exception):
    """A data.binance.vision file that cannot be used."""


class ChecksumError(VisionError):
    """Checksum file malformed or for another file, or the data's SHA-256 differs from it."""


class VisionDataError(VisionError):
    """Zip or CSV content that is not a valid kline file."""


class FileMissingError(VisionError):
    """HTTP 404: the month is not published yet, or the symbol or interval does not exist."""


@dataclass(frozen=True, slots=True)
class MonthFile:
    symbol: str
    interval: str
    year: int
    month: int

    def __post_init__(self) -> None:
        if not _SYMBOL.fullmatch(self.symbol):
            raise ValueError(f"symbol {self.symbol!r}: expected 2-20 upper-case letters or digits")
        if self.interval not in INTERVALS:
            raise ValueError(f"interval {self.interval!r}: expected one of {sorted(INTERVALS)}")
        if not (2017 <= self.year <= 9999 and 1 <= self.month <= 12):
            raise ValueError(f"no monthly file for {self.year}-{self.month}")

    @property
    def name(self) -> str:
        return f"{self.symbol}-{self.interval}-{self.year:04d}-{self.month:02d}.zip"

    @property
    def path(self) -> str:
        """Path on the server, below the base URL."""
        return f"{KLINES_PATH}/{self.symbol}/{self.interval}/{self.name}"

    @property
    def first_day(self) -> date:
        return date(self.year, self.month, 1)

    def url(self, base: str) -> str:
        return f"{base.rstrip('/')}/{self.path}"

    def checksum_url(self, base: str) -> str:
        return self.url(base) + CHECKSUM_SUFFIX


def month_files(symbol: str, interval: str, start: date, end: date) -> list[MonthFile]:
    """The monthly files that cover ``start`` (inclusive) to ``end`` (exclusive), oldest first."""
    if not start < end:
        raise ValueError("expected start < end")
    last = end - timedelta(days=1)
    files: list[MonthFile] = []
    year, month = start.year, start.month
    while (year, month) <= (last.year, last.month):
        files.append(MonthFile(symbol, interval, year, month))
        year, month = (year + 1, 1) if month == 12 else (year, month + 1)
    return files


def parse_checksum(text: str, expected_name: str) -> str:
    """The SHA-256 (lower-case hex) from a ``.CHECKSUM`` file, which must name ``expected_name``."""
    lines = [line for line in text.splitlines() if line.strip()]
    if len(lines) != 1:
        raise ChecksumError(f"checksum file for {expected_name}: expected one line, found {len(lines)}")
    parts = lines[0].split()
    if len(parts) != 2:
        raise ChecksumError(f"checksum file for {expected_name}: expected '<sha256>  <file name>'")
    digest, name = parts[0].lower(), parts[1].removeprefix("*")
    if not _SHA256.fullmatch(digest):
        raise ChecksumError(f"checksum file for {expected_name}: {parts[0][:80]!r} is not a SHA-256 value")
    if name != expected_name:
        raise ChecksumError(f"checksum file names {name[:80]!r}, expected {expected_name}")
    return digest


def sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def verify(data: bytes, sha256_hex: str) -> None:
    """Raise ``ChecksumError`` unless ``data`` has the given SHA-256 (hex, any case).

    The parameter (SPEC §D.3) shadows the module function ``sha256_hex`` here, hence ``hashlib`` directly.
    """
    actual = hashlib.sha256(data).hexdigest()
    if actual != sha256_hex.lower():
        raise ChecksumError(f"SHA-256 mismatch: published {sha256_hex}, downloaded {actual}")


@dataclass(frozen=True, slots=True)
class KlineRow:
    """One CSV line (column order of the file). Prices and volumes as floats, like the ``candles`` table."""

    open_time: int  # ms
    open: float
    high: float
    low: float
    close: float
    volume: float
    close_time: int  # ms, the last millisecond of the candle
    quote_volume: float
    trades: int
    taker_buy_base: float
    taker_buy_quote: float

    def bar(self) -> Bar:
        return Bar(self.open_time, self.open, self.high, self.low, self.close)

    def candle(self, symbol: str, timeframe: Timeframe) -> Candle:
        """The ingestor's candle type, validated like REST candles (raises ``CandleValidationError``)."""
        return Candle(
            symbol=symbol,
            timeframe=timeframe,
            open_time=self.open_time,
            close_time=self.close_time,
            open=self.open,
            high=self.high,
            low=self.low,
            close=self.close,
            volume=self.volume,
            quote_volume=self.quote_volume,
            trades=self.trades,
            taker_buy_base=self.taker_buy_base,
            taker_buy_quote=self.taker_buy_quote,
        ).validate()


def parse_klines_zip(data: bytes) -> list[KlineRow]:
    """Rows of a kline zip (one CSV member), oldest first, times in milliseconds."""
    member, text = _csv_member(data)
    rows: list[KlineRow] = []
    for number, fields in enumerate(csv.reader(io.StringIO(text)), start=1):
        if not fields:
            continue
        if number == 1 and not fields[0].strip().isdigit():
            continue  # a header line
        try:
            row = _row(fields)
        except ValueError as exc:
            raise VisionDataError(f"{member} line {number}: {exc}") from None
        if rows and row.open_time <= rows[-1].open_time:
            raise VisionDataError(f"{member} line {number}: open time not after the previous line")
        rows.append(row)
    return rows


def dataset_hash(files: Sequence[tuple[str, str]], code_version: str) -> str:
    """SHA-256 of the sorted lines ``"<file name> <sha256>"`` followed by ``"code:<code_version>"``.

    Each line ends with a newline; the SHA-256 values are lower-case hex.
    """
    names = [name for name, _ in files]
    if len(set(names)) != len(names):
        raise ValueError("a file is listed twice")
    lines = sorted(f"{name} {digest.lower()}" for name, digest in files)
    lines.append(f"code:{code_version}")
    return hashlib.sha256("".join(f"{line}\n" for line in lines).encode()).hexdigest()


class VisionCache:
    """Verified monthly files on disk: ``{root}/{SYMBOL}/{interval}/{file}`` next to ``{file}.CHECKSUM``.

    A cached file is used without network access when it still matches its stored checksum; otherwise both
    files are downloaded again. Downloads are checked before anything is written, and written atomically.
    Network failures, HTTP 429/418 and 5xx raise ``TransientError`` (retry with ``retry_async``).
    """

    def __init__(self, root: Path, http: httpx.AsyncClient, *, base: str) -> None:
        if not base.startswith("https://"):
            raise ValueError("the data.binance.vision base must be an https:// URL")
        self._root = root
        self._http = http
        self._base = base.rstrip("/")

    def path(self, f: MonthFile) -> Path:
        return self._root / f.symbol / f.interval / f.name

    async def get(self, f: MonthFile) -> tuple[bytes, str]:
        """The verified zip and its SHA-256, from the cache or downloaded and then cached."""
        cached = await asyncio.to_thread(self._read_cached, f)
        if cached is not None:
            return cached
        raw_checksum = await self._fetch(f.checksum_url(self._base), MAX_CHECKSUM_BYTES)
        try:
            checksum_text = raw_checksum.decode("ascii")
        except UnicodeDecodeError:
            raise ChecksumError(f"checksum file for {f.name} is not ASCII text") from None
        digest = parse_checksum(checksum_text, f.name)
        data = await self._fetch(f.url(self._base), MAX_ZIP_BYTES)
        verify(data, digest)
        await asyncio.to_thread(self._write, f, data, checksum_text)
        log.info("binance vision file downloaded", file=f.name, size=len(data), sha256=digest)
        return data, digest

    def _read_cached(self, f: MonthFile) -> tuple[bytes, str] | None:
        path = self.path(f)
        checksum_path = path.with_name(path.name + CHECKSUM_SUFFIX)
        if not (path.is_file() and checksum_path.is_file()):
            return None
        data = path.read_bytes()
        try:
            digest = parse_checksum(checksum_path.read_text(encoding="ascii"), f.name)
            verify(data, digest)
        except (ChecksumError, UnicodeDecodeError) as exc:
            log.warning(
                "cached binance vision file failed its check, downloading again", file=f.name, error=str(exc)
            )
            return None
        return data, digest

    def _write(self, f: MonthFile, data: bytes, checksum_text: str) -> None:
        path = self.path(f)
        path.parent.mkdir(parents=True, exist_ok=True)
        _atomic_write(path, data)
        _atomic_write(path.with_name(path.name + CHECKSUM_SUFFIX), checksum_text.encode("ascii"))

    async def _fetch(self, url: str, limit: int) -> bytes:
        try:
            async with self._http.stream("GET", url) as response:
                status = response.status_code
                if status == 404:
                    raise FileMissingError(f"not published: {url}")
                if status in (418, 429) or status >= 500:
                    raise TransientError(f"{url}: HTTP {status}", retry_after_s=_retry_after(response))
                if status != 200:
                    raise VisionError(f"{url}: HTTP {status}")
                chunks: list[bytes] = []
                size = 0
                async for chunk in response.aiter_bytes():
                    size += len(chunk)
                    if size > limit:
                        raise VisionError(f"{url}: more than {limit} bytes")
                    chunks.append(chunk)
                return b"".join(chunks)
        except httpx.TimeoutException:
            raise TransientError(f"{url}: timeout") from None
        except httpx.TransportError as exc:
            raise TransientError(f"{url}: {type(exc).__name__}: {exc}") from None


def _csv_member(data: bytes) -> tuple[str, str]:
    """Name and text of the only file in the zip, with size limits against oversized members."""
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            members = [info for info in archive.infolist() if not info.is_dir()]
            if len(members) != 1:
                raise VisionDataError(f"expected one CSV file in the zip, found {len(members)}")
            member = members[0]
            if member.file_size > MAX_CSV_BYTES:
                raise VisionDataError(f"{member.filename}: {member.file_size} bytes, limit {MAX_CSV_BYTES}")
            with archive.open(member) as handle:
                raw = handle.read(MAX_CSV_BYTES + 1)
    except (zipfile.BadZipFile, zlib.error, EOFError, NotImplementedError, RuntimeError) as exc:
        raise VisionDataError(f"not a readable zip file: {exc}") from None
    if len(raw) > MAX_CSV_BYTES:
        raise VisionDataError(f"{member.filename}: more than {MAX_CSV_BYTES} bytes")
    try:
        return member.filename, raw.decode("ascii")
    except UnicodeDecodeError:
        raise VisionDataError(f"{member.filename}: not ASCII text") from None


def _row(fields: list[str]) -> KlineRow:
    if len(fields) != CSV_COLUMNS:
        raise ValueError(f"{len(fields)} columns, expected {CSV_COLUMNS}")
    row = KlineRow(
        open_time=_time_ms(fields[0]),
        open=_number(fields[1]),
        high=_number(fields[2]),
        low=_number(fields[3]),
        close=_number(fields[4]),
        volume=_number(fields[5]),
        close_time=_time_ms(fields[6]),
        quote_volume=_number(fields[7]),
        trades=_count(fields[8]),
        taker_buy_base=_number(fields[9]),
        taker_buy_quote=_number(fields[10]),
    )
    problems = _problems(row)
    if problems:
        raise ValueError("; ".join(problems))
    return row


def _time_ms(text: str) -> int:
    value = text.strip()
    if not value.isdigit():
        raise ValueError(f"time {text[:40]!r} is not a whole number")
    if len(value) == _MS_DIGITS:
        return int(value)
    if len(value) == _US_DIGITS:
        return int(value) // 1000
    raise ValueError(f"time {value[:40]!r}: expected 13 digits (ms) or 16 digits (us)")


def _number(text: str) -> float:
    try:
        value = float(text)
    except ValueError:
        raise ValueError(f"{text[:40]!r} is not a number") from None
    if not math.isfinite(value):
        raise ValueError(f"{text[:40]!r} is not finite")
    return value


def _count(text: str) -> int:
    value = text.strip()
    if not value.isdigit():
        raise ValueError(f"trade count {text[:40]!r} is not a whole number")
    return int(value)


def _problems(row: KlineRow) -> list[str]:
    problems: list[str] = []
    if row.low <= 0:
        problems.append("non-positive low")
    if row.high < max(row.open, row.close, row.low):
        problems.append("high below open/close/low")
    if row.low > min(row.open, row.close, row.high):
        problems.append("low above open/close/high")
    if min(row.volume, row.quote_volume, row.taker_buy_base, row.taker_buy_quote) < 0:
        problems.append("negative volume")
    if row.close_time <= row.open_time:
        problems.append("close time not after the open time")
    return problems


def _atomic_write(path: Path, data: bytes) -> None:
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".part")
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def _retry_after(response: httpx.Response) -> float | None:
    value = response.headers.get("retry-after")
    try:
        return float(value) if value is not None else None
    except ValueError:
        return None
