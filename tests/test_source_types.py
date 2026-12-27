from pathlib import Path
import sys,unittest
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"src"))
from intent_translator_mcp.source_types import Measure,project_values,stamp


class Semantics(unittest.TestCase):
    def setUp(self):
        self.h=stamp("demonstration")
        self.flag=Measure(kind="flag",key="both",meaning="两次均通过",definition_digest=self.h)
        self.num=Measure(kind="count",key="items",meaning="完成项",unit="件",definition_digest=self.h)
    def make(self,values,schema=None):
        return project_values(schema or [self.flag,self.num],values,definition_digest=self.h)["fields"]
    def test_identical_raw_digits_distinct_meanings(self):
        out=self.make(dict(both="1",items="1"))
        self.assertNotIn("1",out["both"])
        self.assertIn("1件",out["items"])
        self.assertIn("不成立",self.make(dict(both=False,items=0))["both"])
    def test_invalid_type(self):
        for x in (None,1.0,"true","2","01",""):
            with self.assertRaises(ValueError):self.make(dict(both=x,items=1))
        for x in (None,True,"-1","1.0"):
            with self.assertRaises(ValueError):self.make(dict(both=1,items=x))
    def test_inconsistent_parts(self):
        f=self.flag.model_copy(update={'component_flags':['x','y']})
        for obj in [dict(both=1,x=0,y=1),dict(both=0,x=1,y=1),dict(both=0,x=0)]:
            with self.assertRaises(ValueError):self.make(obj,[f])
        self.assertIn('不成立',self.make(dict(both=0,x=0,y=1),[f])['both'])
    def test_stale_and_duplicate(self):
        with self.assertRaises(ValueError):self.make({'both':1},[self.flag,self.flag])
        with self.assertRaises(ValueError):self.make({'both':1},[self.flag.model_copy(update={'definition_digest':stamp('stale')})])
    def test_probabilities(self):
        p=Measure(key='p',meaning='概率',kind='probability',definition_digest=self.h)
        self.assertIn('0.4',self.make({'p':'0.4'},[p])['p'])
        with self.assertRaises(ValueError):self.make({'p':'1.5'},[p])


if __name__=='__main__':unittest.main()
