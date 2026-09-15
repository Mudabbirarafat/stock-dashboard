from contextlib import closing
from datetime import date, timedelta
import sqlite3

import pandas as pd
from fastapi.testclient import TestClient

import database
import data_ingestion
from main import app


def test_legacy_rows_have_unknown_provenance(tmp_path, monkeypatch):
    path = tmp_path / "legacy.db"
    monkeypatch.setattr(database, "DB_PATH", str(path))
    with closing(sqlite3.connect(path)) as conn, conn:
        conn.execute("CREATE TABLE stock_data (symbol TEXT, date TEXT, close REAL)")
        conn.execute("INSERT INTO stock_data VALUES ('OLD', '2026-10-01', 12)")

    database.init_db()
    with closing(database.get_db_connection()) as conn:
        assert conn.execute("SELECT source FROM stock_data").fetchone()[0] == "unknown"


def test_recovered_market_data_survives_outages_and_comparison_aligns_dates(tmp_path, monkeypatch):
    monkeypatch.setattr(database, "DB_PATH", str(tmp_path / "stocks.db"))
    database.init_db()
    monkeypatch.setattr(data_ingestion, "COMPANIES", [
        {"symbol": symbol, "name": symbol, "sector": "Test"} for symbol in ("A", "B")
    ])

    def market(symbol):
        dates = pd.bdate_range(end=date.today() - timedelta(days=1), periods=12)
        closes = list(range(101, 113))
        if symbol == "B":
            dates = dates.delete(7)
            closes.pop(7)
        return pd.DataFrame({
            "symbol": symbol, "date": dates.astype(str), "open": 100, "close": closes,
            "high": 130, "low": 90, "volume": 200,
        })

    client = TestClient(app)
    monkeypatch.setattr(data_ingestion, "fetch_yfinance", lambda _: None)
    data_ingestion.ingest_all_stocks()
    assert {item["source"] for item in client.get("/companies").json()} == {"simulated"}

    monkeypatch.setattr(data_ingestion, "fetch_yfinance", market)
    data_ingestion.ingest_all_stocks()
    assert {item["source"] for item in client.get("/companies").json()} == {"market"}
    observed = client.get("/data/A").json()
    assert {item["source"] for item in observed} == {"market"}

    monkeypatch.setattr(data_ingestion, "fetch_yfinance", lambda _: None)
    data_ingestion.ingest_all_stocks()
    assert client.get("/data/A").json() == observed

    result = client.get("/compare", params={"symbol1": "A", "symbol2": "B", "days": 7})
    assert result.status_code == 200
    assert result.json()["series1"]["dates"][-1] == observed[0]["date"]
    assert result.json()["correlation"] == 1.0
