import os, re, time, threading, unicodedata, datetime as dt, html as H
from io import StringIO
from concurrent.futures import ThreadPoolExecutor
import requests, pandas as pd
from flask import Flask, request, abort

app = Flask(__name__)
POOL = ThreadPoolExecutor(max_workers=8)
ACCESS_KEY = os.environ.get("ACCESS_KEY", "")
JST = dt.timezone(dt.timedelta(hours=9))
UA = {"User-Agent": "personal-use-script"}
BASE = "https://www.boatrace.jp/owpc/pc/race"
RACER = "https://www.boatrace.jp/owpc/pc/data/racersearch"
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

def get_race(jcd, rno, hd):
    r = requests.get(f"{BASE}/racelist?rno={rno}&jcd={jcd}&hd={hd}", headers=UA, timeout=15).text
    df = pd.read_html(StringIO(r))[1].iloc[::4]
    df = df.iloc[:, [0, 2, 3, 4, 5, 6, 7, -1]]
    df.columns = ["枠", "選手", "FL平均ST", "全国", "当地", "モーター", "ボート", "他レース"]
    return df.fillna("").reset_index(drop=True)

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

RECENT = {}

def parse_results(s):
    s = unicodedata.normalize("NFKC", str(s))
    return [c for c in s if c in "123456" or c in DNF]

def get_recent(toban):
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

def race_body(jcd, rno, hd):
    fb = POOL.submit(get_before, jcd, rno, hd)
    fo = POOL.submit(get_oriten, jcd, rno, hd)
    base = get_race(jcd, rno, hd)
    try:
        bi = fb.result()
    except Exception:
        bi = pd.DataFrame([[""] * 4] * len(base), columns=["展示タイム", "チルト", "プロペラ", "部品交換"])
    try:
        labels, ori = fo.result()
    except Exception:
        labels, ori = [], {}
    if len(labels) != 3:
        labels = ["一周", "まわり足", "直線"]
    all_labels = labels + ["展示"]
    n = min(len(base), len(bi))
    infos = [parse_info(base.iloc[i, 1]) for i in range(n)]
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
    return (info_p + "<div class='sc'><table>" + "".join(rows) + "</table></div>"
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
        r = requests.get(f"{BASE}/index?hd={hd}", headers=UA, timeout=15).text
        found = []
        for j in re.findall(r"jcd=(\d{2})", r):
            if j in NAMES and j not in found:
                found.append(j)
        return found or list(NAMES)
    except Exception:
        return list(NAMES)

_vcache = {}
_warmed = set()

def warm(jcd):
    hd = now().strftime("%Y%m%d")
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

@app.route("/")
def index():
    hd = now().strftime("%Y%m%d")
    c = _vcache.get(hd)
    if not c or time.time() - c[0] > 1800:
        c = (time.time(), venues_today(hd))
        _vcache[hd] = c
    btns = "".join(f'<a class="btn" href="/v/{j}">{NAMES[j]}</a>' for j in c[1])
    return page("開催場", f"<h2>{hd} 開催場</h2>{btns}")

@app.route("/v/<jcd>")
def venue(jcd):
    if jcd not in NAMES:
        abort(404)
    wk = (jcd, now().strftime("%Y%m%d"))
    if wk not in _warmed:
        _warmed.add(wk)
        threading.Thread(target=warm, args=(jcd,), daemon=True).start()
    btns = "".join(f'<a class="btn" href="/r/{jcd}/{i}">{i}R</a>' for i in range(1, 13))
    return page(NAMES[jcd], f'<p><a href="/">← 開催場</a></p><h2>{NAMES[jcd]}</h2>{btns}')

_rcache = {}

@app.route("/r/<jcd>/<int:rno>")
def race(jcd, rno):
    if jcd not in NAMES or not 1 <= rno <= 12:
        abort(404)
    hd = now().strftime("%Y%m%d")
    key = (hd, jcd, rno)
    c = _rcache.get(key)
    if not c or time.time() - c[0] > 60:
        try:
            body = race_body(jcd, rno, hd)
        except Exception as e:
            body = f"<p>取得失敗: {H.escape(str(e))}</p>"
        c = (time.time(), body)
        _rcache[key] = c
    nav = (f'<p><a href="/v/{jcd}">← {NAMES[jcd]}</a> '
           + (f'<a class="btn" href="/r/{jcd}/{rno - 1}">前R</a>' if rno > 1 else "")
           + f'<a class="btn" href="/r/{jcd}/{rno}">更新</a>'
           + (f'<a class="btn" href="/r/{jcd}/{rno + 1}">次R</a>' if rno < 12 else "") + "</p>")
    stamp = dt.datetime.fromtimestamp(c[0], JST).strftime("%H:%M:%S")
    return page(f"{NAMES[jcd]} {rno}R",
                f"{nav}<h3>{NAMES[jcd]} {rno}R <span style='font-size:12px'>取得 {stamp}</span></h3>{c[1]}")
