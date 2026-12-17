"""Offline replays of capacity and exact PR retry command events (#637)."""
from copy import deepcopy
import importlib.util
from pathlib import Path
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('rerun', ROOT / '.github/scripts/chief/rerun.py')
r = importlib.util.module_from_spec(spec)
spec.loader.exec_module(r)
HEAD = 'a'*40
BASE = 'b'*40
NUMBER = 27
RUN = 1001
JOB = 501
REPO = {'full_name':r.REPO, 'default_branch':'main'}


class Fake:
    def __init__(self, capacity=False):
        self.pr = {'number':NUMBER,'head':{'sha':HEAD,'ref':'feature','repo':REPO},'state':'open', 'draft':False, 'labels':[], 'base':{'ref':'main','sha':BASE,'repo':REPO}}
        self.run = {'id':RUN,'workflow_id':r.WORKFLOW_ID,'path':r.WORKFLOW,'name':'Tests','head_repository':REPO,'repository':REPO,'event':'pull_request','head_sha':HEAD,'head_branch':'feature','run_attempt':1,'status':'completed','conclusion':'failure','triggering_actor':{'login':'mindfazer'}}
        self.job = {'id':JOB,'head_sha':HEAD,'run_id':RUN,'run_attempt':1,'name':'tests','status':'completed','labels':['ubuntu-24.04'], 'runner_id':0 if capacity else 1,'conclusion':'cancelled' if capacity else 'failure','steps':[] if capacity else [{'name':'Set up job','conclusion':'failure'}]}
        self.annotation = r.NO_RUNNER if capacity else 'The runner has received a shutdown signal.'
        self.comments = []
        self.calls = []
        self.confirm = True
        self.race = False
        self.capacity = capacity
        self.first_run = deepcopy(self.run)
        self.first_job = deepcopy(self.job)

    def get(self, path):
        if f'/runs/{RUN}/attempts/1' in path:
            return deepcopy(self.first_run)
        if f'/runs/{RUN}' in path:
            return deepcopy(self.run)
        if '/pulls/' in path:
            return deepcopy(self.pr)
        if '/check-runs/' in path:
            job_id = int(path.split('/')[-1])
            job = self.first_job if job_id == JOB and self.run['run_attempt'] > 1 else self.job
            return {'head_sha':HEAD,'status':'completed','conclusion':job['conclusion'],
                    'app':{'slug':'github-actions'},'details_url':f'https://github.com/{r.REPO}/actions/runs/{RUN}/job/{job_id}'}
        raise AssertionError(path)

    def list(self, path, key=None):
        if path.endswith('/jobs'):
            job = self.first_job if '/attempts/1/' in path and self.run['run_attempt'] > 1 else self.job
            return [{**job,'check_run_url':f'https://api.github.com/{r.ROOT}/check-runs/{job["id"]}'}]
        if path.endswith('/pulls'):
            return [deepcopy(self.pr)]
        if path.endswith('/comments'):
            return deepcopy(self.comments)
        raise AssertionError(path)

    def annotations(self, path):
        return [{'annotation_level':'failure','message':self.annotation}]

    def comment(self, number, body):
        c = {'id':len(self.comments)+1,'user':{'login':r.BOT},'body':body}
        self.comments.append(c)
        if self.race:
            self.pr['head']['sha'] = BASE
        return c

    def update_comment(self, ident, body):
        self.comments[ident-1]['body'] = body

    def start(self, job):
        self.calls.append(job)
        return self.confirm

    def complete(self, attempt, passed=False, actor=r.BOT):
        self.run.update(run_attempt=attempt, triggering_actor={'login':actor}, conclusion='success' if passed else 'failure')
        self.job.update(run_attempt=attempt, id=JOB+attempt-1,
                        conclusion='success' if passed else ('cancelled' if self.capacity else 'failure'))

    def event(self):
        return {'action':'completed','workflow_run':deepcopy(self.run)}


def command(actor='VetchTheSpy', job=JOB, body=None):
    return {'action':'created','issue':{'number':NUMBER,'pull_request':{'url':'trusted-payload'}},
            'sender':{'login':actor},'comment':{'body':body or f'@admiral-worlock rerun {RUN} {job}',
            'user':{'login':actor},'author_association':'MEMBER'}}


class Stage4Retry(unittest.TestCase):
    def setUp(self):
        p = patch.object(r,'approved_workflow', return_value=True)
        p.start()
        self.addCleanup(p.stop)

    def test_capacity_waits_for_agent_attempt_then_admiral_then_digest(self):
        f = Fake(capacity=True)
        self.assertIn('ignored', r.handle(f,f.event(),'completed'))
        self.assertIn('ignored', r.handle(f,command(),'comment'))
        self.assertFalse(f.calls or f.comments)
        f.complete(2, actor='mindfazer')
        self.assertIn('ignored', r.handle(f,f.event(),'completed'))  # No command yet.
        self.assertIn('would queue capacity try 2',r.handle(f,command(job=JOB+1),'comment',dry=True))
        self.assertFalse(f.calls or f.comments)
        r.handle(f,command(job=JOB+1),'comment')
        r.handle(f,command(job=JOB+1),'comment')
        self.assertEqual(f.calls,[JOB+1])
        f.complete(3)
        original_visible = f.comments[0]['body'].partition('\n')[2]
        self.assertIn('digest only',r.handle(f,f.event(),'completed'))
        r.handle(f,f.event(),'completed')
        self.assertEqual(f.calls,[JOB+1])
        self.assertEqual(len(f.comments), 1)
        self.assertIn('state=exhausted', f.comments[0]['body'].partition('\n')[0])
        self.assertEqual(f.comments[0]['body'].partition('\n')[2], original_visible)
        self.assertNotIn('@hgosalia', f.comments[0]['body'])

    def test_capacity_denies_an_outside_actor_or_unverified_original(self):
        for actor, original in [('outsider','cancelled'), ('VetchTheSpy','failure')]:
            f = Fake(capacity=True)
            f.first_job['conclusion'] = original
            f.complete(2, actor=actor)
            self.assertIn('ignored', r.handle(f,command(job=JOB+1),'comment'))
            self.assertFalse(f.calls or f.comments)

    def test_preflight_also_requires_agent_retry_then_owner_if_still_red(self):
        f = Fake()
        r.handle(f,command(),'comment')
        self.assertFalse(f.calls or f.comments)
        f.complete(2,actor='VetchTheSpy')
        r.handle(f,command(job=JOB+1),'comment')
        self.assertEqual(f.calls,[JOB+1])
        f.complete(3)
        r.handle(f,f.event(),'completed')
        r.handle(f,f.event(),'completed')
        self.assertEqual(len(f.comments),2)
        self.assertIn('@hgosalia', f.comments[-1]['body'])

    def test_pass_or_different_actor_stops(self):
        for passed, actor in [(True, r.BOT), (False, 'someone-else')]:
            f = Fake()
            f.complete(2,actor='mindfazer')
            r.handle(f,command(job=JOB+1),'comment')
            f.complete(3,passed,actor)
            r.handle(f,f.event(),'completed')
            self.assertEqual(f.calls,[JOB+1])
            self.assertEqual(len(f.comments),1)

    def test_unknown_infra_test_failure_hold_stale_head_and_unauthorized(self):
        for change, req in (
            (lambda f:setattr(f,'annotation','AssertionError'), command(job=JOB+1)),
            (lambda f:f.job['steps'].append({'name':'Verify required vendor files before installing Playwright','conclusion':'failure'}), command(job=JOB+1)),
            (lambda f:f.pr.update(labels=[{'name':'hold'}]), command(job=JOB+1)),
            (lambda f:f.pr['head'].update(sha=BASE), command(job=JOB+1)),
            (lambda f:None, command('outsider',job=JOB+1)),
            (lambda f:None, command(job=999)),
            (lambda f:None, command(body='@admiral-worlock rerun all')),
            (lambda f:f.run.update(name='Release'), command(job=JOB+1)),
        ):
            f = Fake()
            f.complete(2,actor='mindfazer')
            change(f)
            r.handle(f,req,'comment')
            self.assertFalse(f.calls or f.comments)

    def test_stale_after_reservation_and_unconfirmed_write_do_not_repeat(self):
        f = Fake()
        f.race = True
        f.complete(2,actor='mindfazer')
        self.assertIn('changed', r.handle(f,command(job=JOB+1),'comment'))
        self.assertFalse(f.calls)
        f = Fake()
        f.confirm = False
        f.complete(2,actor='mindfazer')
        with self.assertRaises(RuntimeError):
            r.handle(f,command(job=JOB+1),'comment')
        r.handle(f,command(job=JOB+1),'comment')
        self.assertEqual(f.calls,[JOB+1])


if __name__ == '__main__':
    unittest.main()
