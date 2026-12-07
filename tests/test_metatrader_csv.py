"""A MetaTrader-style export (tab-separated, angle-bracket headers, separate date and time, CRLF) imports as bars, and a
file that really lacks a time or price column says which headers it has."""

import pandas as pd
import pytest

from backtester.data import service
from backtester.data.cache import Cache, from_csv
from backtester.data.service import import_file

META = (
    "<DATE>\t<TIME>\t<OPEN>\t<HIGH>\t<LOW>\t<CLOSE>\t<TICKVOL>\t<VOL>\t<SPREAD>\r\n"
    "2022.07.06\t12:35:00\t11747.40\t11751.70\t11746.30\t11750.40\t58\t0\t200\r\n"
    "2022.07.06\t12:40:00\t11750.20\t11765.30\t11749.00\t11764.30\t392\t0\t200\r\n"
    "2022.07.06\t12:45:00\t11764.40\t11768.70\t11754.90\t11764.20\t403\t0\t200\r\n"
)


def write(tmp_path, text, name="USTEC_M5_test.csv"):
    p = tmp_path / name
    p.write_bytes(text.encode("utf-8"))
    return p


def test_a_metatrader_export_imports_with_its_times_and_prices(tmp_path):
    bars = from_csv(write(tmp_path, META))
    assert len(bars) == 3
    assert bars.index[0] == pd.Timestamp("2022-07-06 12:35:00", tz="UTC")
    assert bars.index[-1] == pd.Timestamp("2022-07-06 12:45:00", tz="UTC")
    assert bars["close"].tolist() == pytest.approx([11750.40, 11764.30, 11764.20])
    assert bars["open"].iloc[1] == pytest.approx(11750.20)


def test_zero_real_volume_falls_back_to_tick_volume(tmp_path):
    bars = from_csv(write(tmp_path, META))                     # <VOL> is 0 on every row; <TICKVOL> is the activity
    assert bars["volume"].tolist() == [58, 392, 403]


def test_a_nonzero_volume_is_used_when_present(tmp_path):
    text = META.replace("\t58\t0\t200", "\t58\t1200\t200")
    bars = from_csv(write(tmp_path, text))
    assert bars["volume"].iloc[0] == 1200 and bars["volume"].iloc[1] == 392


def test_a_comma_csv_with_a_time_column_still_imports(tmp_path):
    text = ("time,open,high,low,close,volume\n"
            "2024-01-02T14:30:00Z,10,11,9,10.5,100\n"
            "2024-01-02T14:35:00Z,10.5,11,10,10.8,120\n")
    bars = from_csv(write(tmp_path, text))
    assert len(bars) == 2 and bars["close"].iloc[1] == pytest.approx(10.8)


def test_a_file_without_a_time_column_lists_the_headers_it_has(tmp_path):
    text = "name,open,high,low,close\nx,1,2,0.5,1.5\n"
    with pytest.raises(ValueError, match=r"time, datetime, date or timestamp column.*'name'"):
        from_csv(write(tmp_path, text))


def test_missing_price_columns_are_named_with_the_headers_found(tmp_path):
    text = "<DATE>\t<TIME>\t<OPEN>\t<CLOSE>\n2022.07.06\t12:35:00\t1\t2\n"
    with pytest.raises(ValueError, match=r"missing \['high', 'low'\].*'open'"):
        from_csv(write(tmp_path, text))


def test_the_data_tab_import_names_the_symbol_and_the_five_minute_interval(tmp_path):
    cache = Cache(tmp_path / "cache")
    rows = ["<DATE>\t<TIME>\t<OPEN>\t<HIGH>\t<LOW>\t<CLOSE>\t<TICKVOL>\t<VOL>\t<SPREAD>"]
    stamps = pd.date_range("2022-07-06 12:35", periods=60, freq="5min")
    for i, t in enumerate(stamps):
        p = 11700 + i
        rows.append(f"{t:%Y.%m.%d}\t{t:%H:%M:%S}\t{p}.0\t{p + 3}.0\t{p - 3}.0\t{p + 1}.0\t{50 + i}\t0\t200")
    content = ("\r\n".join(rows) + "\r\n").encode("utf-8")
    out = import_file(cache, "USTEC_M5_202207061235_202612040905.csv", content, log=lambda s: None)
    assert out["symbol"] == "USTEC" and out["interval"] == "5m" and out["bars"] == 60
    assert out["source"] == "csv"


def test_a_broker_clock_offset_is_applied_and_recorded(tmp_path):
    """A broker on UTC+3 writes 12:35 for 09:35 UTC: with the offset given, the bars are stored in UTC and the offset is kept."""
    cache = Cache(tmp_path / "cache")
    content = META.encode("utf-8")
    out = import_file(cache, "USTEC_M5_test.csv", content, log=lambda s: None, utc_offset_hours=3)
    bars = cache.load("USTEC", "5m")
    assert bars.index[0] == pd.Timestamp("2022-07-06 09:35:00", tz="UTC")
    assert "times read as UTC+3" in out["message"]
    assert cache.meta("USTEC", "5m")["times_utc_offset_hours"] == 3.0


def test_the_default_offset_leaves_the_times_as_given(tmp_path):
    cache = Cache(tmp_path / "cache")
    import_file(cache, "USTEC_M5_test.csv", META.encode("utf-8"), log=lambda s: None)
    assert cache.load("USTEC", "5m").index[0] == pd.Timestamp("2022-07-06 12:35:00", tz="UTC")
