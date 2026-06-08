"""Tests for gap-close digest / watchlist bucket selection."""

from __future__ import annotations

from src.analysis.episodal_digest import (
    COL_GAP_CLOSE,
    COL_GAP_UP,
    COL_SYMBOL,
    _digest_sections,
    _gap_close_bucket,
)


def _row(symbol: str, gap_up: float | None, gap_close: float | None) -> dict:
    return {
        COL_SYMBOL: symbol,
        "yahoo_symbol": symbol,
        "company_name": "",
        COL_GAP_UP: gap_up,
        COL_GAP_CLOSE: gap_close,
        "Potential Episodal Pivot": False,
    }


def _symbols_from_bucket(title: str, hdrs: list[str], data: list[list]) -> list[str]:
    si = hdrs.index(COL_SYMBOL)
    return [str(row[si]).upper() for row in data]


def test_includes_gap_up_exactly_15_percent() -> None:
    rows = [_row("AAA", 15.0, 5.0)]
    _title, hdrs, data = _gap_close_bucket(rows)
    assert _symbols_from_bucket("", hdrs, data) == ["AAA"]


def test_gap_up_below_15_only_via_gap_close_padding() -> None:
    rows = [_row("BIG", 15.0, 5.0), _row("PAD", 14.9, 50.0)]
    _title, hdrs, data = _gap_close_bucket(rows)
    syms = _symbols_from_bucket("", hdrs, data)
    assert syms[0] == "BIG"
    assert "PAD" in syms  # padded by gap_close_pct, not gap_up threshold


def test_includes_all_gap_up_ge_15_even_when_more_than_10() -> None:
    rows = [_row(f"T{i:02d}", 15.0 + i * 0.1, float(i)) for i in range(12)]
    _title, hdrs, data = _gap_close_bucket(rows)
    assert len(data) == 12


def test_pads_to_10_by_gap_close_when_few_big_gap_ups() -> None:
    rows = [
        _row("BIG1", 20.0, 8.0),
        _row("BIG2", 16.0, 6.0),
        _row("PAD1", 5.0, 30.0),
        _row("PAD2", 3.0, 25.0),
        _row("PAD3", 2.0, 20.0),
        _row("PAD4", 1.0, 15.0),
        _row("PAD5", 0.5, 12.0),
        _row("PAD6", 0.0, 11.0),
        _row("PAD7", -1.0, 10.0),
        _row("PAD8", -2.0, 9.0),
        _row("LOW", 1.0, 1.0),
    ]
    _title, hdrs, data = _gap_close_bucket(rows)
    syms = _symbols_from_bucket("", hdrs, data)
    assert len(syms) == 10
    assert syms[:2] == ["BIG1", "BIG2"]
    assert syms[2:10] == ["PAD1", "PAD2", "PAD3", "PAD4", "PAD5", "PAD6", "PAD7", "PAD8"]
    assert "LOW" not in syms


def test_digest_section_uses_gap_close_bucket() -> None:
    rows = [_row("ONLY", 15.0, 1.0)]
    sections, _ = _digest_sections(rows)
    title, hdrs, data = sections[1]
    assert "gap_up >= 15" in title
    assert _symbols_from_bucket(title, hdrs, data) == ["ONLY"]
