"""「攻め方」データ(選手×場×枠の決まり手内訳・前づけ傾向)を生成する。

枠基準で集計する: その枠からどう攻めて勝つか(決まり手)、
どれくらい前づけするか(実進入コース<枠)、平均進入コース・平均ST。

データ源は公式Kファイル由来の data/events.csv.gz のみ。
出力 attack.json はアプリの「攻め方」表と将来の静的サイトで読む。

使い方:
  python build_attack.py [--from 20250101] [--to 20270101] [--out attack.json]
"""
import argparse
import json
import os
from collections import defaultdict

import pandas as pd

FIELDS = ["n", "w1", "w2", "w3", "nige", "sashi", "makuri", "makurasashi",
          "nuki", "megumare", "maezuke", "course_sum", "st_sum", "st_n"]
KIM = {"逃げ": "nige", "差し": "sashi", "まくり": "makuri",
       "まくり差し": "makurasashi", "抜き": "nuki", "恵まれ": "megumare"}


def blank():
    return {f: 0 for f in FIELDS}


def build(ev):
    players = defaultdict(lambda: defaultdict(lambda: defaultdict(blank)))
    venue_course = defaultdict(lambda: defaultdict(blank))
    names = {}
    kim_of = {}
    for row in ev.itertuples():
        kim_of[(row.hd, row.jcd, row.rno)] = row.kim
    for row in ev.itertuples():
        jcd = f"{int(row.jcd):02d}"
        course = int(row.course) if pd.notna(row.course) else int(row.waku)
        names[str(row.toban)] = row.name
        for store in (players[str(row.toban)][jcd][str(int(row.waku))],
                      venue_course[jcd][str(int(row.waku))]):
            store["n"] += 1
            if row.finish == 1:
                store["w1"] += 1
                f = KIM.get(kim_of.get((row.hd, row.jcd, row.rno)))
                if f:
                    store[f] += 1
            elif row.finish == 2:
                store["w2"] += 1
            elif row.finish == 3:
                store["w3"] += 1
            if course < row.waku:
                store["maezuke"] += 1
            store["course_sum"] += course
            if pd.notna(row.st):
                store["st_sum"] = round(store["st_sum"] + float(row.st), 3)
                store["st_n"] += 1

    def compact(d):
        return {k: [v[f] for f in FIELDS] for k, v in d.items()}

    # 走数3未満のセルは落とす(表示は場×枠基準率で平滑化する)
    pruned = {}
    for toban, venues in players.items():
        pv = {}
        for jcd, courses in venues.items():
            pc = {k: v for k, v in courses.items() if v["n"] >= 3}
            if pc:
                pv[jcd] = compact(pc)
        if pv:
            pruned[toban] = {"venue": pv}
    return {
        "meta": {"fields": FIELDS},
        "players": pruned,
        "venue_waku": {jcd: compact(courses)
                         for jcd, courses in venue_course.items()},
    }


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--from", dest="frm", default="20250101")
    ap.add_argument("--to", dest="to", default="20270101")
    ap.add_argument("--events", default="data/events.csv.gz")
    ap.add_argument("--out", default="attack.json")
    a = ap.parse_args()
    ev = pd.read_csv(a.events)
    ev = ev[(ev.hd >= int(a.frm)) & (ev.hd <= int(a.to))]
    data = build(ev)
    data["meta"].update({"by": "waku", "from": a.frm, "to": a.to, "boats": len(ev),
                         "players": len(data["players"])})
    with open(a.out, "w", encoding="utf-8") as fh:
        json.dump(data, fh, ensure_ascii=False, separators=(",", ":"))
    print(f"attack -> {a.out} {os.path.getsize(a.out)} bytes "
          f"players={len(data['players'])} boats={len(ev)}")


if __name__ == "__main__":
    main()
