"""オリ展パース/保存のテスト。

実行: python -m unittest discover -s tests
"""
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from odds3t import parse_oriten_text, fetch_oriten
import collect_odds as co

SAMPLE3 = """data=
1\t3
一　周\tまわり足\t直　線
1\t北川　　太一\t36.11\t5.13\t7.81
2\t山崎　　鉄平\t36.80\t5.33\t7.91
6\t知念　　伶奈\t37.79\t6.02\t7.94
"""

SAMPLE2 = """data=
1\t2
一　周\tまわり足
1\t小野　　信樹\t36.93\t11.37
2\t新田　　洋一\t36.84\t11.30
"""


class FakeResp:
    def __init__(self, status, text):
        self.status_code = status
        self.content = text.encode("utf-8")


class FakeSession:
    def __init__(self, resp=None, exc=None):
        self.resp = resp
        self.exc = exc
        self.urls = []

    def get(self, url, headers=None, timeout=None):
        self.urls.append(url)
        if self.exc:
            raise self.exc
        return self.resp


class TestParseOriten(unittest.TestCase):
    def test_three_items(self):
        ori = parse_oriten_text(SAMPLE3)
        self.assertEqual(ori["labels"], ["一周", "まわり足", "直線"])
        self.assertEqual(ori["boats"]["1"], [36.11, 5.13, 7.81])
        self.assertEqual(ori["boats"]["6"], [37.79, 6.02, 7.94])

    def test_two_items(self):
        ori = parse_oriten_text(SAMPLE2)
        self.assertEqual(ori["labels"], ["一周", "まわり足"])
        self.assertEqual(ori["boats"]["2"], [36.84, 11.30])

    def test_error_page_is_empty(self):
        self.assertEqual(parse_oriten_text("<!doctype html><html>エラー</html>"), {})
        self.assertEqual(parse_oriten_text(""), {})


class TestFetchOriten(unittest.TestCase):
    def test_ok_and_url(self):
        s = FakeSession(FakeResp(200, SAMPLE3))
        ori = fetch_oriten("23", 1, "20270101", session=s)
        self.assertEqual(ori["boats"]["1"][0], 36.11)
        self.assertIn("bc_oriten_20270101_23_01.txt", s.urls[0])

    def test_403_is_empty_not_exception(self):
        s = FakeSession(FakeResp(403, "<html>error</html>"))
        self.assertEqual(fetch_oriten("03", 1, "20270101", session=s), {})

    def test_network_error_is_empty(self):
        s = FakeSession(exc=RuntimeError("boom"))
        self.assertEqual(fetch_oriten("23", 1, "20270101", session=s), {})


class TestRecord(unittest.TestCase):
    def test_oriten_included_with_ts(self):
        s = FakeSession(FakeResp(200, SAMPLE3))
        ori = co.oriten_record("23", 1, "20270101", s)
        self.assertIn("ts", ori)
        rec = co.record("20270101", "23", 1, {(1, 2, 3): 5.5},
                        odds_all={"odds3f": []}, before={"flags": []},
                        oriten=ori)
        self.assertEqual(rec["oriten"]["boats"]["1"], [36.11, 5.13, 7.81])
        self.assertEqual(rec["odds"], {"1-2-3": 5.5})
        self.assertIn("odds_all", rec)
        self.assertIn("before", rec)

    def test_oriten_failure_keeps_other_fields(self):
        s = FakeSession(FakeResp(403, "error"))
        ori = co.oriten_record("03", 1, "20270101", s)
        self.assertIsNone(ori)
        rec = co.record("20270101", "03", 1, {(1, 2, 3): 5.5},
                        odds_all={"odds3f": []}, before={"flags": []},
                        oriten=ori)
        self.assertNotIn("oriten", rec)
        self.assertEqual(rec["odds"], {"1-2-3": 5.5})
        self.assertIn("odds_all", rec)
        self.assertIn("before", rec)


if __name__ == "__main__":
    unittest.main()
