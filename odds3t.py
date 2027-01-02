"""公式3連単オッズ(odds3t)の取得・パースとEV計算。

https://www.boatrace.jp/owpc/pc/race/odds3t?rno=&jcd=&hd=
過去日付でも締切時オッズが返る。表は1着艇ごとの列グループで、
各グループ内は2着艇ブロックごとに [2着,3着,オッズ] / [3着,オッズ] の行が並ぶ。
"""
import itertools
import re

import requests
from bs4 import BeautifulSoup

# 公式サイト(Akamai)は素のスクリプトUAを403で弾くため、collect.pyと同じブラウザUAを使う
UA = {"User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
                    "AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.0 Safari/605.1.15",
      "Accept-Language": "ja"}
ODDS_URL = "https://www.boatrace.jp/owpc/pc/race/odds3t?rno={rno}&jcd={jcd}&hd={hd}"


def parse_odds3t_html(html):
    """HTML -> {(a,b,c): odds}。取れない組み合わせは含めない。"""
    soup = BeautifulSoup(html, "html.parser")
    table = None
    for t in soup.find_all("table"):
        if t.select_one(".oddsPoint"):
            table = t
            break
    if table is None:
        return {}
    rows = table.find_all("tr")
    if len(rows) < 2:
        return {}
    # ヘッダ行: [枠,名前] x グループ数
    head = [c.get_text(" ", strip=True)
            for c in rows[0].find_all(["td", "th"], recursive=False)]
    firsts = []
    for i in range(0, len(head) - 1, 2):
        m = re.match(r"\s*([1-6])\s*$", head[i])
        firsts.append(int(m.group(1)) if m else None)
    if not firsts or any(f is None for f in firsts):
        firsts = list(range(1, len(head) // 2 + 1))
    odds = {}
    seconds = [None] * len(firsts)
    for row in rows[1:]:
        cells = row.find_all(["td", "th"], recursive=False)
        texts = [c.get_text(" ", strip=True) for c in cells]
        # グループごとに 3セル([2着,3着,オッズ]) か 2セル([3着,オッズ])
        per = len(texts) // len(firsts) if firsts else 0
        if per not in (2, 3) or len(texts) != per * len(firsts):
            continue
        for g, first in enumerate(firsts):
            grp = texts[g * per:(g + 1) * per]
            if per == 3:
                if re.fullmatch(r"[1-6]", grp[0] or ""):
                    seconds[g] = int(grp[0])
                third_s, odds_s = grp[1], grp[2]
            else:
                third_s, odds_s = grp[0], grp[1]
            second = seconds[g]
            if second is None or not re.fullmatch(r"[1-6]", third_s or ""):
                continue
            try:
                val = float(odds_s.replace(",", ""))
            except (ValueError, AttributeError):
                continue  # '-' 等(欠場・発売なし)
            combo = (first, second, int(third_s))
            if len(set(combo)) == 3 and val > 0:
                odds[combo] = val
    return odds


def fetch_odds(jcd, rno, hd, session=None, timeout=15):
    """{(a,b,c): odds} を返す。失敗時は例外を投げる(呼び出し側で握る)。"""
    url = ODDS_URL.format(rno=rno, jcd=jcd, hd=hd)
    get = (session or requests).get
    r = get(url, headers=UA, timeout=timeout)
    r.raise_for_status()
    return parse_odds3t_html(r.text)


def all_combos(n=6):
    return list(itertools.permutations(range(1, n + 1), 3))


def ev_rows(probs, odds):
    """probs: {(a,b,c): 確率}, odds: {(a,b,c): オッズ}
    -> EV降順の [(combo, prob, odds, ev)] (両方ある組み合わせのみ)"""
    rows = [(combo, p, odds[combo], p * odds[combo])
            for combo, p in probs.items() if combo in odds and odds[combo]]
    rows.sort(key=lambda x: -x[3])
    return rows


ODDS_PAGES = ["odds3t", "odds3f", "odds2tf", "oddsk", "oddstf"]
PAGE_URL = "https://www.boatrace.jp/owpc/pc/race/{page}?rno={rno}&jcd={jcd}&hd={hd}"


def parse_tables(html, odds_only=True):
    """ページ内の表を [[セル,...],...] のリストで返す(後でパースできる生に近い形)。
    odds_only=True なら oddsPoint を含む表だけ。締切時刻の表は除く。"""
    soup = BeautifulSoup(html, "html.parser")
    out = []
    for t in soup.find_all("table"):
        if odds_only and not t.select_one(".oddsPoint"):
            continue
        rows = []
        for tr in t.find_all("tr"):
            cells = [c.get_text(" ", strip=True)
                     for c in tr.find_all(["td", "th"], recursive=False)]
            if cells:
                rows.append(cells)
        if rows and "締切予定時刻" not in " ".join(rows[0]):
            out.append(rows)
    return out


def fetch_page(page, jcd, rno, hd, session=None, timeout=15):
    url = PAGE_URL.format(page=page, rno=rno, jcd=jcd, hd=hd)
    get = (session or requests).get
    r = get(url, headers=UA, timeout=timeout)
    r.raise_for_status()
    return r.text


ORITEN_URL = "https://race.boatcast.jp/txt/{jcd}/bc_oriten_{hd}_{jcd}_{rno:02d}.txt"


def parse_oriten_text(text):
    """オリ展txt -> {"labels": [...], "boats": {"1": [値,...], ...}}。
    形式: 1行目 data= / 2行目 1<tab>項目数 / 3行目 項目名(タブ区切り) /
    以降 艇番<tab>選手名<tab>値...。項目は場により2つ(一周/まわり足)か
    3つ(一周/まわり足/直線)。江戸川などオリ展が無い場・未開催は空を返す。"""
    lines = [ln for ln in str(text).splitlines() if ln.strip()]
    if len(lines) < 4 or not lines[0].startswith("data="):
        return {}
    labels = [re.sub(r"[\s　]", "", x) for x in lines[2].split("\t") if x.strip()]
    if not labels:
        return {}
    boats = {}
    for ln in lines[3:]:
        f = ln.split("\t")
        if len(f) < 2 + len(labels) or not f[0].strip().isdigit():
            continue
        vals = []
        for x in f[2:2 + len(labels)]:
            try:
                vals.append(float(x))
            except ValueError:
                vals.append(None)
        boats[f[0].strip()] = vals
    return {"labels": labels, "boats": boats} if boats else {}


def fetch_oriten(jcd, rno, hd, session=None, timeout=15):
    """オリ展(一周/まわり足/直線)を取得。無い場・未開催・失敗時は{}を返す
    (呼び出し側で他項目を落とさないため、例外は投げない)。"""
    url = ORITEN_URL.format(jcd=jcd, hd=hd, rno=int(rno))
    get = (session or requests).get
    try:
        r = get(url, headers=UA, timeout=timeout)
        if r.status_code != 200:
            return {}
        try:
            text = r.content.decode("utf-8")
        except UnicodeDecodeError:
            text = r.content.decode("cp932", errors="replace")
    except Exception:
        return {}
    return parse_oriten_text(text)


def fetch_beforeinfo(jcd, rno, hd, session=None):
    """直前情報のアーカイブ用データ。展示/チルト/プロペラ/部品交換/体重の表、
    スタート展示(進入コース・ST)、水面気象、安定板等のフラグを含む。
    締切前にしか取れない情報なので、スナップショット時に丸ごと保存する。"""
    html = fetch_page("beforeinfo", jcd, rno, hd, session=session)
    soup = BeautifulSoup(html, "html.parser")
    text = re.sub(r"\s+", " ", soup.get_text(" "))
    weather = None
    m = re.search(r"水面気象情報\s*(\S+現在)\s*(.*?)\s*スタンド", text)
    if m:
        weather = f"{m.group(1)} {m.group(2)}"
    flags = [k for k in ("安定板使用", "進入固定") if k in text]
    return {"tables": parse_tables(html, odds_only=False),
            "weather": weather, "flags": flags}
