import json, sqlite3, tempfile, unittest
from pathlib import Path
from backend.durable_jobs import initialize, register, claim, recover, finish

class DurableTests(unittest.TestCase):
    def test_crash_recovery_same_id_no_replay_done_or_paid(self):
        with tempfile.TemporaryDirectory() as temp:
            p=Path(temp)/'jobs.sqlite'
            with sqlite3.connect(p) as db:
                db.execute('CREATE TABLE jobs(id PRIMARY KEY,kind,args,status,created,finished,summary,error)')
                initialize(db)
                for job,kind,status in [('a','backtest','queued'),('b','sync','queued'),('c','paid','running'),('d','backtest','paused')]:
                    db.execute('INSERT INTO jobs VALUES(?,?,?,?,?,NULL,NULL,NULL)',(job,kind,'{"snapshot":"abc"}',status,'2026-12-05'))
                    if job!='c': register(db,job,'v1',{'matrix':[[1,None]]} if job=='a' else None)
                self.assertEqual(claim(db,'a','v1'),('backtest',{'snapshot':'abc'},{'matrix':[[1,None]]}))
                self.assertIsNone(claim(db,'a','v1'))
                claim(db,'b','v1'); finish(db,'b',{'ok':True})
            with sqlite3.connect(p) as db:
                self.assertEqual(recover(db,'v1'),['a'])
                self.assertEqual(claim(db,'a','v1')[2],{'matrix':[[1,None]]})
                finish(db,'a',{'run_id':'x'})
                self.assertEqual(recover(db,'v1'),[])
                self.assertEqual(dict(db.execute('SELECT id,status FROM jobs')),{'a':'done','b':'done','c':'failed','d':'paused'})
                self.assertEqual(db.execute('SELECT attempts FROM job_replay_v07 WHERE job="a"').fetchone()[0],2)
    def test_restart_limit_and_changed_version(self):
        with sqlite3.connect(':memory:') as db:
            db.execute('CREATE TABLE jobs(id PRIMARY KEY,kind,args,status,created,finished,summary,error)'); initialize(db)
            for key in ('a','b'):
                db.execute('INSERT INTO jobs VALUES(?,?,?,?,?,NULL,NULL,NULL)',(key,'sync','{}','queued','x')); register(db,key,'v1')
            for _ in range(3):
                self.assertIsNotNone(claim(db,'a','v1')); recover(db,'v1')
            self.assertIsNone(claim(db,'a','v1'))
            self.assertEqual(recover(db,'v2'),[])
            self.assertEqual(dict(db.execute('SELECT id,status FROM jobs')),{'a':'failed','b':'failed'})
