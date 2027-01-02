"""3連単オッズの保存。

モード:
  スナップショット(締切が近いレースを時刻付きで保存。GitHub Actionsで5分おき想定):
    python collect_odds.py --snapshot [--window 20] [--out odds_snapshots]
  過去日の締切時オッズ一括取得(再開可能。取得済みレースはスキップ):
    python collect_odds.py --final --from 20260101 --to 20260131 [--out odds_final]
  1レースだけ表示:
    python collect_odds.py --hd 20260102 --jcd 21 --rno 1

保存形式は日ごとのJSONL。1行 = {ts, hd, jcd, rno, deadline, odds:{"1-2-3":5.5,...},
odds_all:{odds3f/odds2tf/oddsk/oddstf の表}, before:{直前情報の表/気象/フラグ},
oriten:{ts, labels:[一周/まわり足/直線], boats:{"1":[値,...]}}}
スナップショットは全券種+直前情報+オリ展を保存する(締切前にしか取れないため)。
オリ展の取得元は race.boatcast.jp のtxt(江戸川等は無し。その場合はoriten項目自体を付けない)。
finalはデフォルト3連単のみ、--all-typesで全券種、--with-oritenでオリ展も保存できる。
投票の自動化はしない。取得間隔はデフォルト0.5秒。
"""
import argparse
import datetime as dt
import json
import os
import re
import sys
import time

import requests

from odds3t import (fetch_odds, fetch_page, parse_tables, fetch_beforeinfo,
                   fetch_oriten, ODDS_PAGES)

# 公式サイト(Akamai)は素のスクリプトUAを403で弾くため、collect.pyと同じブラウザUAを使う
UA = {"User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
                    "AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.0 Safari/605.1.15",
      "Accept-Language": "ja"}
BASE = "https://www.boatrace.jp/owpc/pc/race"
JST = dt.timezone(dt.timedelta(hours=9))
NAMES = {"01", "02", "03", "04", "05", "06", "07", "08", "09", "10", "11", "12",
         "13", "14", "15", "16", "17", "18", "19", "20", "21", "22", "23", "24"}


def held_venues(hd, session):
    r = session.get(f"{BASE}/index?hd={hd}", headers=UA, timeout=15)
    r.raise_for_status()
    return sorted({j for j in re.findall(r"jcd=(\d{2})", r.text) if j in NAMES})


def deadlines(jcd, hd, session):
    """締切予定時刻 [(h,m) x12]。取れなければ[]。app.py get_schedule と同方式。"""
    try:
        r = session.get(f"{BASE}/raceindex?jcd={jcd}&hd={hd}", headers=UA, timeout=15)
        r.raise_for_status()
    except requests.RequestException:
        return []
    txt = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", r.text))
    i = txt.find("締切予定時刻")
    seg = txt[i:i + 12000] if i >= 0 else txt[:12000]
    times = [(int(a), int(b)) for a, b in
             re.findall(r"(?<![\d:])([01]?\d|2[0-3]):([0-5]\d)(?![\d:])", seg)][:12]
    return times if len(times) == 12 and times == sorted(times) else []


def record(hd, jcd, rno, odds, deadline=None, odds_all=None, before=None, oriten=None):
    rec = {
        "ts": dt.datetime.now(JST).isoformat(timespec="seconds"),
        "hd": hd, "jcd": jcd, "rno": rno,
        "deadline": deadline,
        "odds": {"-".join(map(str, k)): v for k, v in sorted(odds.items())},
    }
    if odds_all:
        rec["odds_all"] = odds_all  # 3連複/2連単・2連複/拡連複/単勝・複勝の表(生に近い形)
    if before:
        rec["before"] = before      # 直前情報(展示/スタート展示/気象/安定板等)
    if oriten:
        rec["oriten"] = oriten      # オリ展 {ts, labels, boats}
    return rec


def oriten_record(jcd, rno, hd, session):
    """オリ展を取得して取得時刻付きで返す。無い場・失敗時はNone(他項目は落とさない)。"""
    try:
        ori = fetch_oriten(jcd, rno, hd, session=session)
    except Exception as e:
        print(f"oriten fail {jcd} {rno}R {e}", file=sys.stderr)
        return None
    if not ori:
        return None
    ori = dict(ori)
    ori["ts"] = dt.datetime.now(JST).isoformat(timespec="seconds")
    return ori


def fetch_all_types(jcd, rno, hd, session, interval):
    """3連単以外の全券種オッズ表を取得。失敗した券種は落とす。"""
    out = {}
    for page in ODDS_PAGES[1:]:
        try:
            out[page] = parse_tables(fetch_page(page, jcd, rno, hd, session=session))
        except Exception as e:
            print(f"{page} fail {jcd} {rno}R {e}", file=sys.stderr)
        time.sleep(interval)
    return out


def append_jsonl(out_dir, hd, rec):
    os.makedirs(out_dir, exist_ok=True)
    path = os.path.join(out_dir, f"{hd}.jsonl")
    with open(path, "a", encoding="utf-8") as fh:
        fh.write(json.dumps(rec, ensure_ascii=False) + "\n")
    return path


def snapshot(window_min, out_dir, interval):
    session = requests.Session()
    now = dt.datetime.now(JST)
    hd = now.strftime("%Y%m%d")
    cm = now.hour * 60 + now.minute
    saved = 0
    for jcd in held_venues(hd, session):
        times = deadlines(jcd, hd, session)
        time.sleep(interval)
        for rno, (h, m) in enumerate(times, 1):
            tm = h * 60 + m
            if not (cm - 2 <= tm <= cm + window_min):
                continue
            try:
                odds = fetch_odds(jcd, rno, hd, session=session)
            except Exception as e:
                print(f"odds fail {jcd} {rno}R {e}", file=sys.stderr)
                continue
            if odds:
                odds_all = fetch_all_types(jcd, rno, hd, session, interval)
                try:
                    before = fetch_beforeinfo(jcd, rno, hd, session=session)
                except Exception as e:
                    print(f"beforeinfo fail {jcd} {rno}R {e}", file=sys.stderr)
                    before = None
                oriten = oriten_record(jcd, rno, hd, session)
                append_jsonl(out_dir, hd,
                             record(hd, jcd, rno, odds, f"{h:02d}:{m:02d}",
                                    odds_all=odds_all, before=before,
                                    oriten=oriten))
                saved += 1
                print(f"saved {jcd} {rno}R deadline {h:02d}:{m:02d} odds={len(odds)} "
                      f"oriten={len(oriten['boats']) if oriten else 0}")
            time.sleep(interval)
    print(f"snapshot done: {saved} races")
    return saved


def existing_keys(out_dir, hd):
    path = os.path.join(out_dir, f"{hd}.jsonl")
    keys = set()
    if os.path.exists(path):
        with open(path, encoding="utf-8") as fh:
            for line in fh:
                try:
                    r = json.loads(line)
                    keys.add((r["jcd"], r["rno"]))
                except Exception:
                    pass
    return keys


def final(frm, to, out_dir, interval, venues=None, all_types=False, with_oriten=False):
    session = requests.Session()
    d = dt.datetime.strptime(frm, "%Y%m%d").date()
    end = dt.datetime.strptime(to, "%Y%m%d").date()
    total = 0
    while d <= end:
        hd = d.strftime("%Y%m%d")
        done = existing_keys(out_dir, hd)
        try:
            vs = venues or held_venues(hd, session)
        except Exception as e:
            print(hd, "venues fail", e, file=sys.stderr)
            vs = []
        saved = 0
        for jcd in vs:
            for rno in range(1, 13):
                if (jcd, rno) in done:
                    continue
                try:
                    odds = fetch_odds(jcd, rno, hd, session=session)
                except Exception as e:
                    print(f"odds fail {hd} {jcd} {rno}R {e}", file=sys.stderr)
                    odds = {}
                if odds:
                    odds_all = (fetch_all_types(jcd, rno, hd, session, interval)
                                if all_types else None)
                    oriten = (oriten_record(jcd, rno, hd, session)
                              if with_oriten else None)
                    append_jsonl(out_dir, hd,
                                 record(hd, jcd, rno, odds, odds_all=odds_all,
                                        oriten=oriten))
                    saved += 1
                time.sleep(interval)
        print(f"{hd} venues={len(vs)} saved={saved} (already {len(done)})", flush=True)
        total += saved
        d += dt.timedelta(days=1)
    print(f"final done: {total} races")
    return total


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--snapshot", action="store_true")
    ap.add_argument("--final", action="store_true")
    ap.add_argument("--from", dest="frm")
    ap.add_argument("--to", dest="to")
    ap.add_argument("--window", type=int, default=20, help="締切まで何分以内のレースを取るか")
    ap.add_argument("--out", default=None)
    ap.add_argument("--interval", type=float, default=0.5)
    ap.add_argument("--all-types", action="store_true",
                    help="final時に3連単以外の全券種も保存する")
    ap.add_argument("--with-oriten", action="store_true",
                    help="final時にオリ展も保存する(スナップショットは常時保存)")
    ap.add_argument("--hd")
    ap.add_argument("--jcd")
    ap.add_argument("--rno", type=int)
    a = ap.parse_args()
    if a.snapshot:
        snapshot(a.window, a.out or "odds_snapshots", a.interval)
    elif a.final:
        if not (a.frm and a.to):
            ap.error("--final には --from と --to が必要")
        final(a.frm, a.to, a.out or "odds_final", a.interval,
              all_types=a.all_types, with_oriten=a.with_oriten)
    elif a.hd and a.jcd and a.rno:
        odds = fetch_odds(a.jcd, a.rno, a.hd)
        print(json.dumps(record(a.hd, a.jcd, a.rno, odds), ensure_ascii=False))
        print(f"{len(odds)} combos", file=sys.stderr)
    else:
        ap.error("--snapshot / --final / --hd --jcd --rno のいずれか")


if __name__ == "__main__":
    main()
