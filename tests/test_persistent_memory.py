import json, sqlite3, tempfile, unittest
from pathlib import Path
from backend.persistent_memory import context, search, refresh, encode

class MemoryTests(unittest.TestCase):
    def test_persist_scope_and_cutoff(self):
        with tempfile.TemporaryDirectory() as temp:
            path=Path(temp)/'memory.sqlite'
            with sqlite3.connect(path) as db:
                db.executescript('CREATE TABLE runs(id,symbol,created,result); CREATE TABLE predictions(id,symbol,generated_at,target,horizon,payload); CREATE TABLE prediction_outcomes(prediction,verified_at,payload);')
                for i in range(1,10):
                    db.execute('INSERT INTO runs VALUES(?,?,?,?)',(str(i),'BILI',f'2026-11-{i:02d}T12:00:00+00:00',encode({'version':'v1','metrics':{'M00':{'mae':i}},'horizon':1})))
                db.execute('INSERT INTO runs VALUES(?,?,?,?)',('other','600487.SH','2026-11-01T12:00:00+00:00','{}'))
                db.execute('INSERT INTO predictions VALUES(?,?,?,?,?,?)',('p','BILI','2026-11-01T12:00:00+00:00','2026-11-02',1,'{"version":"v1","price":10}'))
                db.execute('INSERT INTO prediction_outcomes VALUES(?,?,?)',('p','2026-11-08T12:00:00+00:00','{"actual_close":9,"return_absolute_error":0.1}'))
                cutoff='2026-11-07T12:00:00+00:00'
                first=context(db,'BILI',cutoff)
                self.assertIn('model:1',[r['id'] for r in first]); self.assertNotIn('model:9',[r['id'] for r in first]); self.assertNotIn('error:p',[r['id'] for r in first])
                refresh(db,'600487.SH',cutoff)
                self.assertEqual([r['source_id'] for r in search(db,'600487.SH',cutoff)],['other'])
            with sqlite3.connect(path) as db:
                late=context(db,'BILI','2026-11-10T00:00:00+00:00')
                self.assertIn('error:p',[r['id'] for r in late]); self.assertEqual(first,context(db,'BILI',cutoff))
                self.assertEqual(len(search(db,'BILI',cutoff,query='historical_research_not_forecast')),7)
                self.assertEqual(len(context(db,'BILI',cutoff,max_bytes=2)),0)
                self.assertEqual(db.execute('SELECT count(*) FROM runs').fetchone()[0],10)
    def test_invalid_cutoff(self):
        with sqlite3.connect(':memory:') as db:
            with self.assertRaises(ValueError): context(db,'BILI','2026-12-01')
