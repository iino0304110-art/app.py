"""公式競走成績(Kファイル)を取り込んで選手×コース統計(stats.json)を作る。

データ源: BOAT RACE公式配布 https://www1.mbrace.or.jp/od2/K/YYYYMM/kYYMMDD.lzh
(番組表Bは使わない。Kに着順・進入コース・決まり手・払戻が入っている)

使い方:
  python fetch_history.py --from 20240101 --to 20270101
  python fetch_history.py --from 20260101 --to 20260131 --no-download  # キャッシュのみで再集計

- ダウンロードしたlzhは data/k_cache/ にキャッシュし、再実行時は取得しない(再開可能)。
- 1艇1行のeventsは data/events.csv.gz に保存する(リポジトリには入れない。フェーズ2検証用)。
- 集計結果 stats.json だけをアプリが読む。選手×進入コース×窓(直近6ヶ月/直近1年)の
  カウント配列と、場×コース・全体×コースの基準カウント(y1窓)を含む。

カウント配列の並び (COUNT_FIELDS):
  n, w1, w2, w3, nige, sashi, makuri, makurasashi, nuki,
  lose_sashi, lose_makuri, lose_makurasashi, st_sum, st_n
  - nige..megumare は「1着したときの決まり手」数
  - lose_* は「1コースで1着できず、その決まり手で負けた」数(1コース以外では常に0)
  - st_sum/st_n で平均ST(フライング等で数値でないSTは除く)
"""
import argparse
import csv
import datetime as dt
import gzip
import io
import json
import os
import re
import sys
import time
import unicodedata

import requests

# mbrace(Akamai)は素のスクリプトUAを403で弾くため、collect.pyと同じブラウザUAを使う
UA = {"User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
                    "AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.0 Safari/605.1.15",
      "Accept-Language": "ja"}
K_URL = "https://www1.mbrace.or.jp/od2/K/{ym}/k{yymmdd}.lzh"
COUNT_FIELDS = ["n", "w1", "w2", "w3", "nige", "sashi", "makuri", "makurasashi",
                "nuki", "megumare", "lose_sashi", "lose_makuri", "lose_makurasashi",
                "st_sum", "st_n"]
KIM_WIN = {"逃げ": "nige", "差し": "sashi", "まくり": "makuri",
           "まくり差し": "makurasashi", "抜き": "nuki", "恵まれ": "megumare"}
KIM_LOSE = {"差し": "lose_sashi", "まくり": "lose_makuri",
            "まくり差し": "lose_makurasashi"}

RE_VENUE = re.compile(r"^(\d{2})KBGN")
RE_RACE = re.compile(r"^\s*(\d{1,2})R\s+(.*)$")
RE_BOAT = re.compile(
    r"^\s*(\S{1,3})\s+([1-6])\s+(\d{4})\s+(.+?)\s+(\d+)\s+(\d+)\s+"
    r"(\d\.\d\d)\s+([1-6])\s+(\S+)\s*(.*?)\s*$")
RE_PAY = re.compile(r"^\s*(３連単|３連複|２連単|２連複|拡連複|単勝|複勝)\s+(\S+)\s+(\d+)(?:\s+人気\s+(\d+))?")
RE_PAY_CONT = re.compile(r"^\s+([1-6]-[1-6](?:-[1-6])?)\s+(\d+)(?:\s+人気\s+(\d+))?\s*$")
RACE_FLAGS = ["進入固定", "安定板", "女子", "優勝戦", "準優勝戦", "予選", "特賞",
              "選抜", "ドリーム", "ルーキー", "ヴィーナス", "マスターズ"]


def norm(s):
    return unicodedata.normalize("NFKC", s)


def parse_k_text(text, hd):
    """Kファイル本文 -> (boats, races)。boatsは1艇1行のdictリスト。"""
    boats, races = [], []
    jcd, race, kim = None, None, ""
    for raw in text.splitlines():
        line = raw.rstrip("\n")
        m = RE_VENUE.match(line)
        if m:
            jcd, race = m.group(1), None
            continue
        if jcd is None:
            continue
        m = RE_RACE.match(line)
        # レース見出し: "   1R       サンライズＶ   H1800m  雪  風 西 8m 波 8cm"
        # 払戻一覧の "           1R  1-5-4  2670 ..." と区別するため H...m を必須にする
        if m and re.search(r"H\d+m", norm(line)):
            head = norm(line)
            name = re.split(r"H\d+m", head)[0]
            name = re.sub(r"^\s*\d{1,2}R\s*", "", name).strip()
            wm = re.search(r"H(\d+)m\s+(\S+)\s+風\s*(\S*)\s*(\d+)m\s+波\s*(\d+)cm", head)
            race = {"hd": hd, "jcd": jcd, "rno": int(m.group(1)),
                    "kim": "", "tri": "", "pay3t": None, "pay2t": None,
                    "race_name": name,
                    "flags": ",".join(f for f in RACE_FLAGS if f in name),
                    "distance": int(wm.group(1)) if wm else None,
                    "weather": wm.group(2) if wm else "",
                    "wind_dir": wm.group(3) if wm else "",
                    "wind_m": int(wm.group(4)) if wm else None,
                    "wave_cm": int(wm.group(5)) if wm else None,
                    "pay3f": None, "pay2f": None, "pay1t": None,
                    "payk": "", "pop3t": None}
            races.append(race)
            kim = ""
            continue
        if race is None:
            continue
        if "ﾚｰｽﾀｲﾑ" in line or "レースタイム" in line:
            # 見出し行末尾が決まり手 (例: "... ﾚｰｽﾀｲﾑ 逃げ")
            tail = re.split(r"ﾚｰｽﾀｲﾑ|レースタイム", line)[-1].strip()
            kim = norm(tail).replace(" ", "").replace("　", "")
            race["kim"] = kim
            continue
        m = RE_BOAT.match(line)
        if m:
            finish_raw, waku, toban, name, motor, boat, tenji, course, st, rtime = m.groups()
            finish = int(finish_raw) if finish_raw.isdigit() else None
            try:
                st_val = float(st)
            except ValueError:
                st_val = None  # F/L等
            boats.append({
                "hd": hd, "jcd": jcd, "rno": race["rno"], "waku": int(waku),
                "toban": toban, "name": re.sub(r"[\s　]", "", norm(name)),
                "finish": finish, "finish_raw": finish_raw,
                "course": int(course), "st": st_val, "st_raw": st,
                "tenji": float(tenji), "motor": int(motor), "boat": int(boat),
                "kim": kim,
            })
            continue
        m = RE_PAY.match(line)
        if m:
            kind, combo, amount = norm(m.group(1)), norm(m.group(2)), int(m.group(3))
            pop = int(m.group(4)) if m.group(4) else None
            if kind == "3連単" and not race["tri"]:
                race["tri"], race["pay3t"], race["pop3t"] = combo, amount, pop
            elif kind == "2連単" and race["pay2t"] is None:
                race["pay2t"] = amount
            elif kind == "3連複" and race["pay3f"] is None:
                race["pay3f"] = amount
            elif kind == "2連複" and race["pay2f"] is None:
                race["pay2f"] = amount
            elif kind == "単勝" and race["pay1t"] is None:
                race["pay1t"] = amount
            elif kind == "拡連複":
                race["payk"] = (race["payk"] + ";" if race["payk"] else "") + f"{combo}:{amount}"
            continue
        m = RE_PAY_CONT.match(norm(line))
        if m and race.get("payk"):
            race["payk"] += f";{m.group(1)}:{m.group(2)}"
    # 払戻を各艇行にも持たせる(検証で使いやすいように)
    pay = {(r["jcd"], r["rno"]): r for r in races}
    for b in boats:
        r = pay.get((b["jcd"], b["rno"]), {})
        for k in ("tri", "pay3t", "pay2t", "pay3f", "pay2f", "pay1t", "payk",
                  "pop3t", "race_name", "flags", "distance", "weather",
                  "wind_dir", "wind_m", "wave_cm"):
            b[k] = r.get(k)
        if not b["kim"]:
            b["kim"] = r.get("kim", "")
    return boats, races


def extract_lzh(data):
    import lhafile
    f = lhafile.Lhafile(io.BytesIO(data))
    name = f.namelist()[0]
    return f.read(name).decode("cp932", errors="replace")


def fetch_day(hd, cache_dir, session, interval=0.3, download=True):
    """1日分のKテキストを返す。無ければNone。キャッシュ優先。"""
    path = os.path.join(cache_dir, f"k{hd[2:]}.lzh")
    if os.path.exists(path):
        with open(path, "rb") as fh:
            data = fh.read()
    elif not download:
        return None
    else:
        url = K_URL.format(ym=hd[:6], yymmdd=hd[2:])
        data = None
        for attempt in range(3):
            try:
                r = session.get(url, headers=UA, timeout=20)
                if r.status_code == 404:
                    return None
                r.raise_for_status()
                data = r.content
                break
            except requests.RequestException as e:
                if attempt == 2:
                    print(f"{hd} fetch failed: {e}", file=sys.stderr)
                    return None
                time.sleep(2 * (attempt + 1))
        os.makedirs(cache_dir, exist_ok=True)
        with open(path, "wb") as fh:
            fh.write(data)
        if interval:
            time.sleep(interval)
    try:
        return extract_lzh(data)
    except Exception as e:
        print(f"{hd} extract failed: {e}", file=sys.stderr)
        return None



# ---- 番組表(Bファイル) ----
B_URL = "https://www1.mbrace.or.jp/od2/B/{ym}/b{yymmdd}.lzh"
RE_VENUE_B = re.compile(r"^(\d{2})BBGN")
RE_ENTRY = re.compile(
    r"^([1-6])\s+(\d{4})(.+?)(\d{2})([^\d\s]{2})(\d{2})(A1|A2|B1|B2)\s+"
    r"(\d\.\d\d)\s*(\d{1,3}\.\d\d)\s*(\d\.\d\d)\s*(\d{1,3}\.\d\d)\s*"
    r"(\d+)\s+(\d{1,3}\.\d\d)\s*(\d+)\s+(\d{1,3}\.\d\d)\s*(.*)$")


def parse_b_text(text, hd):
    """Bファイル本文 -> entries(1艇1行)。級別/勝率/モーター・ボート2連対率/
    今節成績/締切時刻/レース名/フラグを含む。"""
    entries = []
    jcd, race = None, None
    for raw in text.splitlines():
        line = norm(raw)
        m = RE_VENUE_B.match(line)
        if m:
            jcd, race = m.group(1), None
            continue
        if jcd is None:
            continue
        m = RE_RACE.match(line)
        if m and "電話投票締切予定" in line:
            name = re.split(r"H\d+m", line)[0]
            name = re.sub(r"^\s*\d{1,2}R\s*", "", name).strip()
            dm = re.search(r"電話投票締切予定\s*(\d{1,2}:\d{2})", line)
            dist = re.search(r"H(\d+)m", line)
            race = {"rno": int(m.group(1)), "race_name": name,
                    "flags": ",".join(f for f in RACE_FLAGS if f in name),
                    "distance": int(dist.group(1)) if dist else None,
                    "deadline": dm.group(1) if dm else ""}
            continue
        if race is None:
            continue
        m = RE_ENTRY.match(line)
        if m:
            (waku, toban, name, age, branch, weight, cls, win_nat, top2_nat,
             win_loc, top2_loc, motor, motor_top2, boat, boat_top2, rest) = m.groups()
            entries.append({
                "hd": hd, "jcd": jcd, "rno": race["rno"], "waku": int(waku),
                "toban": toban, "name": re.sub(r"[\s　]", "", name),
                "age": int(age), "branch": branch, "weight": int(weight),
                "cls": cls, "win_nat": float(win_nat), "top2_nat": float(top2_nat),
                "win_loc": float(win_loc), "top2_loc": float(top2_loc),
                "motor": int(motor), "motor_top2": float(motor_top2),
                "boat": int(boat), "boat_top2": float(boat_top2),
                "series": rest.strip(), "race_name": race["race_name"],
                "flags": race["flags"], "distance": race["distance"],
                "deadline": race["deadline"],
            })
    return entries


def fetch_b_day(hd, cache_dir, session, interval=0.3, download=True):
    path = os.path.join(cache_dir, f"b{hd[2:]}.lzh")
    if os.path.exists(path):
        with open(path, "rb") as fh:
            data = fh.read()
    elif not download:
        return None
    else:
        url = B_URL.format(ym=hd[:6], yymmdd=hd[2:])
        try:
            r = session.get(url, headers=UA, timeout=20)
            if r.status_code == 404:
                return None
            r.raise_for_status()
            data = r.content
        except requests.RequestException as e:
            print(f"{hd} B fetch failed: {e}", file=sys.stderr)
            return None
        os.makedirs(cache_dir, exist_ok=True)
        with open(path, "wb") as fh:
            fh.write(data)
        if interval:
            time.sleep(interval)
    try:
        return extract_lzh(data)
    except Exception as e:
        print(f"{hd} B extract failed: {e}", file=sys.stderr)
        return None

def _blank():
    return [0] * len(COUNT_FIELDS)


def _add(cnt, b):
    i = {k: n for n, k in enumerate(COUNT_FIELDS)}
    cnt[i["n"]] += 1
    if b["finish"] in (1, 2, 3):
        cnt[i[f"w{b['finish']}"]] += 1
    if b["finish"] == 1 and b["kim"] in KIM_WIN:
        cnt[i[KIM_WIN[b["kim"]]]] += 1
    if b["course"] == 1 and b["finish"] != 1 and b["kim"] in KIM_LOSE:
        cnt[i[KIM_LOSE[b["kim"]]]] += 1
    if b["st"] is not None:
        cnt[i["st_sum"]] = round(cnt[i["st_sum"]] + b["st"], 3)
        cnt[i["st_n"]] += 1


def build_stats(boats, end_hd):
    """boats(全期間)から窓別集計を作る。窓はend_hd基準の直近182日/365日。"""
    end = dt.datetime.strptime(end_hd, "%Y%m%d").date()
    windows = {"m6": end - dt.timedelta(days=182), "y1": end - dt.timedelta(days=365)}
    players, venue_course, course_base = {}, {}, {}
    names = {}
    for b in boats:
        names[b["toban"]] = b["name"]
        d = dt.datetime.strptime(b["hd"], "%Y%m%d").date()
        for wname, since in windows.items():
            if d <= since:
                continue
            p = players.setdefault(b["toban"], {})
            c = p.setdefault(str(b["course"]), {})
            _add(c.setdefault(wname, _blank()), b)
            if wname == "y1":
                vc = venue_course.setdefault(b["jcd"], {})
                _add(vc.setdefault(str(b["course"]), _blank()), b)
                _add(course_base.setdefault(str(b["course"]), _blank()), b)
    # 名前を付けて、空の窓は落とす
    out_players = {}
    for toban, courses in players.items():
        out_players[toban] = {"name": names.get(toban, ""), "course": courses}
    return {
        "meta": {
            "generated": dt.datetime.now(dt.timezone(dt.timedelta(hours=9))).isoformat(timespec="seconds"),
            "end": end_hd,
            "windows": {k: {"since": (v + dt.timedelta(days=1)).strftime("%Y%m%d"),
                            "until": end_hd} for k, v in windows.items()},
            "count_fields": COUNT_FIELDS,
        },
        "course_base": course_base,
        "venue_course": venue_course,
        "players": out_players,
    }


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--from", dest="frm", required=True, help="YYYYMMDD")
    ap.add_argument("--to", dest="to", required=True, help="YYYYMMDD")
    ap.add_argument("--cache-dir", default="data/k_cache")
    ap.add_argument("--events-out", default="data/events.csv.gz")
    ap.add_argument("--stats-out", default="stats.json")
    ap.add_argument("--interval", type=float, default=0.3)
    ap.add_argument("--no-download", action="store_true")
    ap.add_argument("--workers", type=int, default=4)
    ap.add_argument("--with-b", action="store_true",
                    help="番組表Bも取得して data/entries.csv.gz に保存する")
    a = ap.parse_args()

    start = dt.datetime.strptime(a.frm, "%Y%m%d").date()
    end = dt.datetime.strptime(a.to, "%Y%m%d").date()
    days = []
    d = start
    while d <= end:
        days.append(d.strftime("%Y%m%d"))
        d += dt.timedelta(days=1)
    days.reverse()  # 直近から取る(途中で止めても直近1年の統計が作れるように)

    def one(hd):
        text = fetch_day(hd, a.cache_dir, requests.Session(), a.interval,
                         download=not a.no_download)
        if text is None:
            return hd, [], 0
        boats, races = parse_k_text(text, hd)
        return hd, boats, len(races)

    from concurrent.futures import ThreadPoolExecutor
    all_boats, n_races, days_ok, days_missing = [], 0, 0, []
    with ThreadPoolExecutor(max_workers=max(1, a.workers)) as ex:
        for hd, boats, nr in ex.map(one, days):
            if not boats:
                days_missing.append(hd)
                continue
            all_boats += boats
            n_races += nr
            days_ok += 1
            if days_ok % 100 == 0:
                print(f"{hd} days={days_ok} boats={len(all_boats)}", flush=True)

    all_boats.sort(key=lambda b: (b["hd"], b["jcd"], b["rno"], b["waku"]))
    print(f"days ok={days_ok} missing={len(days_missing)} races={n_races} "
          f"boats={len(all_boats)}")
    if days_missing:
        print("missing sample:", days_missing[:10])

    if a.events_out:
        os.makedirs(os.path.dirname(a.events_out) or ".", exist_ok=True)
        fields = ["hd", "jcd", "rno", "waku", "toban", "name", "finish",
                  "finish_raw", "course", "st", "st_raw", "tenji", "motor",
                  "boat", "kim", "tri", "pay3t", "pay2t", "pay3f", "pay2f",
                  "pay1t", "payk", "pop3t", "race_name", "flags", "distance",
                  "weather", "wind_dir", "wind_m", "wave_cm"]
        with gzip.open(a.events_out, "wt", newline="", encoding="utf-8") as fh:
            w = csv.DictWriter(fh, fieldnames=fields)
            w.writeheader()
            for b in all_boats:
                w.writerow({k: b.get(k) for k in fields})
        print("events ->", a.events_out)

    if a.with_b:
        def one_b(hd):
            text = fetch_b_day(hd, a.cache_dir, requests.Session(), a.interval,
                               download=not a.no_download)
            return parse_b_text(text, hd) if text else []
        from concurrent.futures import ThreadPoolExecutor as _TPE
        entries = []
        with _TPE(max_workers=max(1, a.workers)) as ex:
            for es in ex.map(one_b, days):
                entries += es
        entries.sort(key=lambda e: (e["hd"], e["jcd"], e["rno"], e["waku"]))
        out = "data/entries.csv.gz"
        os.makedirs("data", exist_ok=True)
        if entries:
            with gzip.open(out, "wt", newline="", encoding="utf-8") as fh:
                w = csv.DictWriter(fh, fieldnames=list(entries[0].keys()))
                w.writeheader()
                w.writerows(entries)
            print(f"entries -> {out} rows={len(entries)}")

    stats = build_stats(all_boats, a.to)
    stats["meta"].update({
        "from": a.frm, "to": a.to, "days": days_ok,
        "races": n_races, "boats": len(all_boats),
        "venues": len(stats["venue_course"]),
        "players": len(stats["players"]),
    })
    with open(a.stats_out, "w", encoding="utf-8") as fh:
        json.dump(stats, fh, ensure_ascii=False, separators=(",", ":"))
    print("stats ->", a.stats_out, os.path.getsize(a.stats_out), "bytes")
    # sanity check
    cb = stats["course_base"]
    for c in sorted(cb):
        cnt = dict(zip(COUNT_FIELDS, cb[c]))
        if cnt["n"]:
            print(f"course {c}: n={cnt['n']} win={cnt['w1']/cnt['n']:.3f} "
                  f"nige={cnt['nige']/cnt['n']:.3f} sashi={cnt['sashi']/cnt['n']:.3f} "
                  f"makuri={cnt['makuri']/cnt['n']:.3f} "
                  f"makurasashi={cnt['makurasashi']/cnt['n']:.3f}")


if __name__ == "__main__":
    main()
