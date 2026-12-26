"""Run the same local-only calculator users get on GitHub Pages."""
import re
import shutil
import subprocess
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
PAGE = (ROOT / "support.html").read_text(encoding="utf-8")


class SupportExample(unittest.TestCase):
    def test_local_and_links(self):
        for restriction in ("connect-src 'none'", "form-action 'none'", "default-src 'none'"):
            self.assertIn(restriction, PAGE)
        self.assertNotRegex(
            PAGE,
            r"<script[^>]*src=|fetch\(|XMLHttpRequest|sendBeacon|localStorage|sessionStorage|"
            r"indexedDB|document\.cookie|innerHTML|<form|buy\.stripe\.com",
        )
        self.assertIn("runtime.norynta.com/request/team?utm_source=support-example", PAGE)
        self.assertIn("scope.html?from=support", PAGE)
        self.assertIn("runtime.norynta.com/docs?utm_source=support-example", PAGE)
        for file in ("index.html", "README.md"):
            self.assertIn("support.html", (ROOT / file).read_text(encoding="utf-8"))
        self.assertIn("['support','Support example']", (ROOT / "scope.html").read_text())

    @unittest.skipUnless(shutil.which("node"), "requires node")
    def test_actual_calculator(self):
        engine = re.search(r'<script id="engine">(.+?)</script>', PAGE, re.S).group(1)
        subprocess.run(["node"], input=engine + r"""
const assert = require('node:assert/strict')
const sample = resolutionCost(SAMPLE_CALLS, SAMPLE_OUTCOMES)
assert.equal(sample.total, 840000000n)
assert.equal(sample.other, 460000000n)
assert.equal(sample.rate, '$0.42')
assert.equal(sample.warning, '')
assert.equal(sample.calls, 7)
assert.equal(sample.count, 5)
assert.equal(sample.resolved, 2)
assert.equal(sample.groups.reduce((sum,g) => sum + g.cost, 0n), sample.total)
const c = CALLS + '\n', o = OUTCOMES + '\n'
const check = (a,b) => resolutionCost(c+a, o+b)
const mixed = check('req1,one,0.10\nreq2,one,0.20\nreq3,two,1.3', 'one,resolved\nunseen,resolved')
assert.equal(mixed.rate, '$1.60')
assert.equal(mixed.resolved, 1)
assert.equal(mixed.other, 1300000000n)
assert.match(mixed.warning, /missing an outcome: 1/)
assert.match(mixed.warning, /no matching call: 1/)
assert.doesNotMatch(summary(mixed, 'Local'), /req1|unseen|req2|req3/)
assert.equal(check('A,z,0.000000001\na,y,0.000000009','z,resolved\ny,resolved').rate,'$0.000000005')
assert.equal(check('a,z,0.000000001\nb,b,0\nc,c,0','z,resolved\nb,resolved\nc,resolved').rate,'Under $0.000000001')
assert.equal(check('a,z,0','z,resolved').rate, '$0.00')
assert.equal(check('a,z,2','z,pending').rate, 'Unavailable')
assert.equal(check('a,Z,2','z,resolved').resolved, 0)
assert.equal(check('a,z,2','').total, 2000000000n)
assert.equal(check('a,constructor,2','constructor,resolved').rate,'$2.00')
assert.equal(check('a,z,123456789012.123456789','z,resolved').rate, '$123,456,789,012.123456789')
assert.equal(resolutionCost('\uFEFF'+CALLS+'\r\nR,X,0.5\r\n',o+'X,resolved\n').rate,'$0.50')
for(const x of ['', 'a,b,-1','a,b,1e2','a,b,0.0000000001','a,b,1000000000000',
                 'r,a,1\nr,a,1','a,b,1\n\na,c,2','r,a,2\nr,b,0.7','<x>,x,0.8',
                 'r,=x,2','a,,1','a,c,','a,c,NaN','a,c,0,1','r,b, 1','r,b,Infinity',
                 'name@example.com,c,12']) assert.throws(() => check(x, 'b,resolved'))
for(const y of ['b,','b,unknown','b,resolved\nb,resolved','b,resolved\nb,reopened',
                 'b,missing','b,Resolved','b,toString','b,resolved,c']) {
  assert.throws(() => check('r,b,1', y))
}
assert.throws(() => resolutionCost('case_id,cost_usd\nb,1',o+'b,resolved'))
assert.throws(() => resolutionCost(c+'a,b,1','case_id,result\nb,resolved'))
const bulk = Array.from({length:25000}, (_,i) => i+',x,0.0000001').join('\n')
assert.equal(check(bulk,'x,resolved').rate,'$0.0025')
assert.throws(() => check(bulk+'\nlast,x,1','x,resolved'), /25,000/)
""", text=True, check=True)
