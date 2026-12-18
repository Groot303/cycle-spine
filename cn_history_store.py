"""Download immutable research inputs outside git. Run with baostock installed."""
import csv
import gzip
import hashlib
import json
import os
import socket
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

CACHE = Path.home() / ".cache" / "cycle-spine-walkforward"
FIELDS = "date,open,high,low,close,preclose,volume,amount,turn,isST,tradestatus"


def connect():
    import baostock as bs
    socket.setdefaulttimeout(30)
    response = bs.login()
    if response.error_code != "0":
        raise RuntimeError(response.error_msg)


def rows(result):
    if result.error_code != "0":
        raise RuntimeError(result.error_msg)
    data = []
    while result.next():
        data.append(result.get_row_data())
    if result.error_code != "0":
        raise RuntimeError(result.error_msg)
    return data


def bars(code, start, end, fields, flag):
    import baostock as bs
    return rows(bs.query_history_k_data_plus(code, fields, start_date=start,
                end_date=end, frequency="d", adjustflag=flag))


def load_job(job, offline=False):
    code, start, end, fields, flag = job
    key = hashlib.sha256("|".join(job).encode()).hexdigest()
    dest = CACHE / (key + ".csv.gz")
    if not dest.exists():
        if offline:
            raise FileNotFoundError(f"Missing cached bars for {code} {start} to {end}: {dest}")
        data = bars(*job)
        tmp = dest.with_suffix(f".{os.getpid()}.tmp")
        with gzip.open(tmp, "wt", newline="") as out:
            csv.writer(out).writerows(data)
        tmp.replace(dest)
    with gzip.open(dest, "rt", newline="") as inp:
        return code, list(csv.reader(inp))


def select_pool(year, workers):
    import baostock as bs
    month = f"{year}-12"
    dates = rows(bs.query_trade_dates(month + "-01", month + "-31"))
    last = max(day for day, active in dates if active == "1")
    securities = rows(bs.query_all_stock(last))
    codes = sorted(code for code, *_ in securities if code.startswith(
        ("sh.600","sh.601","sh.603","sh.605","sz.000","sz.001","sz.002","sz.003","sz.300","sz.301")))
    jobs = [(c, month+"-01", last, "amount,close,tradestatus", "3") for c in codes]
    scores = []
    for code, records in workers.map(load_job, jobs, chunksize=4):
        active = [r for r in records if r[2]=="1" and r[0] and r[1]]
        if len(active)>=15 and float(active[-1][1])<=45:
            scores.append((sum(float(r[0]) for r in active)/sum(a=="1" for _,a in dates), code))
    if len(scores)<300:
        raise ValueError("Insufficient dated universe")
    return [c for _,c in sorted(scores, reverse=True)[:300]]


def delist_dates(basic):
    return {r[0]:r[3] for r in basic if r[4]=="1" and r[3]}


def prepare():
    CACHE.mkdir(parents=True,exist_ok=True)
    connect()
    import baostock as bs
    basic=rows(bs.query_stock_basic())
    (CACHE/"delist-dates.json").write_text(json.dumps(delist_dates(basic)))
    with ProcessPoolExecutor(8,initializer=connect) as pool:
        for year,end in [(2022,"2023-12-29"),(2023,"2026-12-17")]:
            codes = select_pool(year,pool)
            start = f"{year}-10-01"
            for fields,flag in [(FIELDS,"3"),("date,close","2")]:
                jobs = [(c,start,end,fields,flag) for c in codes+["sh.000001","sz.399006","sh.000852"]]
                for code,data in pool.map(load_job,jobs):
                    if not data:
                        raise ValueError(f"Missing history for {code}")
            (CACHE/f"pool-{year}.json").write_text(json.dumps(codes))


if __name__=="__main__":
    prepare()
