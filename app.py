import os, re, time, math, json, itertools, threading, unicodedata, datetime as dt, html as H
from io import StringIO
from concurrent.futures import ThreadPoolExecutor, wait
import requests, pandas as pd
from flask import Flask, request, abort

app = Flask(__name__)
POOL = ThreadPoolExecutor(max_workers=8)
ACCESS_KEY = os.environ.get("ACCESS_KEY", "")
JST = dt.timezone(dt.timedelta(hours=9))
UA = {"User-Agent": "personal-use-script"}
BASE = "https://www.boatrace.jp/owpc/pc/race"
RACER = "https://www.boatrace.jp/owpc/pc/data/racersearch"
DATA_URL = "https://raw.githubusercontent.com/iino0304110-art/app.py/data/{hd}.json"
HILITE = 0.5
COMBOS = [(0, 1, 3), (0, 2, 3), (2, 3)]
KEY = "waku"

NAMES = {"01":"桐生","02":"戸田","03":"江戸川","04":"平和島","05":"多摩川","06":"浜名湖",
 "07":"蒲郡","08":"常滑","09":"津","10":"三国","11":"びわこ","12":"住之江",
 "13":"尼崎","14":"鳴門","15":"丸亀","16":"児島","17":"宮島","18":"徳山",
 "19":"下関","20":"若松","21":"芦屋","22":"福岡","23":"唐津","24":"大村"}
WAKU_STYLE = {1: "#ffffff;color:#000", 2: "#222;color:#fff", 3: "#d33;color:#fff",
              4: "#2f6fc4;color:#fff", 5: "#f5e642;color:#000", 6: "#2a9d7b;color:#fff"}
BADGE = {"A1": "#e5484d", "A2": "#f0a030", "B1": "#7a5a2e", "B2": "#999"}
DNF = set("転落妨エ失欠不沈FLS")

@app.before_request
def guard():
    if request.path == "/ping":
        return
    if ACCESS_KEY and (request.args.get("k") or request.cookies.get("k")) != ACCESS_KEY:
        abort(403)

@app.after_request
def set_cookie(resp):
    if ACCESS_KEY and request.args.get("k") == ACCESS_KEY:
        resp.set_cookie("k", ACCESS_KEY, max_age=31536000, httponly=True)
    return resp

def now():
    return dt.datetime.now(JST)

def to_num(s):
    try:
        return float(s)
    except Exception:
        return None

def flat_cols(t):
    return " ".join(" ".join(map(str, c)) if isinstance(c, tuple) else str(c) for c in t.columns)

def rank_style(vals):
    nums = [v for v in vals if v is not None]
    out = []
    for v in vals:
        if v is None:
            out.append("")
            continue
        rank = 1 + sum(1 for x in nums if x < v)
        out.append("background:#f6c4b8" if rank == 1 else
                   "background:#fbefa0" if rank == 2 else "")
    return out

def parse_info(info):
    info = str(info)
    parts = re.split(r"\s{2,}", info.strip())
    m = re.search(r"(A1|A2|B1|B2)", info)
    t = re.match(r"\s*(\d{4})", info)
    return (t.group(1) if t else None,
            parts[2] if len(parts) > 2 else info,
            m.group(1) if m else "")

def first_float(cell, lo=None, hi=None):
    for m in re.findall(r"(?<![\d.])\d+\.\d+", str(cell)):
        v = float(m)
        if (lo is None or v > lo) and (hi is None or v < hi):
            return v
    return None

def get_race(jcd, rno, hd):
    r = requests.get(f"{BASE}/racelist?rno={rno}&jcd={jcd}&hd={hd}", headers=UA, timeout=15).text
    raw = pd.read_html(StringIO(r))[1]
    df = raw.iloc[::4]
    df = df.iloc[:, [0, 2, 3, 4, 5, 6, 7, -1]].copy()
    df.columns = ["枠", "選手", "FL平均ST", "全国", "当地", "モーター", "ボート", "他レース"]
    df = df.fillna("").reset_index(drop=True)
    wins, sts = [], []
    for i in range(len(df)):
        blk = raw.iloc[4 * i:4 * i + 4]
        try:
            w = first_float(blk.iloc[0, 4])
        except Exception:
            w = None
        st = None
        try:
            for k in range(len(blk)):
                st = first_float(blk.iloc[k, 3], 0.0, 1.0)
                if st is not None:
                    break
        except Exception:
            st = None
        wins.append(w)
        sts.append(st)
    df["勝率"] = pd.Series(wins, dtype="object")
    df["平均ST"] = pd.Series(sts, dtype="object")
    return df

def get_before(jcd, rno, hd):
    r = requests.get(f"{BASE}/beforeinfo?rno={rno}&jcd={jcd}&hd={hd}", headers=UA, timeout=15).text
    for t in pd.read_html(StringIO(r)):
        flat = flat_cols(t)
        if "展示" in flat and "チルト" in flat:
            t = t.iloc[::4].reset_index(drop=True)
            out = t.iloc[:, [4, 5, 6, 7]].copy()
            out.columns = ["展示タイム", "チルト", "プロペラ", "部品交換"]
            return out.fillna("").astype(str)
    raise ValueError("直前情報の表が見つかりません")

def get_oriten(jcd, rno, hd):
    url = f"https://race.boatcast.jp/txt/{jcd}/bc_oriten_{hd}_{jcd}_{int(rno):02d}.txt"
    r = requests.get(url, headers=UA, timeout=15)
    if r.status_code != 200:
        return [], {}
    try:
        text = r.content.decode("utf-8")
    except UnicodeDecodeError:
        text = r.content.decode("cp932", errors="replace")
    lines = [l for l in text.split("\n") if l.strip()]
    if len(lines) < 4:
        return [], {}
    labels = [re.sub(r"[\s\u3000]", "", x) for x in lines[2].split("\t")]
    data = {}
    for l in lines[3:]:
        f = l.split("\t")
        if len(f) >= 5 and f[0].strip().isdigit():
            data[int(f[0])] = [to_num(x) for x in f[2:5]]
    return labels, data

DAY = {"hd": None, "t": 0.0, "data": None}
COLLECTING = False

def load_day(hd):
    if DAY["hd"] == hd:
        age = time.time() - DAY["t"]
        if DAY["data"] is not None and age < 900:
            return DAY["data"]
        if DAY["data"] is None and age < 120:
            return None
    data = None
    try:
        r = requests.get(DATA_URL.format(hd=hd), headers=UA, timeout=10)
        if r.status_code == 200:
            data = r.json()
    except Exception:
        data = None
    if data is None and DAY["hd"] == hd and DAY["data"] is not None:
        data = DAY["data"]
    DAY.update(hd=hd, t=time.time(), data=data)
    return data

def static_day(hd):
    return None if COLLECTING else load_day(hd)

RECENT = {}

def parse_results(s):
    s = unicodedata.normalize("NFKC", str(s))
    return [c for c in s if c in "123456" or c in DNF]

def get_recent(toban):
    d = static_day(now().strftime("%Y%m%d"))
    if d and toban in d.get("recent", {}):
        return d["recent"][toban]
    hit = RECENT.get(toban)
    if hit and time.time() - hit[0] < 6 * 3600:
        return hit[1]
    res = None
    try:
        r = requests.get(f"{RACER}/back3?toban={toban}", headers=UA, timeout=15).text
        for t in pd.read_html(StringIO(r)):
            if "節間成績" in flat_cols(t):
                seq = []
                for s in reversed(t.iloc[:, -1].tolist()):
                    seq += parse_results(s)
                last = seq[-10:]
                if last:
                    res = {"n": len(last), "1": last.count("1"),
                           "2": last.count("2"), "3": last.count("3")}
                break
    except Exception:
        res = None
    RECENT[toban] = (time.time(), res)
    return res

STATS = {}
CNT = ["n", "nige", "sasare", "makurare", "makurasashi_l", "nigashi", "sashi", "makuri", "makurasashi"]

def load_events():
    global STATS
    if not os.path.exists("events.csv.gz"):
        return
    try:
        ev = pd.read_csv("events.csv.gz", dtype={"toban": str, "finish": str, "jcd": str, "kim": str})
        p, k, w = ev[KEY], ev["kim"], ev["finish"] == "01"
        ev["n"] = 1
        ev["nige"] = (p == 1) & w & (k == "逃げ")
        ev["sasare"] = (p == 1) & ~w & (k == "差し")
        ev["makurare"] = (p == 1) & ~w & (k == "まくり")
        ev["makurasashi_l"] = (p == 1) & ~w & (k == "まくり差し")
        ev["nigashi"] = (p > 1) & ~w & (k == "逃げ")
        ev["sashi"] = (p > 1) & w & (k == "差し")
        ev["makuri"] = (p > 1) & w & (k == "まくり")
        ev["makurasashi"] = (p > 1) & w & (k == "まくり差し")
        g = ev.groupby(["toban", KEY])[CNT].sum()
        STATS = g.astype(int).to_dict("index")
        del ev
    except Exception as e:
        print("events load failed", e)

load_events()

def pc(c, n, hi=False):
    if not n:
        return "<td></td>"
    st = "background:#fbefa0;font-weight:bold;" if hi else ""
    return (f'<td style="text-align:center;{st}">{c / n * 100:.1f}%'
            f'<br><span style="color:#888;font-size:11px">({c})</span></td>')

def waku_cell(waku):
    return (f'<td style="background:{WAKU_STYLE[waku]};text-align:center;'
            f'font-weight:bold;width:28px">{waku}</td>')

def name_cell(name, cls):
    b = (f'<span style="background:{BADGE.get(cls, "#999")};color:#fff;padding:1px 6px;'
         f'border-radius:4px;font-size:11px">{cls}</span>')
    return f'<td><div style="color:#1a4fb4;font-weight:bold">{H.escape(name)}</div>{b}</td>'

def recent_html(infos):
    recs = list(POOL.map(lambda x: get_recent(x[0]) if x[0] else None, infos))
    top3 = [(-((r["1"] + r["2"] + r["3"]) / r["n"]) if r else None) for r in recs]
    f = lambda k: [(-(r[k] / r["n"]) if r else None) for r in recs]
    s3, s1, s2, s33 = rank_style(top3), rank_style(f("1")), rank_style(f("2")), rank_style(f("3"))
    rows = ["<tr><th>枠</th><th>レーサー</th><th>3連対率</th><th>1着率</th><th>2着率</th><th>3着率</th></tr>"]
    for i, r in enumerate(recs):
        _, name, cls = infos[i]
        tds = [waku_cell(i + 1), name_cell(name, cls)]
        if r:
            n = r["n"]
            for cnt, st in [(r["1"] + r["2"] + r["3"], s3[i]), (r["1"], s1[i]), (r["2"], s2[i]), (r["3"], s33[i])]:
                tds.append(f'<td style="text-align:center;{st}"><b>{cnt / n * 100:.1f}%</b>'
                           f'<br><span style="color:#888;font-size:11px">({cnt}/{n})</span></td>')
        else:
            tds += ["<td></td>"] * 4
        rows.append("<tr>" + "".join(tds) + "</tr>")
    return '<h4>直近10走(公式の過去3節成績から集計)</h4><table>' + "".join(rows) + "</table>"

def kimarite_html(infos):
    if not STATS:
        return ""
    s1 = STATS.get((infos[0][0], 1))
    out = ["<h4>1号艇の負け方</h4><table><tr><th>枠</th><th>レーサー</th><th>逃げ</th>"
           "<th>差され</th><th>まくられ</th><th>まくられ差</th><th>走</th></tr>"]
    t, name, cls = infos[0]
    if s1 and s1["n"]:
        n = s1["n"]
        lose = (s1["sasare"] + s1["makurare"] + s1["makurasashi_l"]) / n
        out.append("<tr>" + waku_cell(1) + name_cell(name, cls) + pc(s1["nige"], n)
                   + pc(s1["sasare"], n, s1["sasare"] / n >= 0.15)
                   + pc(s1["makurare"], n, s1["makurare"] / n >= 0.15)
                   + pc(s1["makurasashi_l"], n, s1["makurasashi_l"] / n >= 0.15)
                   + f'<td style="text-align:center">{n}<br><span style="font-size:11px">負け計{lose * 100:.0f}%</span></td></tr>')
    else:
        out.append("<tr>" + waku_cell(1) + name_cell(name, cls) + "<td></td>" * 5 + "</tr>")
    out.append("</table><h4>2〜6号艇の勝ち方</h4><table><tr><th>枠</th><th>レーサー</th>"
               "<th>逃し</th><th>差し</th><th>まくり</th><th>まくり差し</th><th>走</th></tr>")
    for i in range(1, len(infos)):
        t, name, cls = infos[i]
        s = STATS.get((t, i + 1))
        if s and s["n"]:
            n = s["n"]
            out.append("<tr>" + waku_cell(i + 1) + name_cell(name, cls) + pc(s["nigashi"], n)
                       + pc(s["sashi"], n, s["sashi"] / n >= 0.15)
                       + pc(s["makuri"], n, s["makuri"] / n >= 0.15)
                       + pc(s["makurasashi"], n, s["makurasashi"] / n >= 0.15)
                       + f'<td style="text-align:center">{n}</td></tr>')
        else:
            out.append("<tr>" + waku_cell(i + 1) + name_cell(name, cls) + "<td></td>" * 5 + "</tr>")
    out.append("</table>")
    return "".join(out)

PRED = {}
RESULT = {}

def get_result_html(jcd, rno, hd):
    try:
        r = requests.get(f"{BASE}/raceresult?rno={rno}&jcd={jcd}&hd={hd}", headers=UA, timeout=15).text
        tabs = pd.read_html(StringIO(r))
    except Exception:
        return ""
    got = {}
    for t in tabs:
        t = t.copy()
        t.columns = [str(c[-1]) if isinstance(c, tuple) else str(c) for c in t.columns]
        flat = " ".join(t.columns)
        if "着" in flat and ("レースタイム" in flat or "ボートレーサー" in flat) and "order" not in got:
            got["order"] = t
        elif "決まり手" in flat and "kim" not in got:
            got["kim"] = t
        elif "勝式" in flat and "pay" not in got:
            try:
                t["勝式"] = t["勝式"].ffill()
                t = t[t["勝式"].astype(str).isin(["3連単", "2連単"])]
            except Exception:
                t = t.head(8)
            got["pay"] = t
    if "order" not in got:
        return ""
    if "pay" in got:
        for _, row in got["pay"].iterrows():
            tx = " ".join(str(v) for v in row.values)
            if "3連単" in tx:
                m = re.search(r"([1-6])\s*[-=－ー]\s*([1-6])\s*[-=－ー]\s*([1-6])", tx)
                if m:
                    RESULT[(hd, jcd, rno)] = tuple(int(x) for x in m.groups())
                break
    out = ["<h4>結果</h4>"]
    for k in ("order", "kim", "pay"):
        if k in got:
            out.append("<div class='sc'>" + got[k].fillna("").to_html(index=False, border=0) + "</div>")
    return "".join(out)

W = {"sum": 40, "atk": 15, "sas": 15, "vul": 12, "win": 10, "st": 8}
W_LABEL = {"sum": "SUM", "atk": "捲り", "sas": "差し", "vul": "負け方", "win": "勝率", "st": "ST"}

def clean(x):
    return x if isinstance(x, (int, float)) and x == x else None

def norm(vals, high=True):
    nums = [v for v in vals if v is not None]
    if len(nums) < 2:
        return [0.5] * len(vals)
    lo, hi = min(nums), max(nums)
    if hi == lo:
        return [0.5] * len(vals)
    return [0.5 if v is None else ((v - lo) / (hi - lo) if high else (hi - v) / (hi - lo)) for v in vals]

def kim_parts(infos):
    n = len(infos)
    atk, sas, vul = [0.5] * n, [0.5] * n, [0.5] * n
    v1 = None
    for i, (t, _, _) in enumerate(infos):
        s = STATS.get((t, i + 1)) if t else None
        if not s or s["n"] < 5:
            continue
        N = s["n"]
        if i == 0:
            sc = min(1.0, s["nige"] / N / 0.7)
            atk[i] = sas[i] = sc
            v1 = (s["sasare"] + s["makurare"] + s["makurasashi_l"]) / N
        else:
            atk[i] = min(1.0, s["makuri"] / N / 0.2)
            sas[i] = min(1.0, (s["sashi"] + s["makurasashi"]) / N / 0.25)
    if v1 is not None:
        V = min(1.0, v1 / 0.5)
        vul[0] = 1 - V
        for i in range(1, n):
            if i == 1:
                vul[i] = V * sas[i]
            elif i in (2, 3):
                vul[i] = V * atk[i]
            else:
                vul[i] = V * 0.5 * max(atk[i], sas[i])
    return atk, sas, vul

def make_index(infos, sum_d, wins, sts):
    n = len(infos)
    sumn, winn, stn = norm(sum_d, True), norm(wins, True), norm(sts, False)
    atk, sas, vul = kim_parts(infos)
    idx, parts = [], []
    for i in range(n):
        p = {"sum": sumn[i], "atk": atk[i], "sas": sas[i], "vul": vul[i], "win": winn[i], "st": stn[i]}
        parts.append(p)
        idx.append(sum(W[k] * p[k] for k in W))
    return idx, parts

def trifecta(idx, T=4.0, top=6):
    s = [math.exp(T * x / 100) for x in idx]
    tot = sum(s)
    p = [x / tot for x in s]
    res = []
    if len(p) < 3:
        return p, res
    for a, b, c in itertools.permutations(range(len(p)), 3):
        pr = p[a] * (p[b] / (1 - p[a])) * (p[c] / (1 - p[a] - p[b]))
        res.append((pr, (a + 1, b + 1, c + 1)))
    res.sort(reverse=True)
    return p, res[:top]

def index_html(infos, idx, parts):
    p, tops = trifecta(idx)
    st = rank_style([-x for x in idx])
    head = "".join(f"<th>{W_LABEL[k]}<br><span style='font-size:10px'>配点{W[k]}</span></th>" for k in W)
    rows = [f"<tr><th>枠</th><th>レーサー</th><th>指数</th>{head}<th>1着目安</th></tr>"]
    for i, (t, name, cls) in enumerate(infos):
        cells = "".join(f'<td style="text-align:center">{parts[i][k] * 100:.0f}</td>' for k in W)
        rows.append("<tr>" + waku_cell(i + 1) + name_cell(name, cls)
                    + f'<td style="text-align:center;font-size:16px;font-weight:bold;{st[i]}">{idx[i]:.1f}</td>'
                    + cells + f'<td style="text-align:center">{p[i] * 100:.0f}%</td></tr>')
    chips = "".join(
        f'<span style="display:inline-block;margin:3px;padding:6px 10px;background:#fff3cd;border-radius:8px;font-size:15px">'
        f'<b>{a}-{b}-{c}</b> <span style="font-size:11px;color:#666">{pr * 100:.1f}%</span></span>'
        for pr, (a, b, c) in tops)
    return ("<h4>指数(独自計算)</h4><div class='sc'><table>" + "".join(rows) + "</table></div>"
            "<h4>当たりそうな出目(3連単 上位6)</h4>" + chips +
            "<p style='font-size:11px;color:#666'>指数から作った目安で、当たりやすさの保証ではありません。"
            "過去の結果での検証は、まだしていません。</p>")

AX_BONUS, AX_GAMMA = 1.5, 1.0
CLS_W = {"A1": 1.25, "A2": 1.1, "B1": 1.0, "B2": 0.9}
CLS_SC = {"A1": 3, "A2": 2, "B1": 1, "B2": 0}
CLS_PAIR = 0.05
PRED2 = {}

def cnts_of(combo, n):
    return [sum(1 for sums, avg in combo
                if sums[i] is not None and avg is not None and avg - sums[i] > 0)
            for i in range(n)]

def axis_bets(idx, cnts, clss, top=6):
    p, _ = trifecta(idx)
    n = len(p)
    axis = [i for i in range(n) if cnts[i] >= 2]
    if len(axis) < 2 or n < 3:
        return axis, []
    avg = 1.0 / n
    w = []
    for i in range(n):
        f = (p[i] / avg) ** AX_GAMMA if p[i] > avg else 1.0
        w.append(p[i] * f * (AX_BONUS if i in axis else 1.0) * CLS_W.get(clss[i], 1.0))
    tot = sum(w)
    q = [x / tot for x in w]
    sc = [CLS_SC.get(c, 1) for c in clss]
    res = []
    for a, b, c in itertools.permutations(range(n), 3):
        if sum(1 for x in (a, b, c) if x in axis) < 2:
            continue
        pr = q[a] * (q[b] / (1 - q[a])) * (q[c] / (1 - q[a] - q[b]))
        for x, y in ((a, b), (a, c), (b, c)):
            pr *= max(0.5, 1.0 + CLS_PAIR * (sc[x] - sc[y]))
        res.append((pr, (a + 1, b + 1, c + 1)))
    res.sort(reverse=True)
    return axis, res[:top]

def axis_html(jcd, rno, hd, idx, cnts, clss):
    axis, tops = axis_bets(idx, cnts, clss)
    if not tops:
        return "<h4>SUM軸の買い目</h4><p style='font-size:12px;color:#666'>SUMがプラスの艇が2艇以上ない(またはSUMが未取得)ため、出していません。</p>"
    PRED2[(hd, jcd, rno)] = [t for _, t in tops]
    mark = ""
    r = RESULT.get((hd, jcd, rno))
    if r:
        mark = ' <b style="color:#c00">的中★</b>' if r in PRED2[(hd, jcd, rno)] else ' <span style="color:#888">(はずれ)</span>'
    chips = "".join(
        f'<span style="display:inline-block;margin:3px;padding:6px 10px;background:#dff5df;border-radius:8px;font-size:15px">'
        f'<b>{a}-{b}-{c}</b></span>' for _, (a, b, c) in tops)
    ax = "・".join(str(i + 1) for i in axis)
    return (f"<h4>SUM軸の買い目{mark}</h4><p style='font-size:13px'>軸: <b>{ax}号艇</b>"
            "(SUM3項目のうち2つ以上がプラスの艇)</p>" + chips +
            "<p style='font-size:11px;color:#666'>軸の艇を2艇以上含む出目から、そのレースの1着目安の平均より高い艇と、級が高い艇を重めに見て、6点に絞っています。検証はまだしていません。</p>")

def race_static(jcd, rno, hd):
    d = static_day(hd)
    r = d["races"].get(f"{jcd}_{rno}") if d else None
    if r:
        return [tuple(x) for x in r["infos"]], r["wins"], r["sts"]
    base = get_race(jcd, rno, hd)
    infos = [parse_info(base.iloc[i, 1]) for i in range(len(base))]
    return infos, [clean(x) for x in list(base["勝率"])], [clean(x) for x in list(base["平均ST"])]

def race_body(jcd, rno, hd):
    fb = POOL.submit(get_before, jcd, rno, hd)
    fo = POOL.submit(get_oriten, jcd, rno, hd)
    fr = POOL.submit(get_result_html, jcd, rno, hd)
    infos_all, wins_all, sts_all = race_static(jcd, rno, hd)
    try:
        bi = fb.result()
    except Exception:
        bi = pd.DataFrame([[""] * 4] * len(infos_all), columns=["展示タイム", "チルト", "プロペラ", "部品交換"])
    try:
        labels, ori = fo.result()
    except Exception:
        labels, ori = [], {}
    if len(labels) != 3:
        labels = ["一周", "まわり足", "直線"]
    all_labels = labels + ["展示"]
    n = min(len(infos_all), len(bi))
    infos = infos_all[:n]
    tm = [to_num(v) for v in bi["展示タイム"][:n]]
    cols = [[ori.get(i + 1, [None] * 3)[k] for i in range(n)] for k in range(3)] + [tm]
    cst = [rank_style(c) for c in cols[:3]]
    tst = rank_style(tm)

    combo, avg_lines, heads = [], [], []
    for items in COMBOS:
        label = "+".join(all_labels[k] for k in items)
        sums = []
        for i in range(n):
            vs = [cols[k][i] for k in items]
            sums.append(round(sum(vs), 2) if all(v is not None for v in vs) else None)
        valid = [s for s in sums if s is not None]
        avg = sum(valid) / len(valid) if valid else None
        combo.append((sums, avg))
        heads.append(f"SUM<br>{H.escape(label)}")
        if avg is not None:
            avg_lines.append(f"{label}: 平均 {avg:.2f}")

    th = ("<th>枠</th><th>レーサー</th>" + "".join(f"<th>{H.escape(h)}</th>" for h in labels + ["展示"])
          + "".join(f"<th>{c}</th>" for c in heads) + "<th>チルト</th><th>部品交換</th>")
    rows = [f"<tr>{th}</tr>"]
    for i in range(n):
        _, name, cls = infos[i]
        tds = [waku_cell(i + 1), name_cell(name, cls)]
        for k in range(3):
            v = cols[k][i]
            tds.append(f'<td style="text-align:center;font-size:15px;{cst[k][i]}">{"" if v is None else f"{v:.2f}"}</td>')
        tds.append(f'<td style="text-align:center;font-size:15px;{tst[i]}">{H.escape(str(bi.iloc[i]["展示タイム"]))}</td>')
        for sums, avg in combo:
            s = sums[i]
            if s is None or avg is None:
                tds.append("<td></td>")
                continue
            d = avg - s
            st = ("background:#b7f0b1;font-weight:bold" if d >= HILITE else
                  "background:#f9c9c9" if d <= -HILITE else "")
            tds.append(f'<td style="text-align:center;font-size:13px;{st}">{s:.2f}<br><b style="font-size:15px">{d:+.2f}</b></td>')
        tds.append(f'<td style="text-align:center">{H.escape(str(bi.iloc[i]["チルト"]))}</td>')
        tds.append(f'<td style="text-align:center">{H.escape(str(bi.iloc[i]["部品交換"]))}</td>')
        rows.append("<tr>" + "".join(tds) + "</tr>")
    info_p = f'<p style="font-size:12px">{" / ".join(avg_lines)}</p>' if avg_lines else ""
    sum_d = []
    for i in range(n):
        ds = [avg - sums[i] for sums, avg in combo if sums[i] is not None and avg is not None]
        sum_d.append(sum(ds) / len(ds) if ds else None)
    wins = [clean(x) for x in wins_all[:n]]
    sts = [clean(x) for x in sts_all[:n]]
    idx, parts = make_index(infos, sum_d, wins, sts)
    PRED[(hd, jcd, rno)] = [t for _, t in trifecta(idx)[1]]
    try:
        res_html = fr.result()
    except Exception:
        res_html = ""
    return (res_html + index_html(infos, idx, parts)
            + axis_html(jcd, rno, hd, idx, cnts_of(combo, n), [c for _, _, c in infos])
            + "<h4>SUM・展示</h4>" + info_p + "<div class='sc'><table>" + "".join(rows) + "</table></div>"
            + kimarite_html(infos) + recent_html(infos))

CSS = """<style>
body{font-family:sans-serif;margin:8px;font-size:14px}
a.btn{display:inline-block;margin:4px;padding:10px 14px;background:#e8f0fe;border-radius:8px;text-decoration:none;color:#123}
table{border-collapse:collapse;width:100%;font-size:12px;margin-bottom:12px}
th,td{border:1px solid #ccc;padding:3px;text-align:left}
th{background:#f3f3f3}
.sc{overflow-x:auto}
h4{margin:10px 0 2px}
</style>"""

def page(title, body):
    return (f'<!doctype html><html lang="ja"><head><meta charset="utf-8">'
            f'<meta name="viewport" content="width=device-width,initial-scale=1">'
            f'<title>{H.escape(title)}</title>{CSS}</head><body>{body}</body></html>')

def venues_today(hd):
    try:
        r = requests.get(f"{BASE}/index?hd={hd}", headers=UA, timeout=8).text
        found = []
        for j in re.findall(r"jcd=(\d{2})", r):
            if j in NAMES and j not in found:
                found.append(j)
        return found or list(NAMES)
    except Exception:
        return list(NAMES)

_hcache = {}

def held_today(hd):
    d = static_day(hd)
    if d and d.get("held"):
        return set(d["held"])
    c = _hcache.get(hd)
    if c and time.time() - c[0] < 300:
        return c[1]
    held = set()
    try:
        r = requests.get(f"{BASE}/index?hd={hd}", headers=UA, timeout=8).text
        for j in re.findall(r"(?:racelist|raceresult|beforeinfo|odds\w*)\?[^\"'<>\s]*?jcd=(\d{2})", r):
            if j in NAMES:
                held.add(j)
    except Exception:
        pass
    for (h_, j), (_, ts) in list(SCHED.items()):
        if h_ == hd and ts:
            held.add(j)
    for (h_, j, _r) in list(RESULT) + list(PRED):
        if h_ == hd:
            held.add(j)
    if held:
        _hcache[hd] = (time.time(), held)
    return held

_vcache = {}
_warmed = set()

def warm(jcd):
    hd = now().strftime("%Y%m%d")
    if static_day(hd):
        return
    for rno in range(1, 13):
        try:
            base = get_race(jcd, rno, hd)
            tobans = [parse_info(base.iloc[i, 1])[0] for i in range(len(base))]
            list(POOL.map(lambda t: get_recent(t) if t else None, tobans))
        except Exception:
            pass
        time.sleep(0.5)

@app.route("/ping")
def ping():
    return "ok"

SCHED = {}
SEM = threading.Semaphore(6)

def get_schedule(jcd, hd):
    d = static_day(hd)
    if d and d.get("sched", {}).get(jcd):
        return [tuple(x) for x in d["sched"][jcd]]
    c = SCHED.get((hd, jcd))
    if c and time.time() - c[0] < (21600 if c[1] else 15):
        return c[1]
    res = []
    old = c[1] if c else []
    try:
        with SEM:
            t = requests.get(f"{BASE}/raceindex?jcd={jcd}&hd={hd}", headers=UA, timeout=(5, 20)).text
        txt = re.sub(r"<[^>]+>", " ", t)
        txt = re.sub(r"\s+", " ", txt)
        i = txt.find("締切予定時刻")
        seg = txt[i:i + 12000] if i >= 0 else txt[:12000]
        times = [(int(a), int(b)) for a, b in re.findall(r"(?<![\d:])([01]?\d|2[0-3]):([0-5]\d)(?![\d:])", seg)][:12]
        if len(times) == 12 and times == sorted(times):
            res = times
    except Exception:
        res = []
    if not res and old:
        res = old
    SCHED[(hd, jcd)] = (time.time(), res)
    return res

def get_venues(hd):
    c = _vcache.get(hd)
    if not c or time.time() - c[0] > 1800:
        c = (time.time(), venues_today(hd))
        _vcache[hd] = c
    return c[1]

def upcoming(hd, n=5, budget=18):
    d = static_day(hd)
    vs = sorted(d["held"]) if d and d.get("held") else get_venues(hd)
    futs = [(j, POOL.submit(get_schedule, j, hd)) for j in vs]
    wait([f for _, f in futs], timeout=budget)
    scheds = [(j, f.result() if f.done() else []) for j, f in futs]
    cur = now()
    cm = cur.hour * 60 + cur.minute
    items, past = [], []
    for j, ts in scheds:
        for k, (h, m) in enumerate(ts):
            tm = h
