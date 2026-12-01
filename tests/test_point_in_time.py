import unittest
import numpy as np
from threadpoolctl import threadpool_limits
from backend.quant import fit_predict, VERSION

class PointInTimeRegression(unittest.TestCase):
    def test_tree_does_not_use_later_availability(self):
        rng=np.random.default_rng(42)
        x=rng.normal(size=(202,12)); y=0.035*x[:,9]+0.008*rng.normal(size=202)
        train=np.arange(180); earlier=np.array([180]); later=np.array([180,181])
        x[181,9:]=np.nan
        with threadpool_limits(limits=2):
            p=fit_predict(x,y,train,earlier,['M00','M04-T'],1)[0]['M04-T'][0]
            q=fit_predict(x,y,train,later,['M00','M04-T'],1)[0]['M04-T'][0]
            self.assertAlmostEqual(p,q,places=12)
            # A missing current benchmark is supported by the tree itself.
            r=fit_predict(x,y,train,np.array([181]),['M00','M04-T'],1)[0]['M04-T'][0]
            self.assertTrue(np.isfinite(r))
    def test_missing_training_benchmark(self):
        rng=np.random.default_rng(1); x=rng.normal(size=(202,12)); y=x[:,0]*.02
        x[20,9:]=np.nan
        with threadpool_limits(limits=2):
            p=fit_predict(x,y,np.arange(180),np.array([180]),['M00','M04-T'],1)[0]['M04-T'][0]
        self.assertTrue(np.isfinite(p))

class DependencyRegression(unittest.TestCase):
    def test_research_staleness(self):
        from backend.app import research_is_stale
        r={'snapshot':'P1','bm':'B1'}; p={'hash':'P1'}; b={'hash':'B1'}; v={'version':VERSION}
        self.assertFalse(research_is_stale(None,None,None,None))
        self.assertFalse(research_is_stale(r,p,b,v))
        self.assertTrue(research_is_stale(r,{'hash':'P2'},b,v))
        self.assertTrue(research_is_stale(r,p,{'hash':'B2'},v))
        self.assertTrue(research_is_stale(r,p,None,v))
        self.assertTrue(research_is_stale(r,p,b,{'version':'1.0.0-core'}))
        self.assertTrue(research_is_stale(r,p,b,None))
        self.assertTrue(research_is_stale(r,None,b,v))
        self.assertFalse(research_is_stale({'snapshot':'P1','bm':''},p,None,v))
