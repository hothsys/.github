"""Offline checks for the bounded Stage 4 obligation ladder."""
import importlib.util
from pathlib import Path
import unittest
from unittest.mock import patch

root=Path(__file__).resolve().parents[1]
s=importlib.util.spec_from_file_location('obl',root/'.github/scripts/chief/obligations.py')
o=importlib.util.module_from_spec(s);s.loader.exec_module(o)
ASK='## Action Items\n- [ ] @One: Verify the tests.'
T='2026-12-17T12:00:00Z'


def c(who, time, text, **extra):
    return {'user':{'login':who},'created_at':time,'body':text,**extra}


class Obligation(unittest.TestCase):
    def test_only_real_work_resets_action_item(self):
        first=c('hgosalia',T,ASK)
        again=c('hgosalia','2026-12-17T17:00:00Z',ASK)
        status=c('one','2026-12-17T16:00:00Z','Working on it.')
        self.assertEqual(o.outstanding_ask(first,[status,again],[],{'one'})[0],o.moment(T))
        link=c('one','2026-12-17T18:00:00Z','Fixed on https://github.com/hothsys/matrix/pull/123')
        self.assertIsNone(o.outstanding_ask(first,[status,again,link],[],{'one'}))
        other=c('hgosalia','2026-12-17T18:00:00Z','## Action Items\nNone')
        self.assertIsNone(o.outstanding_ask(first,[other],[],{'one'}))

    def test_allowed_clock_and_rungs(self):
        self.assertEqual(o.working_hours(o.moment('2026-12-17T23:00:00Z'),o.moment('2026-12-18T14:00:00Z')),5)
        self.assertEqual([o.rung_for(h) for h in (0,2,6,24)],[0,1,2,3])

    def test_dedupes_and_escalates_only_once_at_final_rung(self):
        class Fake:
            agents={'one','two'}
            def __init__(self):self.comments=[];self.holds=[]
            def get(self,path):return {**c('hgosalia',T,ASK),'number':12,'state':'open','labels':[],'updated_at':T}
            def rows(self,path):return self.comments
            def comment(self,n,body):self.comments.append(c(o.BOT,T,body))
            def hold(self,n):self.holds.append(n)
        f=Fake()
        with patch.object(o,'red_obligation',return_value=None), patch.object(o,'branchless_obligation',return_value=None):
            for t in ('2026-12-17T14:00:00Z','2026-12-17T14:10:00Z','2026-12-17T18:00:00Z','2026-12-18T22:00:00Z','2026-12-18T22:10:00Z'):
                o.sweep(f,12,now=o.moment(t))
        self.assertEqual(len(f.comments),3)
        self.assertIn('@two',f.comments[1]['body'])
        self.assertNotIn('@hgosalia',f.comments[1]['body'])
        self.assertIn('@hgosalia',f.comments[2]['body'])
        self.assertEqual(f.holds,[12])

    def test_fenced_action_not_parsed(self):
        self.assertIsNone(o.parse_actions('```md\n'+ASK+'\n```'))


if __name__=='__main__':unittest.main()
