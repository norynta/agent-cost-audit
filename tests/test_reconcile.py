import re
import shutil
import subprocess
import unittest
from pathlib import Path


class TestReconcile(unittest.TestCase):
    @unittest.skipUnless(shutil.which("node"), "requires node")
    def test_matching_and_validation(self):
        page = (Path(__file__).resolve().parents[1] / "reconcile.html").read_text(encoding="utf-8")
        self.assertIn("connect-src 'none'", page)
        self.assertNotRegex(page, r"<script[^>]*src=|fetch\(|XMLHttpRequest")
        engine = re.search(r'<script id="engine">(.+?)</script>', page, re.S).group(1)
        subprocess.run(["node"], input=engine + r"""
const assert=require('node:assert/strict');
const h='request_id,cost_usd\n';
const a=reconcile(h+'a,0.11\nb,0.2\nc,9\nd,0\ne,0.2\ne,0.2',
                  h+'b,0.20\na,0.110000001\nc,8.99\ne,0.4\nf,2');
assert.equal(a.difference,'-0.009999999');
assert.equal(a.comparable,3);
assert.equal(a.review,5);
assert.deepEqual(a.rows.map(r=>r.reason),['Price difference','Matched','Price difference','Internal only','Duplicate ID','Provider only']);
assert.equal(a.rows[4].internal_rows,2);
assert.equal(a.rows[4].difference,'');
assert.equal(reconcile(h+'a,1',h+'a,1\na,1').comparable,0);
assert.equal(reconcile(h+'a,1',h+'A,1').comparable,0);
assert.equal(reconcile(h+'a,1',h+'a,1.0').review,0);
assert.equal(reconcile('\uFEFFrequest_id,cost_usd\r\na,0\r\n',h+'a,0').review,0);
for(const x of ['','a,','a,-1','a,1e2','a,2,3','a,0.0000000001','=bad,2','a,NaN','a, 1','<x>,2'])
  assert.throws(()=>reconcile(h+x,h+'b,1'));
assert.throws(()=>reconcile(h+'a,1\n'.repeat(25001),h+'a,1'));
""", text=True, check=True)
