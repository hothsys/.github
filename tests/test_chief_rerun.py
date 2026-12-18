"""Offline current-head CI replay tests. No network or mutation of real GitHub."""
from copy import deepcopy
from base64 import b64encode
import importlib.util
from pathlib import Path
import shutil
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('rerun', ROOT / '.github/scripts/chief/rerun.py')
r = importlib.util.module_from_spec(spec)
spec.loader.exec_module(r)
REPO = 'hothsys/delta'
HEAD = 'a'*40
BASE = 'b'*40
NUM = 27
RUN = 1001
JOB = 501
REPO_INFO = {'full_name':REPO,'default_branch':'main'}
GRAPH = {'permissions':{'contents':'read'},'jobs':{'test':{'steps':[{'uses':'actions/checkout@v7'}]},'lint':{'steps':[{'run':'lint'}]}}}


class Fake:
    repo = REPO
    root = f'repos/{REPO}'
    agents = {'mindfazer','vetchthespy'}
    muse_login = 'vetchthespy'

    def __init__(self, capacity=False):
        self.cap = capacity
        self.pr = {'number':NUM,'head':{'sha':HEAD,'ref':'topic','repo':REPO_INFO},'state':'open',
                   'draft':False,'labels':[],'base':{'ref':'main','sha':BASE,'repo':REPO_INFO},'user':{'login':'VetchTheSpy'}}
        self.run = {'id':RUN,'workflow_id':33,'path':'.github/workflows/tests.yml','name':'Tests',
                    'head_repository':REPO_INFO,'repository':REPO_INFO,'event':'pull_request','head_sha':HEAD,
                    'head_branch':'topic','run_attempt':1,'status':'completed','conclusion':'failure','triggering_actor':{'login':'dependabot[bot]'}}
        self.comments, self.calls, self.labels = [], [], []
        self.multi, self.other, self.race, self.fail = False, 'success', False, False
        self.diff = False
        self.signature = [r.NO_RUNNER]
        self.job_conclusion = 'cancelled' if capacity else 'failure'

    def job(self, ident=None):
        ident = ident or JOB + self.run['run_attempt'] - 1
        return {'id':ident,'head_sha':HEAD,'run_id':RUN,'run_attempt':self.run['run_attempt'],'name':'test',
                'status':'completed','labels':['macos-latest'],'runner_id':0 if self.cap else 1,
                'conclusion':self.job_conclusion,'steps':[] if self.cap else [{'name':'E2E','conclusion':'failure'}],
                'check_run_url':f'https://api.github.com/{self.root}/check-runs/{ident}'}

    def get(self,path):
        if path == f'actions/runs/{RUN}':return deepcopy(self.run)
        if path == f'pulls/{NUM}':return deepcopy(self.pr)
        if path == f'issues/{NUM}':return {**deepcopy(self.pr),'pull_request':{'url':'x'}}
        if path.startswith('contents/'):
            data = b'tests' if not self.diff or path.endswith(BASE) else b'modified'
            return {'type':'file','encoding':'base64','size':len(data),'content':b64encode(data).decode()}
        if path.startswith('check-runs/'):
            job = self.job(int(path.split('/')[-1]))
            return {'app':{'slug':'github-actions'},'head_sha':HEAD,'status':'completed','conclusion':job['conclusion'],
                    'details_url':f'https://github.com/{REPO}/actions/runs/{RUN}/job/{job["id"]}'}
        raise AssertionError(path)

    def rows(self,path,key=None):
        if path.endswith('/jobs'):
            rows = [self.job()]
            if self.multi:
                rows.append({**self.job(10000),'name':'lint','conclusion':self.other})
            return rows
        if path.startswith('actions/runs?'):return [deepcopy(self.run)]
        if path.startswith('commits/'):return [deepcopy(self.pr)]
        if path.endswith('/comments'):return deepcopy(self.comments)
        if path.endswith('/annotations'):return [{'annotation_level':'failure','message':msg}for msg in self.signature]
        raise AssertionError(path)

    def comment(self,number,body):
        rec = {'id':100+len(self.comments),'user':{'login':r.BOT},'body':body}
        self.comments.append(rec)
        if self.race:self.pr['head']['sha']=BASE
        return deepcopy(rec)

    def edit(self,ident,body):
        next(x for x in self.comments if x['id']==ident)['body']=body

    def start(self,ident, *, failed=False):
        self.calls.append(('failed', ident) if failed else ident)
        if self.fail:raise RuntimeError('unclear')

    def hold(self,number):
        self.labels.append((number,'needs-human'))
        self.pr['labels'].append({'name':'needs-human'})

    def complete(self,attempt,passed=False,actor=r.BOT,kind=None):
        if kind is not None:self.cap=kind=='capacity'
        self.run.update(run_attempt=attempt,triggering_actor={'login':actor},conclusion='success' if passed else 'failure')
        self.job_conclusion='success' if passed else ('cancelled' if self.cap else 'failure')

    def event(self):return {'action':'completed','workflow_run':deepcopy(self.run)}


def command(actor='mindfazer', pair=None):
    b = '@admiral-worlock rerun' + (f' {pair[0]} {pair[1]}' if pair else '')
    return {'action':'created','issue':{'number':NUM,'pull_request':{'url':'payload'}},
            'sender':{'login':actor}, 'comment':{'body':b,'user':{'login':actor},'author_association':'MEMBER'}}


class Retry(unittest.TestCase):
    def setUp(self):
        self.graph_patch = patch.object(r,'parse_yaml',return_value=deepcopy(GRAPH))
        self.g = self.graph_patch.start()
        self.addCleanup(patch.stopall)

    def test_auto_counts_then_two_admiral_attempts_then_owner_even_for_capacity(self):
        f=Fake(capacity=True)
        f.multi=True  # Successful sibling, no downstream jobs.
        self.assertIn('would auto',r.handle(f,f.event(),'completed',dry=True))
        self.assertFalse(f.calls or f.comments)
        r.handle(f,f.event(),'completed')
        r.handle(f,f.event(),'completed')
        self.assertEqual(f.calls,[JOB])
        f.complete(2)
        r.handle(f,command(),'comment')
        r.handle(f,command(),'comment')
        self.assertEqual(f.calls,[JOB,JOB+1])
        f.complete(3)
        r.handle(f,f.event(),'completed')
        f.complete(4)
        r.handle(f,f.event(),'completed')
        r.handle(f,f.event(),'completed')
        self.assertEqual(f.calls,[JOB,JOB+1,JOB+2])
        self.assertEqual(sum('@hgosalia' in c['body'] for c in f.comments),1)
        self.assertEqual(f.labels,[(NUM,'needs-human')])

    def test_ordinary_failed_job_after_agent_retry(self):
        f=Fake()
        r.handle(f,f.event(),'completed')
        r.handle(f,command(),'comment')
        self.assertFalse(f.calls)
        f.complete(2,actor='mindfazer')
        r.handle(f,command(pair=(RUN,JOB+1)),'comment')
        f.complete(3)
        r.handle(f,f.event(),'completed')
        f.complete(4,passed=True)
        r.handle(f,f.event(),'completed')
        self.assertEqual(f.calls,[JOB+1,JOB+2])
        self.assertEqual(f.labels,[])

    def test_vetch_not_blocked_by_read_only_connector(self):
        f=Fake()
        r.handle(f,command('VetchTheSpy'),'comment')
        self.assertEqual(f.calls,[JOB])
        f.complete(2)
        r.handle(f,f.event(),'completed')
        f.complete(3)
        r.handle(f,f.event(),'completed')
        self.assertEqual(f.calls,[JOB,JOB+1])
        self.assertEqual(f.labels,[(NUM,'needs-human')])

    def test_ambiguous_plain_command_requires_job_id(self):
        f=Fake()
        f.multi=True
        f.other='failure'
        f.complete(2,actor='mindfazer')
        self.assertIn('unique',r.handle(f,command(),'comment'))
        self.assertFalse(f.calls)
        self.assertIn('`1001 10000`', f.comments[0]['body'])
        r.handle(f,command(pair=(RUN,10000)),'comment')
        self.assertEqual(f.calls,[10000])

    def test_multiple_verified_capacity_jobs_share_automatic_slot(self):
        f=Fake(capacity=True)
        f.multi=True
        f.other='cancelled'
        r.handle(f,f.event(),'completed')
        r.handle(f,f.event(),'completed')
        self.assertEqual(f.calls,[('failed',RUN)])
        f.complete(2)
        r.handle(f,command(pair=(RUN,10000)),'comment')
        self.assertEqual(f.calls,[('failed',RUN),10000])
        self.assertIn('slot=one',f.comments[-1]['body'])

    def test_sweep_isolates_each_failed_run_and_reports_nonzero_condition(self):
        f=Fake()
        valid=deepcopy(f.run)
        with patch.object(f,'rows',side_effect=[[{'id':9001,'run_attempt':1, 'conclusion':'failure', 'path':valid['path']}, valid],[]]), patch.object(r,'handle',side_effect=[RuntimeError('one API error'),'following run checked']) as h:
            self.assertTrue(r.reconcile(f,NUM,False))
            self.assertEqual(h.call_count,2)
            self.assertEqual(h.call_args.kwargs['expected'],NUM)

    def test_lost_comment_recovery_never_targets_a_newer_failure(self):
        f=Fake()
        f.complete(2,actor='mindfazer')
        f.run['updated_at']='2026-12-18T00:10:00Z'
        sent='2026-12-18T00:09:00Z'
        f.comments=[{**command()['comment'],'created_at':sent,'updated_at':sent,'id':100}]
        issue=f.get(f'issues/{NUM}')
        r.recover_comments(f,issue,r.timestamp('2026-12-18T00:00:00Z'),False)
        self.assertEqual(f.calls,[])
        sent='2026-12-18T00:11:00Z'
        f.comments[0].update(created_at=sent,updated_at=sent)
        r.recover_comments(f,issue,r.timestamp('2026-12-18T00:00:00Z'),False)
        r.recover_comments(f,issue,r.timestamp('2026-12-18T00:00:00Z'),False)
        self.assertEqual(f.calls,[JOB+1])

    def test_admiral_cap_is_per_commit_not_per_run(self):
        f=Fake()
        f.complete(2,actor='mindfazer')
        r.handle(f,command(pair=(RUN,JOB+1)),'comment')
        self.assertEqual(f.calls,[JOB+1])
        # Neither an entirely different workflow nor another job on this head
        # can start a second independent Admiral sequence.
        self.assertIn('unique',r.handle(f,command(pair=(9999,2000)),'comment'))
        self.assertEqual(f.calls,[JOB+1])
        self.assertNotIn('one',r.ledger(f,NUM,BASE))

    def test_multi_failure_does_not_trigger_capacity_auto(self):
        f=Fake(capacity=True)
        f.multi=True
        f.other='failure'
        r.handle(f,f.event(),'completed')
        self.assertFalse(f.calls or f.comments)

    def test_changed_head_unknown_annotation_and_deploy_are_denied(self):
        for setup in (lambda f:setattr(f,'diff',True),lambda f:f.pr['head'].update(sha=BASE),
                      lambda f:f.run.update(path='.github/workflows/deploy.yml'),lambda f:f.run.update(event='push'),
                      lambda f:f.pr['labels'].append({'name':'hold'}),lambda f:setattr(f,'signature',[])):
            f=Fake(capacity=True)
            setup(f)
            r.handle(f,f.event(),'completed')
            self.assertFalse(f.calls or f.comments)
        f=Fake(); f.complete(2,actor='mindfazer'); r.handle(f,command('outsider'),'comment'); self.assertFalse(f.calls)

    def test_dependent_jobs_and_write_permissions_block_rerun(self):
        for graph in ({'permissions':{'contents':'read'},'jobs':{**GRAPH['jobs'],'deploy':{'needs':'test'}}},
                      {'permissions':{'contents':'write'},'jobs':GRAPH['jobs']},
                      {'permissions':{'contents':'read'},'jobs':{**GRAPH['jobs'],'test':{'environment':'prod','steps':[{'run':'deploy'}]}}}):
            self.g.return_value=graph
            f=Fake(); f.complete(2,actor='mindfazer'); r.handle(f,command(),'comment'); self.assertFalse(f.calls)

    def test_race_or_uncertain_post_never_repeats(self):
        f=Fake();f.race=True;f.complete(2,actor='mindfazer')
        self.assertIn('stopped',r.handle(f,command(),'comment'));self.assertFalse(f.calls)
        f=Fake();f.fail=True;f.complete(2,actor='mindfazer')
        with self.assertRaises(RuntimeError):r.handle(f,command(),'comment')
        r.handle(f,command(),'comment');self.assertEqual(f.calls,[JOB+1])

    def test_configured_aliases_replace_fixed_usernames(self):
        with patch.dict(r.os.environ, {'INSTINCT_LOGIN':' ReviewBot  ', 'MUSE_LOGIN':' NewPeer '}, clear=True):
            api = r.GitHub(REPO)
            self.assertEqual(api.agents, {'reviewbot','newpeer'})
            self.assertEqual(api.muse_login, 'newpeer')
            self.assertIsNone(r.requested(command('VetchTheSpy'), api.agents))
            self.assertIsNotNone(r.requested(command('NewPeer'), api.agents))
        with patch.dict(r.os.environ, {}, clear=True):
            self.assertIsNone(r.requested(command(), r.GitHub(REPO).agents))

    def test_stage_threshold_repo_allowlist_and_supported_yaml(self):
        self.assertTrue(r.enabled('4','["hothsys/matrix", "hothsys/delta"]',REPO))
        self.assertTrue(r.enabled('5','["hothsys/delta"]',REPO))
        self.assertFalse(r.enabled('3','["hothsys/delta"]',REPO))
        self.assertFalse(r.enabled('5','["hothsys/notdelta"]',REPO))
        self.assertFalse(r.enabled('5-other','["hothsys/delta"]',REPO))
        if shutil.which('ruby'):
            self.graph_patch.stop()
            parsed=r.parse_yaml('permissions: {contents: read}\njobs: {test: {steps: [{run: echo test}]}}\n')
            self.assertTrue(r.is_leaf(parsed,'test'))
            self.assertIsNone(r.parse_yaml('--- !ruby/object:Object {}'))


if __name__=='__main__':unittest.main()
