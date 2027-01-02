import os, re, time, math, json, itertools, threading, unicodedata, datetime as dt, html as H
from io import StringIO
from concurrent.futures import ThreadPoolExecutor, wait
import requests, pandas as pd
from flask import Flask, request, abort
try:
    from odds3t import fetch_odds, ev_rows
except Exception:  # odds3tが無い環境でもアプリ自体は動かす
    fetch_odds = ev_rows = None

app = Flask(__name__)
POOL = ThreadPoolExecutor(max_workers=8)
ACCESS_KEY = os.environ.get("ACCESS_KEY", "")
JST = dt.timezone(dt.timedelta(hours=9))
# 公式サイト(Akamai)は素のスクリプトUAを403で弾くことがあるためブラウザUAを使う
UA = {"User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
                    "AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.0 Safari/605.1.15",
      "Accept-Language": "ja"}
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

# 選手×進入コース統計 (fetch_history.py が公式Kファイルから生成する stats.json)
COUNT_FIELDS = ["n", "w1", "w2", "w3", "nige", "sashi", "makuri", "makurasashi",
                "nuki", "megumare", "lose_sashi", "lose_makuri",
                "lose_makurasashi", "st_sum", "st_n"]
PRIOR = 30.0  # 平滑化の疑似カウント(事前分布の強さ)
STATS = {}          # toban -> {"name":..., "course": {course: {window: counts}}}
COURSE_BASE = {}    # course -> counts (直近1年)
VENUE_COURSE = {}   # jcd -> {course: counts}
STATS_META = {}

def load_stats():
    global STATS, COURSE_BASE, VENUE_COURSE, STATS_META, COUNT_FIELDS
    here = os.path.dirname(os.path.abspath(__file__))
    for path in (os.path.join(here, "stats.json"), "stats.json"):
        if not os.path.exists(path):
            continue
        try:
            with open(path, encoding="utf-8") as fh:
                d = json.load(fh)
            STATS = d.get("players", {})
            COURSE_BASE = d.get("course_base", {})
            VENUE_COURSE = d.get("venue_course", {})
            STATS_META = d.get("meta", {})
            if STATS_META.get("count_fields"):
                COUNT_FIELDS = STATS_META["count_fields"]
            print("stats loaded", STATS_META.get("end"), len(STATS), "players")
            return
        except Exception as e:
            print("stats load failed", e)
    print("stats.json not found (決まり手/コース統計は空)")

load_stats()

def cnt_dict(counts):
    return dict(zip(COUNT_FIELDS, counts)) if counts else None

def base_counts(course, jcd=None):
    """基準率の元カウント。場×コースがあればそれ、無ければ全体×コース。"""
    if jcd and VENUE_COURSE.get(jcd, {}).get(str(course)):
        return cnt_dict(VENUE_COURSE[jcd][str(course)])
    return cnt_dict(COURSE_BASE.get(str(course)))

def player_counts(toban, course, window="y1"):
    p = STATS.get(toban or "", {})
    return cnt_dict(p.get("course", {}).get(str(course), {}).get(window))

def smooth_rate(count, n, base_rate, prior=PRIOR):
    """Beta事前分布相当の平滑化。nが小さいほど基準率に寄る。"""
    if base_rate is None:
        return count / n if n else None
    return (count + prior * base_rate) / (n + prior)

def field_rate(counts, base, field):
    """countsのfield率を、baseの同field率で平滑化して返す。counts無しは基準率。"""
    if not base or not base.get("n"):
        return counts[field] / counts["n"] if counts and counts.get("n") else None
    br = base[field] / base["n"]
    if not counts:
        return br
    return smooth_rate(counts[field], counts["n"], br)

def avg_st(counts, base):
    """平均ST。選手のst_nが少ない場合は基準(場×コース)に寄せる。"""
    vals = []
    if counts and counts.get("st_n"):
        vals.append((counts["st_sum"], counts["st_n"]))
    if base and base.get("st_n"):
        vals.append((base["st_sum"] / base["st_n"] * PRIOR, PRIOR))
    if not vals:
        return None
    return sum(v for v, _ in vals) / sum(n for _, n in vals)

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

def pc_rate(rate, count, n, hi=False):
    if rate is None:
        return "<td></td>"
    st = "background:#fbefa0;font-weight:bold;" if hi else ""
    sub = f"{count}/{n}" if n else "基準率"
    return (f'<td style="text-align:center;{st}">{rate * 100:.1f}%'
            f'<br><span style="color:#888;font-size:11px">({sub})</span></td>')

def kimarite_html(infos, jcd=None):
    """選手×想定コース(=枠番)の過去1年統計。率は場×コース基準率で平滑化。"""
    if not STATS:
        return ""
    meta = STATS_META.get("windows", {}).get("y1", {})
    period = f'{meta.get("since", "")}〜{meta.get("until", "")}' if meta else "直近1年"
    out = [f"<h4>コース別成績・決まり手(想定コース=枠番、{period}、平滑化済み)</h4>"]
    # 1コース
    out.append("<table><tr><th>枠</th><th>レーサー</th><th>走数</th><th>1着率</th>"
               "<th>2連対率</th><th>平均ST</th><th>逃げ</th><th>差され</th>"
               "<th>まくられ</th><th>まくり差され</th></tr>")
    for i in (0,):
        if i >= len(infos):
            break
        t, name, cls = infos[i]
        c, base = player_counts(t, 1), base_counts(1, jcd)
        n = c["n"] if c else 0
        st = avg_st(c, base)
        cells = [waku_cell(1), name_cell(name, cls),
                 f'<td style="text-align:center">{n}</td>',
                 pc_rate(field_rate(c, base, "w1"), c["w1"] if c else 0, n),
                 pc_rate(smooth_rate((c["w1"] + c["w2"]) if c else 0, n,
                                     (base["w1"] + base["w2"]) / base["n"] if base and base["n"] else None),
                         (c["w1"] + c["w2"]) if c else 0, n),
                 f'<td style="text-align:center">{"" if st is None else f"{st:.2f}"}</td>']
        for f in ("nige", "lose_sashi", "lose_makuri", "lose_makurasashi"):
            r = field_rate(c, base, f)
            cells.append(pc_rate(r, c[f] if c else 0, n, r is not None and r >= 0.15))
        out.append("<tr>" + "".join(cells) + "</tr>")
    out.append("</table><table><tr><th>枠</th><th>レーサー</th><th>走数</th><th>1着率</th>"
               "<th>2連対率</th><th>平均ST</th><th>差し</th><th>まくり</th><th>まくり差し</th></tr>")
    for i in range(1, len(infos)):
        t, name, cls = infos[i]
        course = i + 1
        c, base = player_counts(t, course), base_counts(course, jcd)
        n = c["n"] if c else 0
        st = avg_st(c, base)
        cells = [waku_cell(course), name_cell(name, cls),
                 f'<td style="text-align:center">{n}</td>',
                 pc_rate(field_rate(c, base, "w1"), c["w1"] if c else 0, n),
                 pc_rate(smooth_rate((c["w1"] + c["w2"]) if c else 0, n,
                                     (base["w1"] + base["w2"]) / base["n"] if base and base["n"] else None),
                         (c["w1"] + c["w2"]) if c else 0, n),
                 f'<td style="text-align:center">{"" if st is None else f"{st:.2f}"}</td>']
        for f in ("sashi", "makuri", "makurasashi"):
            r = field_rate(c, base, f)
            cells.append(pc_rate(r, c[f] if c else 0, n, r is not None and r >= 0.15))
        out.append("<tr>" + "".join(cells) + "</tr>")
    out.append("</table><p style='font-size:11px;color:#666'>進入コース基準の集計を枠番に当てはめています。"
               "前づけ等で実際の進入が変わると当てはまりません。率は走数が少ないほど場×コースの平均に寄せてあります"
               "(括弧内は実績の回数/走数)。</p>")
    return "".join(out)

# 攻め方データ (build_attack.py が公式Kファイルから生成する attack.json)
# 選手×場×枠の決まり手内訳・前づけ傾向・平均進入コース・平均ST
ATTACK = {}
ATTACK_BASE = {}
ATTACK_FIELDS = []
ATTACK_META = {}

def load_attack():
    global ATTACK, ATTACK_BASE, ATTACK_FIELDS, ATTACK_META
    here = os.path.dirname(os.path.abspath(__file__))
    for path in (os.path.join(here, "attack.json"), "attack.json"):
        if not os.path.exists(path):
            continue
        try:
            with open(path, encoding="utf-8") as fh:
                d = json.load(fh)
            ATTACK = d.get("players", {})
            ATTACK_BASE = d.get("venue_waku", {})
            ATTACK_META = d.get("meta", {})
            ATTACK_FIELDS = ATTACK_META.get("fields", [])
            print("attack loaded", ATTACK_META.get("to"), len(ATTACK), "players")
            return
        except Exception as e:
            print("attack load failed", e)
    print("attack.json not found (攻め方は空)")

load_attack()

def attack_counts(toban, jcd, waku):
    c = (ATTACK.get(toban or "", {}).get("venue", {}).get(jcd or "", {})
         .get(str(waku)))
    return dict(zip(ATTACK_FIELDS, c)) if c else None

def attack_base(jcd, waku):
    c = ATTACK_BASE.get(jcd or "", {}).get(str(waku))
    return dict(zip(ATTACK_FIELDS, c)) if c else None

def attack_html(infos, jcd=None):
    """この場・この枠での攻め方。率は場×枠平均で平滑化、突出は強調。"""
    if not ATTACK or not jcd:
        return ""
    period = f'{ATTACK_META.get("from", "")}〜{ATTACK_META.get("to", "")}'
    out = [f"<h4>攻め方(この場・この枠、{period}、平滑化済み)</h4>"]
    out.append("<div class='sc'><table><tr><th>枠</th><th>レーサー</th><th>走数</th>"
               "<th>1着率</th><th>2連対率</th><th>逃げ</th><th>差し</th><th>まくり</th>"
               "<th>まくり差し</th><th>抜き</th><th>前づけ率</th><th>平均進入</th>"
               "<th>平均ST</th><th>特徴</th></tr>")
    for i, (t, name, cls) in enumerate(infos):
        waku = i + 1
        c, base = attack_counts(t, jcd, waku), attack_base(jcd, waku)
        n = c["n"] if c else 0
        def rate(field):
            return field_rate(c, base, field)
        def standout(field, label):
            # 実績率が場平均の1.8倍以上かつ走数15以上で特徴として挙げる
            if not c or n < 15 or not base or not base.get("n"):
                return None
            br = base[field] / base["n"]
            r = c[field] / n if n else 0
            if br >= 0.02 and r >= br * 1.8 and c[field] >= 3:
                return f"{label}{r * 100:.0f}%(場平均{br * 100:.0f}%)"
            return None
        feats = [x for x in (standout("makuri", "まくり"),
                             standout("sashi", "差し"),
                             standout("makurasashi", "まくり差し"),
                             standout("nige", "逃げ"),
                             standout("maezuke", "前づけ")) if x]
        st = avg_st(c, base)
        avg_course = None
        if c and n:
            avg_course = (c["course_sum"] + PRIOR * (base["course_sum"] / base["n"]
                          if base and base.get("n") else waku)) / (n + PRIOR)
        cells = [waku_cell(waku), name_cell(name, cls),
                 f'<td style="text-align:center">{n}</td>',
                 pc_rate(rate("w1"), c["w1"] if c else 0, n),
                 pc_rate(smooth_rate((c["w1"] + c["w2"]) if c else 0, n,
                                     (base["w1"] + base["w2"]) / base["n"]
                                     if base and base.get("n") else None),
                         (c["w1"] + c["w2"]) if c else 0, n)]
        for f in ("nige", "sashi", "makuri", "makurasashi", "nuki", "maezuke"):
            r = rate(f)
            cells.append(pc_rate(r, c[f] if c else 0, n,
                                 standout(f, f) is not None))
        cells.append(f'<td style="text-align:center">'
                     f'{"" if avg_course is None else f"{avg_course:.2f}"}</td>')
        cells.append(f'<td style="text-align:center">'
                     f'{"" if st is None else f"{st:.2f}"}</td>')
        cells.append(f'<td style="font-size:11px">{" / ".join(feats)}</td>')
        out.append("<tr>" + "".join(cells) + "</tr>")
    out.append("</table></div><p style='font-size:11px;color:#666'>"
               "枠基準の集計です(その枠からどう勝つか・前づけするか)。"
               "率は走数が少ないほど場×枠の平均に寄せてあります(括弧内は実績回数/走数)。"
               "特徴は実績率が場平均の1.8倍以上・走数15以上のものだけ挙げています。</p>")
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

def kim_parts(infos, jcd=None):
    """平滑化済みコース統計から捲り/差し/1号艇の負けやすさスコアを作る。"""
    n = len(infos)
    atk, sas, vul = [0.5] * n, [0.5] * n, [0.5] * n
    if not STATS:
        return atk, sas, vul
    v1 = None
    for i, (t, _, _) in enumerate(infos):
        course = i + 1
        c, base = player_counts(t, course), base_counts(course, jcd)
        if i == 0:
            r = field_rate(c, base, "nige")
            if r is not None:
                atk[i] = sas[i] = min(1.0, r / 0.7)
            lose = sum((c[f] if c else 0) for f in ("lose_sashi", "lose_makuri", "lose_makurasashi"))
            base_lose = None
            if base and base.get("n"):
                base_lose = sum(base[f] for f in ("lose_sashi", "lose_makuri", "lose_makurasashi")) / base["n"]
            v1 = smooth_rate(lose, c["n"] if c else 0, base_lose)
        else:
            r = field_rate(c, base, "makuri")
            if r is not None:
                atk[i] = min(1.0, r / 0.2)
            cnt = (c["sashi"] + c["makurasashi"]) if c else 0
            br = None
            if base and base.get("n"):
                br = (base["sashi"] + base["makurasashi"]) / base["n"]
            r2 = smooth_rate(cnt, c["n"] if c else 0, br)
            if r2 is not None:
                sas[i] = min(1.0, r2 / 0.25)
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

def make_index(infos, sum_d, wins, sts, jcd=None):
    n = len(infos)
    sumn, winn, stn = norm(sum_d, True), norm(wins, True), norm(sts, False)
    atk, sas, vul = kim_parts(infos, jcd)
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
    return p, (res if top is None else res[:top])

def chip_ev(combo, pr, odds):
    if not odds or combo not in odds:
        return ''
    ev = pr * odds[combo]
    return (f' <span style="font-size:11px;color:#666">オッズ{odds[combo]:.1f} '
            f'EV{ev:.2f}</span>')

def index_html(infos, idx, parts, odds=None):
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
        f'<b>{a}-{b}-{c}</b> <span style="font-size:11px;color:#666">{pr * 100:.1f}%</span>'
        f'{chip_ev((a, b, c), pr, odds)}</span>'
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

def axis_html(jcd, rno, hd, idx, cnts, clss, odds=None):
    axis, tops = axis_bets(idx, cnts, clss)
    if not tops:
        return "<h4>SUM軸の買い目</h4><p style='font-size:12px;color:#666'>SUMがプラスの艇が2艇以上ない(またはSUMが未取得)ため、出していません。</p>"
    PRED2[(hd, jcd, rno)] = [t for _, t in tops]
    mark = ""
    r = RESULT.get((hd, jcd, rno))
    if r:
        mark = ' <b style="color:#c00">的中★</b>' if r in PRED2[(hd, jcd, rno)] else ' <span style="color:#888">(はずれ)</span>'
    probs = {combo: pr for pr, combo in trifecta(idx, top=None)[1]}
    chips = "".join(
        f'<span style="display:inline-block;margin:3px;padding:6px 10px;background:#dff5df;border-radius:8px;font-size:15px">'
        f'<b>{a}-{b}-{c}</b>{chip_ev((a, b, c), probs.get((a, b, c), 0), odds)}</span>'
        for _, (a, b, c) in tops)
    ax = "・".join(str(i + 1) for i in axis)
    return (f"<h4>SUM軸の買い目{mark}</h4><p style='font-size:13px'>軸: <b>{ax}号艇</b>"
            "(SUM3項目のうち2つ以上がプラスの艇)</p>" + chips +
            "<p style='font-size:11px;color:#666'>軸の艇を2艇以上含む出目から、そのレースの1着目安の平均より高い艇と、級が高い艇を重めに見て、6点に絞っています。検証はまだしていません。</p>")

ODDS_CACHE = {}

def get_odds_cached(jcd, rno, hd):
    """3連単オッズ {(a,b,c): odds}。失敗時は{}。当日60秒/過去日1時間キャッシュ。"""
    if fetch_odds is None:
        return {}
    key = (hd, jcd, rno)
    ttl = 60 if hd >= now().strftime("%Y%m%d") else 3600
    hit = ODDS_CACHE.get(key)
    if hit and time.time() - hit[0] < ttl:
        return hit[1]
    try:
        odds = fetch_odds(jcd, rno, hd)
    except Exception as e:
        print("odds fetch failed", jcd, rno, hd, e)
        odds = hit[1] if hit else {}
    ODDS_CACHE[key] = (time.time(), odds)
    return odds

def ev_html(idx, odds, top=10):
    """指数由来の全120通り確率 × オッズ = EV の上位表。"""
    if not odds or ev_rows is None:
        return ("<h4>期待値(EV)</h4><p style='font-size:12px;color:#666'>"
                "オッズを取得できませんでした。</p>")
    probs = {combo: pr for pr, combo in trifecta(idx, top=None)[1]}
    rows = ev_rows(probs, odds)[:top]
    if not rows:
        return ""
    trs = ["<tr><th>買い目</th><th>確率(指数由来)</th><th>オッズ</th><th>EV</th></tr>"]
    for (a, b, c), pr, od, ev in rows:
        st = "background:#ffe3a3;font-weight:bold" if ev >= 1.0 else ""
        trs.append(f'<tr style="{st}"><td style="text-align:center"><b>{a}-{b}-{c}</b></td>'
                   f'<td style="text-align:center">{pr * 100:.1f}%</td>'
                   f'<td style="text-align:center">{od:.1f}</td>'
                   f'<td style="text-align:center">{ev:.2f}</td></tr>')
    return ("<h4>期待値(EV)上位</h4><table>" + "".join(trs) + "</table>"
            "<p style='font-size:11px;color:#666'>EV=指数から作った確率×オッズ。"
            "確率の較正・回収率の検証はまだしていないので、EV1.0超え=買い、ではありません。</p>")


def sum_head_html(sum_d, combo):
    """1号艇以外のSUM合計最高艇(=YukiのSUM買い方の頭候補)と差し傾向メモ。"""
    cand = [(sum_d[i], i + 1) for i in range(1, len(sum_d)) if sum_d[i] is not None]
    if not cand:
        return ""
    cand.sort(reverse=True)
    best, boat = cand[0]
    second = cand[1][0] if len(cand) > 1 else None
    gap = f"、次点との差{best - second:+.2f}" if second is not None else ""
    note = ""
    # combo[2] は 直線+展示 のSUM。2号艇が全艇最良なら差し傾向メモ
    if len(combo) > 2:
        sums, avg = combo[2]
        diffs = [(avg - sums[i], i + 1) for i in range(len(sums))
                 if sums[i] is not None and avg is not None]
        if diffs and max(diffs)[1] == 2:
            note = " / 2号艇の直線+展示SUMが最良(差し傾向)"
    return (f"<p style='font-size:13px'>SUM頭候補: <b>{boat}号艇</b>"
            f"(1号艇以外でSUM合計最高 {best:+.2f}{gap}){note}</p>")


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
    fod = POOL.submit(get_odds_cached, jcd, rno, hd)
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
    idx, parts = make_index(infos, sum_d, wins, sts, jcd)
    PRED[(hd, jcd, rno)] = [t for _, t in trifecta(idx)[1]]
    try:
        res_html = fr.result()
    except Exception:
        res_html = ""
    try:
        odds = fod.result()
    except Exception:
        odds = {}
    return (res_html + index_html(infos, idx, parts, odds)
            + axis_html(jcd, rno, hd, idx, cnts_of(combo, n), [c for _, _, c in infos], odds)
            + ev_html(idx, odds)
            + "<h4>SUM・展示</h4>" + sum_head_html(sum_d, combo) + info_p + "<div class='sc'><table>" + "".join(rows) + "</table></div>"
            + kimarite_html(infos, jcd) + attack_html(infos, jcd)
            + recent_html(infos))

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
            tm = h * 60 + m
            (items if tm >= cm - 2 else past).append((tm, j, k + 1))
    items.sort()
    past.sort(reverse=True)
    return items[:n], cm, sum(1 for _, ts in scheds if ts), len(scheds), past

@app.route("/")
def index():
    hd = now().strftime("%Y%m%d")
    held = held_today(hd)
    btns = "".join(
        f'<a class="btn" style="{"background:#f8b4b4;color:#7a0000;font-weight:bold" if j in held else ""}" href="/v/{j}">{NAMES[j]}</a>'
        for j in get_venues(hd))
    legend = '<p style="font-size:12px;color:#7a0000">赤色=今日開催している場</p>' if held else ""
    near = ('<div id="near"><p style="color:#888">近いレースを読み込み中…</p></div>'
            '<script>fetch("/near").then(function(r){return r.text()}).then(function(t){'
            'document.getElementById("near").innerHTML=t}).catch(function(){'
            'document.getElementById("near").innerHTML="取得できませんでした"})</script>')
    return page("開催場", f"<h2>近いレース</h2>{near}<h2>{hd} 開催場</h2>{legend}{btns}")

@app.route("/near")
def near():
    hd = now().strftime("%Y%m%d")
    items, cm, ok, total, past = upcoming(hd)
    for _, j, r in items:
        c = _rcache.get((hd, j, r))
        if not c or time.time() - c[0] > 120:
            refresh_async(j, r, hd)
    rows = "".join(
        f'<a class="btn" style="display:block" href="/r/{j}/{r}"><b>{tm // 60:02d}:{tm % 60:02d}</b> '
        f'{NAMES[j]} {r}R <span style="color:#666">(あと{max(tm - cm, 0)}分)</span></a>'
        for tm, j, r in items) or "<p>近い時間のレースが見つかりません。</p>"
    fin = {(j, r): tm for tm, j, r in past}
    for (h_, j, r) in list(RESULT):
        if h_ == hd:
            fin.setdefault((j, r), 0)
    hits, bv = [], {}
    for (j, r), tm in sorted(fin.items(), key=lambda x: (x[0][0], x[0][1])):
        k = (hd, j, r)
        hit = k in PRED and k in RESULT and RESULT[k] in PRED[k]
        if hit:
            hits.append((tm, j, r, RESULT[k]))
        bv.setdefault(j, []).append((r, hit, k in PRED and k in RESULT))
    todo = 0
    if not _rbusy and not items:
        for tm, j, r in sorted(past, reverse=True):
            if (hd, j, r) not in PRED and todo < 1:
                refresh_async(j, r, hd)
                todo += 1
    hrow = "".join(
        f'<a class="btn" style="display:block;background:#ffe3a3" href="/r/{j}/{r}"><b>★ {NAMES[j]} {r}R</b> '
        f'<span style="color:#444">結果 {res[0]}-{res[1]}-{res[2]}(候補6点に入っていた)</span></a>'
        for tm, j, r, res in sorted(hits, key=lambda x: (x[0], x[1], x[2]), reverse=True))
    checked = sum(1 for _, v in bv.items() for _, _, c in v if c)
    allp = sum(len(v) for v in bv.values())
    prow = ""
    if allp:
        prow = (f"<h3>独自候補が的中したレース</h3>" + (hrow or "<p>今のところ、確認できた範囲では、ありません。</p>")
                + f'<p style="font-size:11px;color:#888">判定できた終了レース: {checked}/{allp}。'
                  f'会場のページの「この会場を判定」で、増やせます。</p>')
        prow += "<h3>終わったレース(会場別)</h3>"
        for j, v in bv.items():
            prow += f'<h4 style="margin:8px 0 2px"><a href="/v/{j}">{NAMES[j]}</a></h4>' + "".join(
                f'<a class="btn" style="background:{"#ffe3a3" if h else "#eee"}" href="/r/{j}/{r}">{"★" if h else ""}{r}R</a>'
                for r, h, _ in v)
    return rows + prow + f'<p style="font-size:11px;color:#888">締切時刻を取得できた開催場: {ok}/{total}</p>'

@app.route("/debug/held")
def debug_held():
    hd = now().strftime("%Y%m%d")
    out = []
    try:
        r = requests.get(f"{BASE}/index?hd={hd}", headers=UA, timeout=15).text
        out.append(f"len={len(r)}")
        for pat in [r"racelist\?[^\"'<>\s]*?jcd=(\d{2})", r"raceindex\?[^\"'<>\s]*?jcd=(\d{2})", r"jcd=(\d{2})"]:
            f = re.findall(pat, r)
            out.append(f"{pat} -> {len(f)}件 {sorted(set(f))}")
        i = r.find("racelist")
        out.append("--- racelist周辺 ---\n" + H.escape(r[max(i - 200, 0):i + 400]) if i >= 0 else "racelistなし")
        j = r.find("raceindex")
        out.append("--- raceindex周辺 ---\n" + H.escape(r[max(j - 200, 0):j + 400]) if j >= 0 else "raceindexなし")
    except Exception as e:
        out.append(f"error: {e}")
    out.append(f"held_today={sorted(held_today(hd))}")
    return page("debug", "<pre style='white-space:pre-wrap;font-size:11px'>" + "\n".join(out) + "</pre>")

@app.route("/debug/sched/<jcd>")
def debug_sched(jcd):
    hd = now().strftime("%Y%m%d")
    t = requests.get(f"{BASE}/raceindex?jcd={jcd}&hd={hd}", headers=UA, timeout=15).text
    txt = re.sub(r"<[^>]+>", " ", t)
    txt = re.sub(r"\s+", " ", txt)
    i = txt.find("締切予定時刻")
    SCHED.pop((hd, jcd), None)
    return page("debug", f"<pre style='white-space:pre-wrap'>idx={i}\nparsed={get_schedule(jcd, hd)}\n\n{H.escape(txt[max(i, 0):max(i, 0) + 1500])}</pre>")

@app.route("/debug/result/<jcd>/<int:rno>")
def debug_result(jcd, rno):
    hd = now().strftime("%Y%m%d")
    out = []
    try:
        r = requests.get(f"{BASE}/raceresult?rno={rno}&jcd={jcd}&hd={hd}", headers=UA, timeout=15).text
        for i, t in enumerate(pd.read_html(StringIO(r))):
            out.append(f"--- table {i} {t.shape}\n{t.head(8).to_string()[:900]}")
    except Exception as e:
        out.append(f"error: {e}")
    return page("debug", f"<pre style='white-space:pre-wrap'>{H.escape(chr(10).join(out))}</pre>")

@app.route("/debug/data")
def debug_data():
    hd = now().strftime("%Y%m%d")
    d = DAY["data"] if DAY["hd"] == hd else None
    if COLLECTING:
        msg = "作成中です(その場で取得して動いています)"
    elif not d or not d.get("held"):
        msg = f"{hd} のデータはまだありません(その場で取得して動いています)"
    else:
        age = int((time.time() - d.get("t", 0)) / 60)
        msg = (f"hd={d.get('hd')} 開催場={d.get('held')} レース数={len(d.get('races', {}))} "
               f"選手数={len(d.get('recent', {}))} 作成から{age}分")
    return page("debug", f"<pre style='white-space:pre-wrap'>{H.escape(msg)}</pre>")

def collect_day(outdir=None):
    global COLLECTING
    COLLECTING = True
    try:
        hd = now().strftime("%Y%m%d")
        held = sorted(held_today(hd))
        print("held by index", held)
        if not held:
            for jcd in NAMES:
                try:
                    ts = get_schedule(jcd, hd)
                except Exception:
                    ts = []
                if ts:
                    held.append(jcd)
                time.sleep(0.3)
            print("held by schedule", held)
        if not held:
            raise RuntimeError("開催場が見つかりませんでした")
        data = {"hd": hd, "t": time.time(), "held": held, "sched": {}, "races": {}, "recent": {}}
        for jcd in held:
            try:
                data["sched"][jcd] = [list(x) for x in get_schedule(jcd, hd)]
            except Exception as e:
                print("sched fail", jcd, e)
            for rno in range(1, 13):
                try:
                    infos, wins, sts = race_static(jcd, rno, hd)
                    data["races"][f"{jcd}_{rno}"] = {"infos": [list(x) for x in infos], "wins": wins, "sts": sts}
                except Exception as e:
                    print("race fail", jcd, rno, e)
                time.sleep(0.3)
        tobans = sorted({i[0] for r in data["races"].values() for i in r["infos"] if i[0]})
        for t in tobans:
            try:
                data["recent"][t] = get_recent(t)
            except Exception:
                data["recent"][t] = None
            time.sleep(0.2)
        if outdir:
            os.makedirs(outdir, exist_ok=True)
            with open(os.path.join(outdir, f"{hd}.json"), "w", encoding="utf-8") as f:
                json.dump(data, f, ensure_ascii=False)
        DAY.update(hd=hd, t=time.time(), data=data)
        print("saved", hd, len(data["races"]), len(data["recent"]))
    finally:
        COLLECTING = False

COL = {"done": None, "last": 0}

def collect_loop():
    while True:
        try:
            n = now()
            hd = n.strftime("%Y%m%d")
            d = DAY["data"] if DAY["hd"] == hd else None
            if (6 <= n.hour < 22 and not (d and d.get("held"))
                    and COL["done"] != hd and time.time() - COL["last"] > 1800):
                COL["last"] = time.time()
                collect_day()
                COL["done"] = hd
        except BaseException as e:
            print("collect error", e)
        time.sleep(60)

@app.route("/collect")
def collect_now():
    if COLLECTING:
        return "作成中です"
    threading.Thread(target=lambda: collect_day(), daemon=True).start()
    return "作成を始めました。10〜20分後に /debug/data を開いてください"

_rcache = {}
_rbusy = set()
_rlock = threading.Lock()
BG = ThreadPoolExecutor(max_workers=2)

def build_body(jcd, rno, hd):
    ok = True
    try:
        body = race_body(jcd, rno, hd)
    except Exception as e:
        body, ok = f"<p>取得失敗: {H.escape(str(e))}</p>", False
    _rcache[(hd, jcd, rno)] = (time.time(), body, ok)

def refresh_async(jcd, rno, hd):
    key = (hd, jcd, rno)
    with _rlock:
        if key in _rbusy:
            return
        _rbusy.add(key)

    def run():
        try:
            build_body(jcd, rno, hd)
        finally:
            _rbusy.discard(key)
    BG.submit(run)

PF_STATE = {"on": False, "last": 0, "n": 0}

def prefetch_once():
    hd = now().strftime("%Y%m%d")
    items, cm, _ok, _total, _past = upcoming(hd, 5, 8)
    n = 0
    for tm, jcd, rno in items:
        if tm - cm > 10:
            continue
        key = (hd, jcd, rno)
        c = _rcache.get(key)
        if c and c[2] and time.time() - c[0] < 60:
            continue
        if key in _rbusy:
            continue
        build_body(jcd, rno, hd)
        n += 1
        time.sleep(0.5)
    PF_STATE["n"] = n
    PF_STATE["last"] = time.time()

def prefetch_loop():
    while True:
        try:
            if 8 <= now().hour < 22:
                prefetch_once()
        except Exception as e:
            print("prefetch error", e)
        time.sleep(30)

@app.before_request
def start_prefetch():
    if not PF_STATE["on"]:
        PF_STATE["on"] = True
        threading.Thread(target=prefetch_loop, daemon=True).start()
        threading.Thread(target=collect_loop, daemon=True).start()

@app.route("/debug/prefetch")
def debug_prefetch():
    ago = int(time.time() - PF_STATE["last"]) if PF_STATE["last"] else -1
    return page("debug", f"<pre>on={PF_STATE['on']} last={ago}秒前 built={PF_STATE['n']} cache={len(_rcache)}</pre>")

@app.route("/v/<jcd>")
def venue(jcd):
    if jcd not in NAMES:
        abort(404)
    hd = now().strftime("%Y%m%d")
    wk = (jcd, hd)
    if wk not in _warmed:
        _warmed.add(wk)
        threading.Thread(target=warm, args=(jcd,), daemon=True).start()
    msg = ""
    if request.args.get("scan") == "1":
        for i in range(1, 13):
            if (hd, jcd, i) not in RESULT:
                refresh_async(jcd, i, hd)
        msg = "<p style='color:#a60'>判定を始めました。1〜2分ごとに、このページを開き直してください。</p>"
    btns, nh, nc = [], 0, 0
    for i in range(1, 13):
        k = (hd, jcd, i)
        done = k in RESULT and k in PRED
        hit = done and RESULT[k] in PRED[k]
        nc += done
        nh += hit
        bg = "#ffe3a3" if hit else ("#eee" if done else "#e8f0fe")
        btns.append(f'<a class="btn" style="background:{bg}" href="/r/{jcd}/{i}">{"★" if hit else ""}{i}R</a>')
    stat = f'<p style="font-size:12px;color:#666">判定済み {nc}/12、的中 {nh}(★=候補6点に結果が入っていた、灰色=判定済みではずれ)</p>'
    scan = f'<p><a class="btn" href="/v/{jcd}?scan=1">この会場を判定</a></p>'
    return page(NAMES[jcd], f'<p><a href="/">← 開催場</a></p><h2>{NAMES[jcd]}</h2>{"".join(btns)}{stat}{scan}{msg}')

@app.route("/r/<jcd>/<int:rno>")
def race(jcd, rno):
    if jcd not in NAMES or not 1 <= rno <= 12:
        abort(404)
    hd = now().strftime("%Y%m%d")
    key = (hd, jcd, rno)
    c = _rcache.get(key)
    age = time.time() - c[0] if c else None
    if c is None or request.args.get("f") == "1" or (not c[2] and age > 20):
        build_body(jcd, rno, hd)
        c = _rcache[key]
    elif age > 60:
        refresh_async(jcd, rno, hd)
    nav = (f'<p><a href="/v/{jcd}">← {NAMES[jcd]}</a> '
           + (f'<a class="btn" href="/r/{jcd}/{rno - 1}">前R</a>' if rno > 1 else "")
           + f'<a class="btn" href="/r/{jcd}/{rno}?f=1">更新</a>'
           + (f'<a class="btn" href="/r/{jcd}/{rno + 1}">次R</a>' if rno < 12 else "") + "</p>")
    stamp = dt.datetime.fromtimestamp(c[0], JST).strftime("%H:%M:%S")
    return page(f"{NAMES[jcd]} {rno}R",
                f"{nav}<h3>{NAMES[jcd]} {rno}R <span style='font-size:12px'>取得 {stamp}</span></h3>{c[1]}")
