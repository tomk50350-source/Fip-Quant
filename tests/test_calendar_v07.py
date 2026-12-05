"""Controlled calendar fixture, not a real 2027 exchange calendar."""
import json
import sqlite3
import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import patch
import pandas as pd
from backend.forward_eval import initialize_forward, enroll, active_cohort, evidence

class CalendarFixture:
    def __init__(self):
        self.all=list(pd.bdate_range('2026-12-03',periods=70))
        self.size=21
    @property
    def last_session(self): return self.all[self.size-1]
    def days(self): return self.all[:self.size]
    def is_session(self,s): return pd.Timestamp(s) in self.days()
    def sessions_in_range(self,first,last):
        return [x for x in self.days() if pd.Timestamp(first)<=x<=pd.Timestamp(last)]
    def session_open(self,s): return pd.Timestamp(s,tz='UTC')+pd.Timedelta(hours=1,minutes=30)
    def session_close(self,s): return pd.Timestamp(s,tz='UTC')+pd.Timedelta(hours=7)
    def upcoming(self,config,after,n): return [x.date().isoformat() for x in self.days() if x>pd.Timestamp(after)][:n]

class CalendarTests(unittest.TestCase):
    def test_pending_cohort_resolves_without_reset_or_backfill(self):
        cal=CalendarFixture(); first='2026-12-03'; registered=datetime(2026,12,3,1,5,tzinfo=timezone.utc)
        config={'region':'CN'}
        with sqlite3.connect(':memory:') as db, patch('backend.forward_eval.calendar',return_value=cal), patch('backend.forward_eval.next_sessions',side_effect=cal.upcoming), patch('backend.forward_eval.instrument_config',return_value=config):
            db.row_factory=sqlite3.Row
            db.execute('CREATE TABLE predictions(id TEXT PRIMARY KEY,issued_session TEXT,horizon INTEGER,generated_at TEXT,cutoff TEXT,payload TEXT)')
            initialize_forward(db)
            c=enroll(db,'600487.SH',config,'v1',first,'2026-12-02',registered)
            self.assertTrue(c['calendar_pending']); self.assertIsNone(c['last_session']); identifier=c['id']
            self.assertEqual(enroll(db,'600487.SH',config,'v1','2026-12-04',first,registered+timedelta(days=1))['id'],identifier)
            cutoff=registered+timedelta(minutes=10); verified=registered+timedelta(hours=7)
            def stamp(t): return t.isoformat(timespec='microseconds')
            db.execute('INSERT INTO predictions VALUES(?,?,?,?,?,?)',('p',first,1,stamp(registered),stamp(cutoff),json.dumps({'version':'v1','shadows':{'no-ai':{'forecast':{'training_end':'2026-12-02'}}}})))
            for mode in ('no-ai','m00'):
                db.execute('INSERT INTO shadow_outcomes VALUES(?,?,?,?,?,?)',('p',mode,identifier,c['recipes']['no-ai']['fingerprint'] if mode=='no-ai' else None,stamp(verified),json.dumps({'return_absolute_error':.1,'probability_brier':.25,'return_interval_covered':True,'return_interval_width':.3})))
            after=registered+timedelta(days=4,hours=7)
            e=evidence(db,c,config,1,'no-ai',after)
            self.assertEqual(e['paired'],1); self.assertGreater(e['unpaired_due_sessions'],0); self.assertFalse(e['qualified'])
            cal.size=70
            later=active_cohort(db,'600487.SH','v1','2027-01-04')
            self.assertEqual(later['id'],identifier); self.assertEqual(later['train_through'],'2026-12-02'); self.assertEqual(later['last_session'],cal.all[39].date().isoformat())
            self.assertEqual(db.execute('SELECT last_session FROM forward_cohorts WHERE id=?',(identifier,)).fetchone()[0],'')
            self.assertEqual(evidence(db,later,config,1,'no-ai',after)['paired'],1)
            end=cal.session_close(later['last_session']).to_pydatetime()+timedelta(hours=1)
            self.assertTrue(evidence(db,later,config,1,'no-ai',end)['mature']); self.assertFalse(evidence(db,later,config,20,'no-ai',end)['mature'])
            self.assertFalse(evidence(db,later,config,1,'no-ai',end)['qualified'])
            with self.assertRaises(sqlite3.IntegrityError): db.execute('UPDATE forward_cohort_bounds_v07 SET last_session=?',('2027-12-31',))
            self.assertEqual(db.execute('SELECT count(*) FROM forward_cohorts').fetchone()[0],1)
