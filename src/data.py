"""Pull free data and save it as CSVs in data/.

Sources (all free):
  Yahoo Finance  futures and the dollar index (daily)
  FRED           Treasury curve, SOFR, Fed rate, USD/SGD (daily), CPI (monthly)
  EIA            US distillate stocks, demand, exports (weekly)
  data.gov.sg    Singapore bunker sales, Changi flights, sea cargo (monthly)
  SingStat       Singapore diesel / jet / fuel oil trade in tonnes, by country (monthly)
  JODI           Asian + Middle East refinery runs, diesel/jet output, exports, demand, stocks (monthly)
  Kalshi         Fed decision odds (snapshot, appended each run)
  Polymarket     Fed decision odds (snapshot, appended each run)

Keys go in a .env file in the project folder (never on GitHub):
  FRED_API_KEY=...
  US_EIA_API_KEY=...
  DATAGOV_API_KEY=...   (optional: higher rate limits)
  DATA_DIR=...          (optional: folder for the CSVs; default is data/ in this repo)

Run from the project folder:  python src/data.py
"""
import json
import os
import re
import time
from datetime import date, datetime, timezone
from pathlib import Path

import pandas as pd
import requests
import yfinance as yf
from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent
load_dotenv(ROOT / ".env")
# Where the CSVs go: set DATA_DIR in .env, otherwise the repo's data/ folder.
DATA_DIR = Path(os.getenv("DATA_DIR") or ROOT / "data")
START = "2020-01-01"

# ---------------------------------------------------------------- settings
YAHOO = {
    "Brent": "BZ=F",       # $/bbl
    "WTI": "CL=F",         # $/bbl
    "ULSD": "HO=F",        # $/gallon (NYMEX diesel)
    "DXY": "DX-Y.NYB",     # US dollar index
}

FRED_DAILY = {
    "UST_3M": "DGS3MO", "UST_2Y": "DGS2", "UST_5Y": "DGS5",
    "UST_10Y": "DGS10", "UST_30Y": "DGS30",
    "SOFR": "SOFR", "Fed_Upper": "DFEDTARU",
    "USDSGD": "DEXSIUS",   # Singapore dollars per 1 USD
}
FRED_MONTHLY = {"CPI": "CPIAUCSL", "Core_CPI": "CPILFESL"}

EIA_WEEKLY = {             # thousand barrels (stocks) / thousand b/d (flows)
    "US_Distillate_Stocks": "PET.WDISTUS1.W",
    "US_Distillate_Demand": "PET.WDIUPUS2.W",   # product supplied
    "US_Distillate_Exports": "PET.WDIEXUS2.W",
}

DATAGOV = {                # data.gov.sg dataset IDs
    "sg_bunker_sales": "d_4f5abbf4486bf8e52bbed3be56dde562",   # tonnes by fuel type
    "sg_changi_monthly": "d_98e2567a033e812081b78aabe250fc13",  # flights, passengers
    "sg_sea_cargo_monthly": "d_9eba4566b01827e386c9ae54c6b01629",
}

HS8 = {                    # SingStat T010002, all in tonnes
    "27101971": "Automotive diesel",
    "27101972": "Other diesel",
    "27101981": "Jet fuel (flash >= 23C)",
    "27101982": "Jet fuel (flash < 23C)",
    "27101983": "Other kerosene",
    "27101979": "Fuel oil",
}

MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun",
          "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]


# SingStat blocks Python's default "python-requests" ID with a 403, so its calls
# send a browser ID. Other sites (e.g. FRED) dislike that, so only SingStat uses it.
BROWSER_HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                  "(KHTML, like Gecko) Chrome/131.0 Safari/537.36",
    "Accept": "application/json, text/plain, */*",
}


def get_json(url, params=None, tries=3, headers=None):
    """GET a URL and return JSON, retrying briefly on errors."""
    for i in range(tries):
        try:
            r = requests.get(url, params=params, headers=headers, timeout=60)
            r.raise_for_status()
            return r.json()
        except requests.RequestException:
            if i == tries - 1:
                raise
            time.sleep(2 * (i + 1))


# ---------------------------------------------------------------- Yahoo
def get_yahoo(start=START):
    """Daily closes for every ticker in YAHOO, one column each."""
    columns = {}
    for name, ticker in YAHOO.items():
        close = yf.Ticker(ticker).history(start=start)["Close"]
        close.index = close.index.tz_localize(None).normalize()
        columns[name] = close
    df = pd.DataFrame(columns)
    df.index.name = "Date"
    df["ULSD_bbl"] = df["ULSD"] * 42                 # 42 gallons per barrel
    df["Crack_ULSD_Brent"] = df["ULSD_bbl"] - df["Brent"]
    df["Brent_WTI"] = df["Brent"] - df["WTI"]
    return df


# ---------------------------------------------------------------- FRED
def get_fred(series_id, start=START):
    """One FRED series. Uses the API key if set, otherwise the public CSV."""
    key = os.getenv("FRED_API_KEY")
    if key:
        js = get_json("https://api.stlouisfed.org/fred/series/observations", {
            "series_id": series_id, "api_key": key,
            "file_type": "json", "observation_start": start})
        obs = pd.DataFrame(js["observations"])
        s = pd.to_numeric(obs["value"], errors="coerce")
        s.index = pd.to_datetime(obs["date"])
        return s
    url = f"https://fred.stlouisfed.org/graph/fredgraph.csv?id={series_id}"
    s = pd.read_csv(url, index_col=0, parse_dates=True, na_values=".").iloc[:, 0]
    return s[s.index >= start]


def get_fred_table(series, start=START):
    df = pd.DataFrame({name: get_fred(sid, start) for name, sid in series.items()})
    df.index.name = "Date"
    return df


# ---------------------------------------------------------------- EIA
def get_eia(start=START):
    key = os.getenv("US_EIA_API_KEY")
    if not key:
        raise RuntimeError("US_EIA_API_KEY missing from .env")
    cols = {}
    for name, sid in EIA_WEEKLY.items():
        js = get_json(f"https://api.eia.gov/v2/seriesid/{sid}",
                      {"api_key": key, "start": start[:10]})
        rows = pd.DataFrame(js["response"]["data"])
        s = pd.to_numeric(rows["value"], errors="coerce")
        s.index = pd.to_datetime(rows["period"])
        cols[name] = s.sort_index()
    df = pd.DataFrame(cols)
    df.index.name = "Date"
    return df


# ---------------------------------------------------------------- data.gov.sg
def get_datagov(dataset_id):
    """Whole data.gov.sg table, paging 1,000 rows at a time."""
    url = "https://data.gov.sg/api/action/datastore_search"
    key = os.getenv("DATAGOV_API_KEY")
    headers = {"x-api-key": key} if key else None   # key = higher rate limit
    rows, offset = [], 0
    while True:
        js = get_json(url, {"resource_id": dataset_id, "limit": 1000, "offset": offset}, headers=headers)
        batch = js["result"]["records"]
        rows += batch
        offset += len(batch)
        if not batch or offset >= js["result"]["total"]:
            break
        time.sleep(0.5)
    return pd.DataFrame(rows).drop(columns="_id", errors="ignore")


def wide_to_long(df):
    """SingStat-style tables (one row per series, one column per month) -> Date x series."""
    df = df.set_index("DataSeries")
    df.index = df.index.str.strip()
    df = df.T
    df.index = pd.to_datetime(df.index, format="%Y%b")
    df = df.apply(pd.to_numeric, errors="coerce").sort_index()
    df.index.name = "Date"
    return df[df.index >= START]


def get_bunker():
    df = get_datagov(DATAGOV["sg_bunker_sales"])
    df["bunker_sales"] = pd.to_numeric(df["bunker_sales"], errors="coerce")  # thousand tonnes
    out = df.pivot_table(index="month", columns="bunker_type",
                         values="bunker_sales", aggfunc="sum")
    out.index = pd.to_datetime(out.index)
    out.index.name = "Date"
    return out[out.index >= START]


# ---------------------------------------------------------------- SingStat T010002
def get_sg_trade(start_year=int(START[:4])):
    """Monthly tonnes for each HS8 code in HS8, every market and trade type."""
    url = "https://tablebuilder.singstat.gov.sg/api/table/tabledata/T010002"
    rows = []
    for code in HS8:
        for year in range(start_year, date.today().year + 1):
            months = ",".join(f"{year} {m}" for m in MONTHS)
            cursor = None
            while True:
                params = {"timeFilter": months, "search": code, "limit": 5000}
                if cursor:
                    params["cursor"] = cursor
                data = get_json(url, params, headers=BROWSER_HEADERS)["Data"]
                rows += [r for r in data.get("rows", []) if r["hs8Products"].startswith(code)]
                cursor = data.get("nextCursor")
                time.sleep(0.7)                      # stay under 100 calls/min
                if not data.get("isMore"):
                    break
        print(f"  SingStat {code} done")
    df = pd.DataFrame(rows)
    df["Date"] = pd.to_datetime(df["period"], format="%Y %b")
    df["hs8"] = df["hs8Products"].str[:8]
    df["product"] = df["hs8"].map(HS8)
    df["tonnes"] = pd.to_numeric(df["quantity"], errors="coerce")
    return df[["Date", "hs8", "product", "tradeType", "market", "tonnes"]].sort_values(
        ["Date", "hs8", "tradeType", "market"])


# ---------------------------------------------------------------- JODI
JODI_COUNTRIES = {         # who supplies / consumes Asian middle distillates
    "CN": "China", "JP": "Japan", "KR": "Korea", "IN": "India", "SG": "Singapore",
    "MY": "Malaysia", "TH": "Thailand", "ID": "Indonesia", "AU": "Australia",
    "SA": "Saudi Arabia", "AE": "UAE", "KW": "Kuwait", "US": "United States",
}
JODI_SERIES = {            # (file, product, flow) -> column name
    ("primary", "CRUDEOIL", "REFINOBS"): "crude_runs",
    ("secondary", "GASDIES", "REFGROUT"): "diesel_output",
    ("secondary", "GASDIES", "TOTEXPSB"): "diesel_exports",
    ("secondary", "GASDIES", "TOTIMPSB"): "diesel_imports",
    ("secondary", "GASDIES", "TOTDEMO"): "diesel_demand",
    ("secondary", "GASDIES", "CLOSTLV"): "diesel_stocks",
    ("secondary", "JETKERO", "REFGROUT"): "jet_output",
    ("secondary", "JETKERO", "TOTEXPSB"): "jet_exports",
    ("secondary", "JETKERO", "TOTDEMO"): "jet_demand",
}
JODI_BASE = "https://www.jodidata.org/_resources/files/downloads/oil-data/annual-csv"


def _jodi_year(kind, year):
    """One JODI annual CSV. The current year's file has a different name."""
    for name in (f"{year}.csv", f"{kind}year{year}.csv"):
        r = requests.get(f"{JODI_BASE}/{kind}/{name}", timeout=180)
        if r.status_code == 404:
            continue
        r.raise_for_status()
        from io import StringIO
        df = pd.read_csv(StringIO(r.text), dtype=str)
        df.columns = [c.strip().upper() for c in df.columns]
        return df
    return pd.DataFrame()


def get_jodi(start_year=int(START[:4])):
    """Monthly kb/d (flows) and kbbl (stocks) for JODI_COUNTRIES, long format."""
    frames = []
    for kind in ("primary", "secondary"):
        wanted = {(p, f) for (k, p, f) in JODI_SERIES if k == kind}
        for year in range(start_year, date.today().year + 1):
            df = _jodi_year(kind, year)
            if df.empty:
                continue
            df = df[df["REF_AREA"].isin(JODI_COUNTRIES)
                    & df[["ENERGY_PRODUCT", "FLOW_BREAKDOWN"]].apply(tuple, axis=1).isin(wanted)
                    & df["UNIT_MEASURE"].isin(["KBD", "KBBL"])]
            df["series"] = [JODI_SERIES[(kind, p, f)] for p, f in zip(df["ENERGY_PRODUCT"], df["FLOW_BREAKDOWN"])]
            frames.append(df)
        print(f"  JODI {kind} done")
    out = pd.concat(frames)
    out["Date"] = pd.to_datetime(out["TIME_PERIOD"], format="%Y-%m")
    out["country"] = out["REF_AREA"].map(JODI_COUNTRIES)
    out["value"] = pd.to_numeric(out["OBS_VALUE"], errors="coerce")
    # Stocks come in kbbl; flows in kb/d. Keep one unit per series.
    out = out[(out["series"].str.endswith("stocks") & (out["UNIT_MEASURE"] == "KBBL"))
              | (~out["series"].str.endswith("stocks") & (out["UNIT_MEASURE"] == "KBD"))]
    return (out[["Date", "country", "series", "UNIT_MEASURE", "value"]]
            .rename(columns={"UNIT_MEASURE": "unit"})
            .sort_values(["series", "country", "Date"]))


# ---------------------------------------------------------------- Fed odds
def get_kalshi():
    """Open Kalshi Fed decision markets. Price = implied probability."""
    js = get_json("https://api.elections.kalshi.com/trade-api/v2/markets",
                  {"series_ticker": "KXFEDDECISION", "status": "open", "limit": 200})
    df = pd.DataFrame(js["markets"])
    df = df[["event_ticker", "ticker", "title", "yes_sub_title",
             "yes_bid_dollars", "yes_ask_dollars", "last_price_dollars", "close_time"]]
    for c in ["yes_bid_dollars", "yes_ask_dollars", "last_price_dollars"]:
        df[c] = pd.to_numeric(df[c], errors="coerce")
    df["prob_mid"] = (df["yes_bid_dollars"] + df["yes_ask_dollars"]) / 2
    return df


def get_polymarket():
    """Open Polymarket 'Fed Decision in <month>?' markets. Price = implied probability."""
    js = get_json("https://gamma-api.polymarket.com/public-search",
                  {"q": "fed decision", "limit_per_type": 20, "events_status": "active"})
    rows = []
    for ev in js.get("events", []):
        if not ev.get("slug", "").startswith("fed-decision-in"):
            continue
        for m in ev.get("markets", []):
            prices = json.loads(m.get("outcomePrices") or "[]")
            rows.append({
                "event": ev["title"], "meeting_date": ev.get("endDate"),
                "outcome": m.get("groupItemTitle"), "question": m.get("question"),
                "prob_yes": float(prices[0]) if prices else None,
            })
    return pd.DataFrame(rows)


def append_snapshot(df, path):
    """Prediction markets only give today's odds, so keep a growing history file."""
    df = df.copy()
    df.insert(0, "pulled_at", datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M"))
    df.to_csv(path, mode="a", header=not path.exists(), index=False)


# ---------------------------------------------------------------- run everything
def run(name, func):
    """Run one pull; a failure prints a message but doesn't stop the others."""
    try:
        func()
        print(f"OK    {name}")
    except Exception as e:  # noqa: BLE001
        msg = re.sub(r"(api_key=)[^&\s]+", r"\1HIDDEN", str(e))  # never print keys
        print(f"FAIL  {name}: {msg}")


if __name__ == "__main__":
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    out = lambda f: DATA_DIR / f  # noqa: E731

    def rates():
        df = get_fred_table(FRED_DAILY)
        df["Curve_2s10s"] = df["UST_10Y"] - df["UST_2Y"]
        df["Curve_3m10y"] = df["UST_10Y"] - df["UST_3M"]
        df.to_csv(out("fred_rates_daily.csv"))

    run("Yahoo prices", lambda: get_yahoo().to_csv(out("yahoo_prices.csv")))
    run("FRED rates", rates)
    run("FRED CPI", lambda: get_fred_table(FRED_MONTHLY).to_csv(out("fred_inflation_monthly.csv")))
    run("EIA distillates", lambda: get_eia().to_csv(out("eia_distillates_weekly.csv")))
    run("SG bunker sales", lambda: get_bunker().to_csv(out("sg_bunker_sales_monthly.csv")))
    run("SG Changi", lambda: wide_to_long(get_datagov(DATAGOV["sg_changi_monthly"])).to_csv(out("sg_changi_monthly.csv")))
    run("SG sea cargo", lambda: wide_to_long(get_datagov(DATAGOV["sg_sea_cargo_monthly"])).to_csv(out("sg_sea_cargo_monthly.csv")))
    run("Kalshi Fed odds", lambda: append_snapshot(get_kalshi(), out("fed_odds_kalshi.csv")))
    run("Polymarket Fed odds", lambda: append_snapshot(get_polymarket(), out("fed_odds_polymarket.csv")))
    run("JODI Asia supply & demand (slow, ~3 min)", lambda: get_jodi().to_csv(out("jodi_asia_monthly.csv"), index=False))
    run("SG trade flows (slow, ~2 min)", lambda: get_sg_trade().to_csv(out("sg_trade_distillates_monthly.csv"), index=False))

    print(f"Done. Files are in {DATA_DIR}")
