"""SQLite schema/query tests only, temporary in-memory DB; no network or PostgreSQL tests."""
import sqlite3, unittest
from pathlib import Path
P = Path(__file__).resolve().parent / "sqlite"
START='2026-11-29T17:00:00.000000Z'; END='2026-12-06T17:00:00.000000Z'
T='2026-11-30T01:00:00.000000Z'
class DatabaseTest(unittest.TestCase):
    def setUp(self):
        self.db=sqlite3.connect(':memory:')
        self.db.executescript((P/'01_schema_sqlite.sql').read_text())
        self.db.executescript((P/'02_solo_optional_sqlite.sql').read_text())
        for i in range(1,6):
            self.db.execute('INSERT INTO accounts VALUES (?,?,?,?,?,?,?,?,?,?)',(i,f'user{i}',f'User {i}',b'x'*32,b'y'*16,600000,'ADMIN' if i==1 else 'PLAYER','ACTIVE',T,T))
        self.db.execute('INSERT INTO typing_texts VALUES (?,?,?,?)',('text','ACTIVE',1,T))
        self.db.execute('INSERT INTO typing_text_versions VALUES (?,?,?,?,?,?,?,?,?,?)',('v1','text',1,'Sample','MEDIUM',200,'text/v1.txt','a'*64,1,T))
        for i in range(1,6):self.db.execute('INSERT INTO races VALUES (?,?,?,?,?,?)',(f'r{i}','v1',T,T,8,'ALL_TERMINAL'))
        self.db.commit()
    def tearDown(self):self.db.close()
    def add(self,r='r1',a=2,rank=1,c=180,d=30000000000,t=T,status='COMPLETED',reason=None):
        self.db.execute('INSERT INTO race_results(race_id,account_id,status,rank,correct_chars,duration_ns,finished_at,dnf_reason) VALUES (?,?,?,?,?,?,?,?)',(r,a,status,rank,c,d,t,reason))
    def reject(self,**kwargs):
        with self.assertRaises(sqlite3.IntegrityError):self.add(**kwargs)
    def leaderboard(self):return self.db.execute((P/'03_weekly_leaderboard_sqlite.sql').read_text(),dict(start_utc=START,end_utc=END,page_size=20,offset=0)).fetchall()
    def test_duplicate_result(self):self.add();self.reject(rank=2)
    def test_duplicate_rank(self):self.add();self.reject(a=3)
    def test_fk(self):self.reject(a=99)
    def test_rank_null(self):self.reject(rank=None)
    def test_bad_duration(self):self.reject(d=0)
    def test_bad_dnf(self):self.reject(status='DNF',reason='TIMEOUT')
    def test_two_dnf(self):
        for a in [2,3]:self.add(a=a,status='DNF',rank=None,c=None,d=None,t=None,reason='TIMEOUT')
        self.assertEqual(self.db.execute('SELECT COUNT(*) FROM race_results').fetchone()[0],2)
    def test_rank_gap(self):self.add(rank=3);self.assertEqual(self.leaderboard()[0][0],1)
    def test_accuracy_boundary(self):
        self.add(c=160);self.add(a=3,rank=2,c=159)
        self.assertEqual([x[1] for x in self.leaderboard()],[2])
    def test_best_and_tie_accuracy(self):
        self.add(c=180,d=36000000000);self.add(r='r2',c=160,d=40000000000)
        self.add(a=3,rank=2,c=190,d=38000000000)
        self.add(r='r3',a=4,c=150,d=10000000000)
        self.assertEqual([x[1] for x in self.leaderboard()],[3,2])
    def test_week_boundary(self):
        self.add(t=START);self.add(r='r2',a=3,t=END)
        self.assertEqual([x[1] for x in self.leaderboard()],[2])
    def test_exact_order(self):
        self.add(c=180,d=30000000000);self.add(a=3,rank=2,c=180,d=29999999999)
        self.assertEqual([x[1] for x in self.leaderboard()],[3,2])
    def test_personal_record(self):
        self.add(c=180,d=30000000000);self.add(r='r2',c=160,d=50000000000)
        rows=self.db.execute((P/'04_personal_record_sqlite.sql').read_text(),{'account_id':2}).fetchall()
        self.assertEqual(len(rows),1);self.assertEqual(rows[0][1],'r1')
    def test_history_dnf(self):
        self.add(status='DNF',rank=None,c=None,d=None,t=None,reason='TIMEOUT')
        rows=self.db.execute((P/'05_history_sqlite.sql').read_text(),dict(account_id=2,page_size=20,offset=0)).fetchall()
        self.assertEqual(rows[0][3],'DNF')
    def test_rollback(self):
        self.add();self.db.rollback();self.assertEqual(self.db.execute('SELECT COUNT(*) FROM race_results').fetchone()[0],0)
    def test_restrict(self):
        with self.assertRaises(sqlite3.IntegrityError):self.db.execute("DELETE FROM typing_text_versions WHERE text_version_id='v1'")
    def test_solo_excluded(self):
        self.db.execute('INSERT INTO solo_results VALUES (?,?,?,?,?,?,?)',('p1',2,'v1',200,1000000000,T,T))
        self.assertEqual(self.leaderboard(),[])
if __name__=='__main__':unittest.main(verbosity=2)
