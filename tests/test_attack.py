"""攻め方データ(build_attack.py)のテスト。"""
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import pandas as pd

import build_attack as ba


def sample_ev():
    rows = []
    # 選手4001が場24・4枠からまくり勝ち、前づけ(進入3)
    rows.append(dict(hd=20260101, jcd=24, rno=1, waku=4, toban=4001,
                     name="テスト", finish=1, course=3, st=0.10, kim="まくり"))
    rows.append(dict(hd=20260101, jcd=24, rno=1, waku=1, toban=4002,
                     name="相手", finish=2, course=1, st=0.15, kim="まくり"))
    for i in range(3):
        rows.append(dict(hd=20260102 + i, jcd=24, rno=1, waku=4, toban=4001,
                         name="テスト", finish=5, course=4, st=0.20,
                         kim="逃げ"))
    return pd.DataFrame(rows)


class TestBuildAttack(unittest.TestCase):
    def test_counts_by_waku(self):
        d = ba.build(sample_ev())
        F = d["meta"]["fields"]
        c = dict(zip(F, d["players"]["4001"]["venue"]["24"]["4"]))
        self.assertEqual(c["n"], 4)
        self.assertEqual(c["w1"], 1)
        self.assertEqual(c["makuri"], 1)
        self.assertEqual(c["maezuke"], 1)  # 4枠→3コース進入
        self.assertAlmostEqual(c["course_sum"], 3 + 4 * 3)
        base = dict(zip(F, d["venue_waku"]["24"]["4"]))
        self.assertEqual(base["n"], 4)

    def test_small_cells_pruned(self):
        d = ba.build(sample_ev())
        # 4002は走数1なのでセルごと落ちる
        self.assertNotIn("4002", d["players"])


if __name__ == "__main__":
    unittest.main()
