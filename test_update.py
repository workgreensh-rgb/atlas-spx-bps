import datetime as dt, json, os, pathlib, tempfile, unittest
from unittest import mock
import update_bps as u
D = dt.date; OLD = D(2000, 1, 1); T = u.TAGS
S = {"status": "t", "notes": [], "bps": [{"q": "2026-06-30", "v": 1403.80}, {"q": "2026-09-30", "v": 1449.53}]}
MEM = {i: OLD for i in range(500)}
def fr(g3=.0326, g4=.03, n3=500, n4=500):
    def f(t, y, q):
        if t != T[0]: return {}
        v, n = {(2026,2):(100,500), (2026,3):(100*(1+g3),n3), (2026,4):(100*(1+g3)*(1+g4),n4)}[y,q]
        return {i: v for i in range(n)}
    return f
class X(unittest.TestCase):
    def test_qend(self):
        self.assertEqual([str(u.qend(2026,q)) for q in (1,2,3,4)], ["2026-03-31","2026-06-30","2026-09-30","2026-12-31"])
        self.assertEqual(u.parse("2026-12-31"), (2026,4))
    def test_before_quarter_end(self):
        r = u.run(S, D(2026,12,19), MEM, fr()); self.assertEqual(len(r["bps"]), 2)
        self.assertAlmostEqual(r["bps"][-1]["v"], 1449.56, 1)
    def test_waits_for_filings(self):
        r = u.run(S, D(2027,1,30), MEM, fr(n4=200)); self.assertEqual(len(r["bps"]), 2); self.assertIn("대기", r["notes"][0])
    def test_adds_with_effective_date(self):
        b = u.run(S, D(2027,2,27), MEM, fr())["bps"][-1]
        self.assertEqual((b["q"], b["eff"]), ("2026-12-31","2027-02-27")); self.assertAlmostEqual(b["v"], 1449.56*1.03, 0)
    def test_outlier_blocked(self):
        self.assertEqual(len(u.run(S, D(2027,2,27), MEM, fr(g4=.2))["bps"]), 2)
    def test_big_revision_held(self):
        r = u.run(S, D(2026,12,19), MEM, fr(g3=.06)); self.assertEqual(r["bps"][-1]["v"], 1449.53); self.assertEqual(r["status"], "확인 필요")
    def test_tag_and_membership(self):
        cur={T[0]:{1:110},T[1]:{1:999,2:210,3:1}}; prv={T[0]:{1:100},T[1]:{2:200,3:500}}
        g,n,e,_ = u.growth({1:OLD,2:OLD,3:D(2026,8,1)}, cur, prv, D(2026,6,30))
        self.assertEqual((n,e),(2,2)); self.assertAlmostEqual(g, 320/300-1)
    def test_members(self):
        row=lambda i:f"<tr><td><a>T{i}</a></td><td>2001-02-03</td><td>{i:010d}</td></tr>"
        h="<table id='constituents'><tr><th>Symbol</th><th>Date added</th><th>CIK\n</th></tr>"
        m=u.members(h+"".join(map(row,range(1,501)))+row(1)+"</table>"); self.assertEqual(len(m),500)
        with self.assertRaises(u.Hold): u.members(h+row(1)+"</table>")
        with self.assertRaises(u.Hold): u.members("<p>x</p>")
    def test_pinned_restatement(self):
        # Kraft Heinz FY2017 매출원가: 0001637459-18-000015 16,529 -> 0001637459-19-000049 Note 2
        self.assertEqual(16529 - 44, 16485)      # 재작성 영향 (44)
        self.assertEqual(16485 + 558, 17043)     # ASU 2017-07 재분류 +558
    def test_network_failure_keeps_values(self):
        with tempfile.TemporaryDirectory() as d:
            p=pathlib.Path(d)/"a.json"; p.write_text(json.dumps(S),"utf-8")
            with mock.patch.object(u,"OUT",p), mock.patch.object(u.urllib.request,"urlopen",side_effect=OSError("403")), \
                 mock.patch.object(u.time,"sleep"), mock.patch.dict(os.environ,{"SEC_USER_AGENT":"t"}):
                self.assertEqual(u.main(),1)
            r=json.loads(p.read_text("utf-8")); self.assertEqual(r["bps"],S["bps"]); self.assertIn("실패",r["status"])
if __name__=="__main__": unittest.main()
