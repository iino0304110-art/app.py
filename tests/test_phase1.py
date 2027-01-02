"""フェーズ1のテスト: Kパーサ / オッズパーサ / 平滑化 / EV計算。

実行: python -m unittest discover -s tests
probeサンプル(../../probe/)があれば実ファイルでも検証する。
"""
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import fetch_history as fh
from odds3t import parse_odds3t_html, ev_rows

K_SAMPLE = """STARTK
21KBGN
芦　屋［成績］      1/ 2      テスト杯  第 1日

   1R       テスト                 H1800m  晴　  風  西　　 3m  波　  3cm
  着 艇 登番 　選　手　名　　ﾓｰﾀｰ ﾎﾞｰﾄ 展示 進入 ｽﾀｰﾄﾀｲﾐﾝｸ ﾚｰｽﾀｲﾑ まくり　　
-------------------------------------------------------------------------------
  01  3 4001 テスト　　太郎 10  100  6.80   3    0.10     1.50.0
  02  1 4002 テスト　　次郎 11  101  6.85   1    0.15     1.51.0
  03  2 4003 テスト　　三郎 12  102  6.90   2    0.20     1.52.0
  04  4 4004 テスト　　四郎 13  103  6.91   4    0.18      .  .
  05  5 4005 テスト　　五郎 14  104  6.92   5    0.22      .  .
  F   6 4006 テスト　　六郎 15  105  6.93   6    F.01      .  .

        ２連単   3-1       1500  人気     5
        ３連単   3-1-2     8000  人気    20
"""


def odds_html():
    """実ページと同じ構造(1着艇ごとの列グループ)の最小HTML。"""
    head = "".join(f"<td>{i}</td><td>選手{i}</td>" for i in range(1, 7))
    rows = [f"<tr>{head}</tr>"]
    # 各グループ: 2着ブロック4つ x 3着4つ = 20行。オッズは combo の数字を並べた値
    blocks = []
    for first in range(1, 7):
        grp = []
        for second in range(1, 7):
            if second == first:
                continue
            thirds = [t for t in range(1, 7) if t not in (first, second)]
            for k, third in enumerate(thirds):
                val = first * 100 + second * 10 + third
                if k == 0:
                    grp.append(f"<td>{second}</td><td>{third}</td>"
                               f"<td class='oddsPoint'>{val}.0</td>")
                else:
                    grp.append(f"<td>{third}</td><td class='oddsPoint'>{val}.0</td>")
        blocks.append(grp)
    for r in range(20):
        rows.append("<tr>" + "".join(blocks[g][r] for g in range(6)) + "</tr>")
    return "<table>" + "".join(rows) + "</table>"


class TestKParser(unittest.TestCase):
    def test_sample(self):
        boats, races = fh.parse_k_text(K_SAMPLE, "20260102")
        self.assertEqual(len(boats), 6)
        self.assertEqual(len(races), 1)
        b = boats[0]
        self.assertEqual((b["jcd"], b["rno"], b["waku"], b["toban"]), ("21", 1, 3, "4001"))
        self.assertEqual((b["finish"], b["course"], b["kim"]), (1, 3, "まくり"))
        self.assertEqual(b["st"], 0.10)
        self.assertEqual((b["tri"], b["pay3t"], b["pay2t"]), ("3-1-2", 8000, 1500))
        f = boats[5]
        self.assertIsNone(f["finish"])
        self.assertIsNone(f["st"])  # F.01 は数値STにしない

    def test_probe_file_if_present(self):
        path = os.path.join(os.path.dirname(__file__), "..", "..", "probe", "k260102.txt")
        if not os.path.exists(path):
            self.skipTest("probe sample not present")
        boats, races = fh.parse_k_text(open(path, encoding="utf-8").read(), "20260102")
        self.assertEqual(len(races), 191)
        self.assertEqual(len(boats), 1144)
        first = boats[0]
        self.assertEqual((first["jcd"], first["toban"], first["kim"], first["pay3t"]),
                         ("21", "5158", "逃げ", 2670))


class TestStats(unittest.TestCase):
    def test_build_stats_windows_and_counts(self):
        boats, _ = fh.parse_k_text(K_SAMPLE, "20260102")
        stats = fh.build_stats(boats, "20260102")
        p = stats["players"]["4001"]["course"]["3"]["y1"]
        cnt = dict(zip(fh.COUNT_FIELDS, p))
        self.assertEqual((cnt["n"], cnt["w1"], cnt["makuri"]), (1, 1, 1))
        # 1コースでまくられて負けた選手
        p1 = dict(zip(fh.COUNT_FIELDS,
                      stats["players"]["4002"]["course"]["1"]["y1"]))
        self.assertEqual((p1["n"], p1["w2"], p1["lose_makuri"]), (1, 1, 1))
        self.assertIn("21", stats["venue_course"])


class TestOddsParser(unittest.TestCase):
    def test_synthetic_120(self):
        odds = parse_odds3t_html(odds_html())
        self.assertEqual(len(odds), 120)
        self.assertEqual(odds[(1, 2, 3)], 123.0)
        self.assertEqual(odds[(6, 5, 4)], 654.0)

    def test_probe_file_if_present(self):
        path = os.path.join(os.path.dirname(__file__), "..", "..", "probe",
                            "odds_past_pc.html")
        if not os.path.exists(path):
            self.skipTest("probe sample not present")
        odds = parse_odds3t_html(open(path, encoding="utf-8").read())
        self.assertEqual(len(odds), 120)
        self.assertEqual(odds[(1, 2, 3)], 5.5)   # 2020-06-10 桐生9R 締切時
        self.assertEqual(odds[(1, 2, 4)], 6.8)

    def test_missing_odds_skipped(self):
        html = odds_html().replace(">123.0<", ">-<")
        odds = parse_odds3t_html(html)
        self.assertEqual(len(odds), 119)
        self.assertNotIn((1, 2, 3), odds)


class TestSmoothAndEV(unittest.TestCase):
    def test_smooth_rate(self):
        import app
        # n=0 は基準率そのもの、nが増えると実績に寄る
        self.assertAlmostEqual(app.smooth_rate(0, 0, 0.5), 0.5)
        self.assertAlmostEqual(app.smooth_rate(10, 10, 0.5), 25 / 40)
        self.assertGreater(app.smooth_rate(90, 100, 0.5), 0.8)

    def test_ev_rows(self):
        rows = ev_rows({(1, 2, 3): 0.2, (1, 2, 4): 0.1},
                       {(1, 2, 3): 5.5, (1, 2, 4): 20.0, (2, 1, 3): 9.9})
        self.assertEqual(rows[0][0], (1, 2, 4))
        self.assertAlmostEqual(rows[0][3], 2.0)
        self.assertAlmostEqual(rows[1][3], 1.1)

    def test_trifecta_all_120(self):
        import app
        p, all_rows = app.trifecta([60, 50, 40, 30, 20, 10], top=None)
        self.assertEqual(len(all_rows), 120)
        self.assertAlmostEqual(sum(pr for pr, _ in all_rows), 1.0, places=6)
        _, top6 = app.trifecta([60, 50, 40, 30, 20, 10])
        self.assertEqual(len(top6), 6)


if __name__ == "__main__":
    unittest.main()


class TestArchiveParsers(unittest.TestCase):
    def test_k_weather_and_payouts(self):
        boats, races = fh.parse_k_text(K_SAMPLE, "20260102")
        # サンプルには天候なし。probeがあれば実値で確認
        path = os.path.join(os.path.dirname(__file__), "..", "..", "probe", "k260102.txt")
        if os.path.exists(path):
            _, races = fh.parse_k_text(open(path, encoding="utf-8").read(), "20260102")
            r = races[0]
            self.assertEqual((r["weather"], r["wind_dir"], r["wind_m"], r["wave_cm"]),
                             ("雪", "西", 8, 8))
            self.assertEqual((r["pay3f"], r["pay2f"], r["pay1t"], r["pop3t"]),
                             (800, 840, 100, 11))
            self.assertIn("1-5:210", r["payk"])

    def test_b_parser_probe(self):
        path = os.path.join(os.path.dirname(__file__), "..", "..", "probe", "b260102.txt")
        if not os.path.exists(path):
            self.skipTest("probe sample not present")
        entries = fh.parse_b_text(open(path, encoding="utf-8").read(), "20260102")
        self.assertEqual(len(entries), 1152)
        e = entries[0]
        self.assertEqual((e["toban"], e["cls"], e["motor"], e["boat"], e["deadline"]),
                         ("5158", "A2", 1, 120, "08:41"))
        self.assertAlmostEqual(e["motor_top2"], 37.09)

    def test_odds_tables_generic(self):
        from odds3t import parse_tables
        html = ("<table><tr><td>1</td><td>選手</td><td class='oddsPoint'>1.5</td></tr></table>"
                "<table><tr><td>締切予定時刻</td><td>10:00</td></tr></table>")
        tables = parse_tables(html)
        self.assertEqual(tables, [[["1", "選手", "1.5"]]])
