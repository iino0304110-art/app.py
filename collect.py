import warnings
warnings.filterwarnings("ignore")
import os, re, time, html, argparse, unicodedata, datetime as dt
from io import StringIO
from concurrent.futures import ThreadPoolExecutor
import requests, pandas as pd

os.environ.pop("ACCESS_KEY", None)
import app

UA = app.UA
BR = {"User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.0 Safari/605.1.15", "Accept-Language": "ja"}
OUT = "history"
N = lambda s: unicodedata.normalize("NFKC", str(s))

def to_f(x):
    try:
        return float(x)
    except Exception:
        return None

def get_ori(jcd, rno, hd):
    u = f"https://race.boatcast.jp/txt/{jcd}/bc_oriten_{hd}_{jcd}_{rno:02d}.txt"
    r = requests.get(u, headers=UA, timeout=20)
    if r.status_code != 200:
        return {}
    ori = {}
    for ln in r.content.decode("utf-8", "replace").splitlines():
        f = ln.split("\t")
        nums = re.findall(r"\d+\.\d+", ln)
        if f[0].strip().isdigit() and nums:
            ori[int(f[0])] = [to_f(x) for x in (nums + [None] * 3)[:3]]
    return ori

def held_of(hd):
    u = f"{app.BASE}/index?hd={hd}"
    for i in range(6):
        for h in (UA, BR):
            r = requests.get(u, headers=h, timeout=20)
            if r.status_code == 200:
                return sorted({j for j in re.findall(r"jcd=(\d{2})", r.text) if j in app.NAMES})
            print("index http", r.status_code, hd, flush=True)
        time.sleep(10 * (i + 1))
    return []

def get_result(jcd, rno, hd):
    r = requests.get(f"{app.BASE}/raceresult?rno={rno}&jcd={jcd}&hd={hd}", headers=UA, timeout=20).text
    order, kim, starts = {}, "", {}
    for t in pd.read_html(StringIO(r)):
        flat = app.flat_cols(t)
        if "着" in flat and "ボートレーサー" in flat and not order:
            for _, row in t.iterrows():
                f, w = N(row.iloc[0]), N(row.iloc[1])
                if f in list("123456") and w.isdigit():
                    order[int(w)] = int(f)
        elif "スタート情報" in flat and not starts:
            for ci, v in enumerate(t.iloc[:, 0]):
                m = re.match(r"\s*([1-6])\s*(\S*)", N(v))
                if m:
                    starts[int(m.group(1))] = (ci + 1, m.group(2))
        elif "決まり手" in flat and not kim:
            kim = N(t.iloc[0, 0]) if len(t) else ""
    txt = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", r))
    txt = html.unescape(txt).replace("\xa0", " ")
    m = re.search(r"3連単 ([1-6]) ?[-=－ー] ?([1-6]) ?[-=－ー] ?([1-6]) ?[¥￥] ?([\d,]+)", txt)
    tri = "-".join(m.groups()[:3]) if m else ""
    pay = int(m.group(4).replace(",", "")) if m else None
    return order, kim, tri, pay, starts

def one_race(hd, jcd, rno):
    err = ""
    for _ in range(3):
        try:
            base = app.get_race(jcd, rno, hd)
            infos = [app.parse_info(base.iloc[i, 1]) for i in range(len(base))]
            wins = [app.clean(x) for x in base["勝率"]]
            sts = [app.clean(x) for x in base["平均ST"]]
            try:
                bi = app.get_before(jcd, rno, hd)
                tenji = [app.to_num(v) for v in bi["展示タイム"]]
                tilt = [app.to_num(v) for v in bi["チルト"]]
                propeller = [str(v) for v in bi["プロペラ"]]
                parts = [str(v) for v in bi["部品交換"]]
            except Exception:
                tenji = tilt = [None] * len(infos)
                propeller = parts = [""] * len(infos)
            try:
                ori = get_ori(jcd, rno, hd)
            except Exception:
                ori = {}
            order, kim, tri, pay, starts = get_result(jcd, rno, hd)
            boats = []
            for i, (toban, name, cls) in enumerate(infos):
                o = ori.get(i + 1, [None] * 3)
                c, s = starts.get(i + 1, (None, ""))
                boats.append(dict(hd=hd, jcd=jcd, rno=rno, waku=i + 1, toban=toban, name=name,
                                  cls=cls, win=wins[i], st=sts[i], o1=o[0], o2=o[1], o3=o[2],
                                  tenji=tenji[i] if i < len(tenji) else None,
                                  tilt=tilt[i] if i < len(tilt) else None,
                                  propeller=propeller[i] if i < len(propeller) else "",
                                  parts=parts[i] if i < len(parts) else "",
                                  finish=order.get(i + 1), course=c, st_race=s))
            race = dict(hd=hd, jcd=jcd, rno=rno, tri=tri, pay=pay, kim=kim)
            return boats, race
        except Exception as e:
            err = str(e)[:80]
            time.sleep(1)
    print("fail", hd, jcd, rno, err, flush=True)
    return [], None

def one_venue(args):
    hd, jcd = args
    boats, races = [], []
    for rno in range(1, 13):
        b, r = one_race(hd, jcd, rno)
        boats += b
        if r:
            races.append(r)
        time.sleep(0.2)
    return boats, races

def collect_day(hd):
    venues = held_of(hd)
    print(hd, "venues", venues, flush=True)
    boats, races = [], []
    with ThreadPoolExecutor(max_workers=4) as ex:
        for b, r in ex.map(one_venue, [(hd, j) for j in venues]):
            boats += b
            races += r
    return boats, races

ap = argparse.ArgumentParser()
ap.add_argument("--end", default="")
ap.add_argument("--days", default="1")
a = ap.parse_args()
jst = dt.timezone(dt.timedelta(hours=9))
if a.end:
    end = dt.datetime.strptime(a.end, "%Y%m%d").date()
else:
    end = dt.datetime.now(jst).date() - dt.timedelta(days=1)
os.makedirs(OUT, exist_ok=True)
t0 = time.time()
for d in range(int(a.days or 1)):
    hd = (end - dt.timedelta(days=d)).strftime("%Y%m%d")
    if os.path.exists(f"{OUT}/boats_{hd}.csv"):
        continue
    b, r = collect_day(hd)
    if not b:
        print("no data", hd, flush=True)
        continue
    pd.DataFrame(b).to_csv(f"{OUT}/boats_{hd}.csv", index=False)
    pd.DataFrame(r).to_csv(f"{OUT}/races_{hd}.csv", index=False)
    print("saved", hd, len(b), len(r), round((time.time() - t0) / 60, 1), "min", flush=True)
print("ALL DONE")
