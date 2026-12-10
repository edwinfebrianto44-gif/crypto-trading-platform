"""Indonesian numbers, slash commands and sentences (TELEGRAM_COMMAND_DESIGN §5.5 and more)."""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal

import pytest

from app.portfolio.numbers import (
    AmbiguousNumberError,
    parse_fraction,
    parse_price,
    parse_quantity,
    parse_rupiah,
)
from app.portfolio.parser import (
    Complete,
    History,
    Note,
    Problem,
    Summary,
    Trade,
    Void,
    parse_command,
    parse_text,
    parse_time,
)

NOW = datetime(2026, 12, 9, 7, 5, tzinfo=UTC)  # 14:05 WIB
KNOWN = frozenset({"BTC", "ETH", "SOL", "BNB", "XRP"})


def command(text: str) -> object:
    name, _, args = text.lstrip("/").partition(" ")
    return parse_command(name, args, now=NOW)


def D(value: str) -> Decimal:  # noqa: N802 - short constructor for readable tables
    return Decimal(value)


@pytest.mark.parametrize(
    ("text", "value"),
    [
        ("10000", "10000"),
        ("Rp10.000", "10000"),
        ("rp 10.000", "10000"),
        ("Rp10.000,-", "10000"),
        ("IDR10000", "10000"),
        ("10rb", "10000"),
        ("10 ribu", "10000"),
        ("10k", "10000"),
        ("1,5jt", "1500000"),
        ("1.5jt", "1500000"),
        ("2 juta", "2000000"),
        ("1,45 M", "1450000000"),
        ("2miliar", "2000000000"),
        ("1.234.567,89", "1234567.89"),
        ("10,000", "10000"),
        ("1,234,567.5", "1234567.5"),
        ("25.000", "25000"),
    ],
)
def test_rupiah(text: str, value: str) -> None:
    assert parse_rupiah(text) == D(value)


@pytest.mark.parametrize(
    ("text", "readings"),
    [
        ("1.5", ("1.5", "1500000")),
        ("1,5", ("1.5", "1500000")),
        ("500", ("500", "500000")),
        ("2.350rb", ("2350000", "2350")),
    ],
)
def test_ambiguous_rupiah(text: str, readings: tuple[str, str]) -> None:
    with pytest.raises(AmbiguousNumberError) as excinfo:
        parse_rupiah(text)
    assert excinfo.value.readings == tuple(D(r) for r in readings)


@pytest.mark.parametrize("text", ["abc", "", "10..000", "1.2.3", "-5000", "0"])
def test_not_rupiah(text: str) -> None:
    assert parse_rupiah(text) is None


def test_price_allows_decimals_and_small_values() -> None:
    assert parse_price("0,001234") == D("0.001234")
    assert parse_price("52jt") == D("52000000")
    assert parse_price("2.350.000") == D("2350000")
    assert parse_price("1,5") == D("1.5")


@pytest.mark.parametrize(
    ("text", "value"),
    [
        ("0,00012", "0.00012"),
        ("0.00012", "0.00012"),
        ("0,00000667", "0.00000667"),
        ("12", "12"),
        ("1,5", "1.5"),
        ("1.234.567", "1234567"),
        ("1.234,5", "1234.5"),
    ],
)
def test_quantity(text: str, value: str) -> None:
    assert parse_quantity(text) == D(value)


def test_quantity_with_three_decimals_after_a_whole_number_is_ambiguous() -> None:
    with pytest.raises(AmbiguousNumberError) as excinfo:
        parse_quantity("1.234")
    assert excinfo.value.readings == (D("1234"), D("1.234"))
    assert excinfo.value.kind == "quantity"
    assert parse_quantity("0,123") == D("0.123")  # zero whole part: clearly a decimal


@pytest.mark.parametrize(
    ("text", "value"),
    [
        ("50%", "0.5"),
        ("50 persen", "0.5"),
        ("setengah", "0.5"),
        ("semua", "1"),
        ("all", "1"),
        ("12,5%", "0.125"),
    ],
)
def test_fraction(text: str, value: str) -> None:
    assert parse_fraction(text) == D(value)


@pytest.mark.parametrize("text", ["0%", "150%", "sebagian", "50"])
def test_not_a_fraction(text: str) -> None:
    assert parse_fraction(text) is None


# --------------------------------------------------------------------------- §5.5 required cases


def test_buy_with_capital_only() -> None:
    expected = Trade(side="buy", asset="BTC", cash_idr=D("10000"))
    assert command("/beli BTC 10000") == expected
    assert command("/beli btc 10rb") == expected


def test_buy_with_quantity_and_with_price() -> None:
    assert command("/beli ETH 25.000 qty=0,0005") == Trade(
        side="buy", asset="ETH", cash_idr=D("25000"), quantity=D("0.0005")
    )
    assert command("/beli SOL 1,5jt harga=2.350.000") == Trade(
        side="buy", asset="SOL", cash_idr=D("1500000"), price_idr=D("2350000")
    )


def test_sell_by_percent_everything_and_quantity() -> None:
    assert command("/jual BTC 50% terima=6.000") == Trade(
        side="sell", asset="BTC", cash_idr=D("6000"), sell_fraction=D("0.5")
    )
    assert command("/jual BTC semua terima=12.500") == Trade(
        side="sell", asset="BTC", cash_idr=D("12500"), sell_fraction=D("1")
    )
    assert command("/jual ETH 0,0002 harga=52jt") == Trade(
        side="sell", asset="ETH", quantity=D("0.0002"), price_idr=D("52000000")
    )


def test_sentences_from_the_design() -> None:
    assert parse_text("Saya membeli BTC Rp10.000", known_assets=KNOWN) == Trade(
        side="buy", asset="BTC", cash_idr=D("10000")
    )
    assert parse_text("Saya membeli ETH Rp25.000", known_assets=KNOWN) == Trade(
        side="buy", asset="ETH", cash_idr=D("25000")
    )
    assert parse_text("beli eth 25rb di harga 52jt", known_assets=KNOWN) == Trade(
        side="buy", asset="ETH", cash_idr=D("25000"), price_idr=D("52000000")
    )
    assert parse_text("Saya menjual sebagian BTC", known_assets=KNOWN) == Problem(
        "ask_sell_amount", {"asset": "BTC"}
    )
    assert parse_text("Berapa total modal saya?", known_assets=KNOWN) == Summary("modal")
    assert parse_text("Bagaimana kondisi portofolio saya?", known_assets=KNOWN) == Summary("portfolio")
    ambiguous = parse_text("beli bitcoin 1.5", known_assets=KNOWN)
    assert isinstance(ambiguous, Problem)
    assert ambiguous.reason == "ambiguous_number"
    assert ambiguous.details["readings"] == ["1.5", "1500000"]


def test_more_sentences() -> None:
    assert parse_text("jual setengah btc terima 6000", known_assets=KNOWN) == Trade(
        side="sell", asset="BTC", cash_idr=D("6000"), sell_fraction=D("0.5")
    )
    assert parse_text("aku jual semua eth dapat Rp30.000", known_assets=KNOWN) == Trade(
        side="sell", asset="ETH", cash_idr=D("30000"), sell_fraction=D("1")
    )
    assert parse_text("beli btc 10rb sim", known_assets=KNOWN) == Trade(
        side="buy", asset="BTC", portfolio="simulasi", cash_idr=D("10000")
    )
    assert parse_text("riwayat transaksi", known_assets=KNOWN) == History()
    assert parse_text("cuan saya berapa", known_assets=KNOWN) == Summary("profit")
    assert parse_text("detail eth", known_assets=KNOWN) == Summary("detail", asset="ETH")
    assert parse_text("beli FOO 10000", known_assets=KNOWN) == Problem("text_unclear")
    assert parse_text("halo bot apa kabar", known_assets=KNOWN) is None
    assert parse_text("beli btc", known_assets=KNOWN) == Problem("ask_buy_amount", {"asset": "BTC"})


def test_command_options_and_flags() -> None:
    buy = command(
        "/beli BTC 10000 qty=0,00000667 harga=1.499.250.375 fee=30 waktu=09/12_13:00 sim "
        "catatan=beli saat dip"
    )
    assert buy == Trade(
        side="buy",
        asset="BTC",
        portfolio="simulasi",
        cash_idr=D("10000"),
        quantity=D("0.00000667"),
        price_idr=D("1499250375"),
        fee_idr=D("30"),
        executed_at=datetime(2026, 12, 9, 6, 0, tzinfo=UTC),
        note="beli saat dip",
    )
    assert command("/beli BTC 10 rb") == Trade(side="buy", asset="BTC", cash_idr=D("10000"))
    assert command("/jual BTC 50 % terima=6000") == Trade(
        side="sell", asset="BTC", cash_idr=D("6000"), sell_fraction=D("0.5")
    )


@pytest.mark.parametrize(
    ("text", "reason"),
    [
        ("/beli", "usage"),
        ("/beli BTC", "usage"),
        ("/beli BTC 10000 extra", "usage"),
        ("/beli 1234 10000", "invalid_asset"),
        ("/beli BTC abc", "invalid_amount"),
        ("/beli BTC 10000 terima=5", "unknown_option"),
        ("/beli BTC 10000 qty=abc", "invalid_value"),
        ("/beli BTC 10000 qty=1 qty=2", "duplicate_option"),
        ("/beli BTC 10000 waktu=31/12/2026", "invalid_time"),
        ("/beli BTC 10000 waktu=besok", "invalid_time"),
        ("/beli BTC 10000 waktu=09/12", "invalid_time"),  # a date needs its time
        ("/jual BTC sebagian", "ask_sell_amount"),
        ("/jual BTC banyak", "invalid_amount"),
        ("/hapus_transaksi", "usage"),
        ("/hapus_transaksi abc", "invalid_id"),
        ("/lengkapi 12", "usage"),
        ("/catat BTC", "usage"),
        ("/modal extra", "usage"),
        ("/beli BTC 1.5", "ambiguous_number"),
    ],
)
def test_command_problems(text: str, reason: str) -> None:
    result = command(text)
    assert isinstance(result, Problem)
    assert result.reason == reason


def test_other_commands() -> None:
    assert command("/riwayat") == History()
    assert command("/riwayat BTC 20 sim") == History(asset="BTC", limit=20, portfolio="simulasi")
    assert command("/riwayat 500") == History(limit=50)
    assert command("/hapus_transaksi #12") == Void(12)
    assert command("/lengkapi 12 qty=0,00000667 fee=25") == Complete(
        12, quantity=D("0.00000667"), fee_idr=D("25")
    )
    assert command("/lengkapi 13 terima=6.000") == Complete(13, cash_idr=D("6000"))
    assert command("/catat BTC tetap hold sampai support 1,45 M") == Note(
        "BTC", "tetap hold sampai support 1,45 M"
    )
    assert command("/modal sim") == Summary("modal", "simulasi")
    assert command("/detail eth") == Summary("detail", asset="ETH")


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("14:05", datetime(2026, 12, 9, 7, 5, tzinfo=UTC)),
        ("09/12", None),
        ("8/12/2026_23.30", datetime(2026, 12, 8, 16, 30, tzinfo=UTC)),
        ("2026-12-01T09:00", datetime(2026, 12, 1, 2, 0, tzinfo=UTC)),
        ("kemarin", None),  # a date needs its time
        ("kemarin@20:00", datetime(2026, 12, 8, 13, 0, tzinfo=UTC)),
        ("31/02/2026", None),
        ("besok", None),
    ],
)
def test_times_are_wib(text: str, expected: datetime | None) -> None:
    assert parse_time(text, NOW) == expected


def test_catatan_keeps_a_trailing_sim_as_the_flag_and_waktu_needs_a_time() -> None:
    result = command("/beli BTC 10000 catatan=coba dulu sim")
    assert isinstance(result, Trade)
    assert (result.portfolio, result.note) == ("simulasi", "coba dulu")
    assert command("/beli BTC 10000 catatan=tetap hold").note == "tetap hold"  # type: ignore[union-attr]


def test_relative_waktu_follows_the_time_the_message_was_sent() -> None:
    sent = datetime(2026, 12, 8, 16, 0, tzinfo=UTC)  # Tue 08 Dec 2026 23:00 WIB
    trade = parse_command("beli", "BTC 10000 waktu=kemarin@20:00", now=sent)
    assert isinstance(trade, Trade)
    assert trade.executed_at == datetime(2026, 12, 7, 13, 0, tzinfo=UTC)  # Mon 07 Dec 20:00 WIB
