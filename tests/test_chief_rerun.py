"""Offline current-head CI replay tests. No network or mutation of real GitHub."""
from copy import deepcopy
from base64 import b64encode
from contextlib import redirect_stdout
from io import StringIO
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
                    'head_branch':'topic','run_attempt':1,'status':'completed','conclusion':'failure','triggering_actor':{'login':'dependabot[bot]'},'updated_at':'2026-12-18T00:09:00Z'}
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
        if path.startswith(f'issues/{NUM}/comments?per_page=100&since='):
            return deepcopy(self.comments)
        if path == f'issues/comments/{100}':
            return deepcopy(self.comments[0])
        if path == f'actions/runs/{RUN}/attempts/{self.run["run_attempt"]}/jobs?per_page=100':
            jobs = self.rows('expected/jobs')
            return {'total_count':len(jobs),'jobs':jobs}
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
        rec = {'id':100+len(self.comments),'user':{'id':333,'login':r.BOT},'body':body,
               'issue_url':f'https://api.github.com/{self.root}/issues/{number}',
               'created_at':'2026-12-18T00:10:00Z'}
        self.comments.append(rec)
        if self.race:self.pr['head']['sha']=BASE
        return deepcopy(rec)

    def reserve(self,number,body):
        return self.comment(number,body)

    def edit(self,ident,body):
        record = next(x for x in self.comments if x['id']==ident)
        record['body'] = body
        return deepcopy(record)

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

    def test_ordinary_failure_retries_still_work_after_first_capacity_retry(self):
        f=Fake(capacity=True)
        f.multi=True  # Successful sibling, no downstream jobs.
        self.assertIn('would auto',r.handle(f,f.event(),'completed',dry=True))
        self.assertFalse(f.calls or f.comments)
        r.handle(f,f.event(),'completed')
        r.handle(f,f.event(),'completed')
        self.assertEqual(f.calls,[JOB])
        f.complete(2, kind='failure')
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

    def test_completion_command_and_sweep_share_head_claim(self):
        f = Fake(capacity=True)
        f.run['conclusion'] = 'cancelled'
        original = f.start

        def verify_reservation(ident, *, failed=False):
            record = r.ledger(f, NUM, HEAD)
            self.assertTrue(any(value[3] == 'reserved' for value in record.values()))
            original(ident, failed=failed)

        f.start = verify_reservation
        r.handle(f, f.event(), 'completed', expected=NUM)
        r.reconcile(f, NUM, False)
        r.handle(f, command('VetchTheSpy'), 'comment', expected=NUM)
        self.assertEqual(f.calls, [JOB])
        f.complete(2, kind='capacity')
        r.handle(f, command('VetchTheSpy'), 'comment', expected=NUM)
        r.reconcile(f, NUM, False)
        r.handle(f, f.event(), 'completed', expected=NUM)
        self.assertEqual(f.calls, [JOB])
        self.assertEqual(set(r.ledger(f, NUM, HEAD)), {'auto'})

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
        self.assertEqual(f.calls,[('failed',RUN)])
        self.assertIn('slot=auto',f.comments[-1]['body'])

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

    def test_ambiguous_capacity_post_is_read_back_once_and_cannot_spend_another_try(self):
        f = Fake(capacity=True)

        def accepted(ident, *, failed=False):
            f.calls.append(ident)
            f.complete(2,kind='capacity')
            f.run.update(status='queued',updated_at='2026-12-18T00:10:01Z',triggering_actor={'login':r.BOT,'id':333})
            raise r.RetryResponseUnclear

        f.start = accepted
        self.assertIn('stage=confirmation result=accepted',r.handle(f,f.event(),'completed'))
        self.assertEqual(r.ledger(f,NUM,HEAD)['auto'][3],'accepted')
        f.complete(2,kind='capacity')
        r.handle(f,command('VetchTheSpy'),'comment')
        r.handle(f,f.event(),'completed')
        r.reconcile(f,NUM,False)
        self.assertEqual(f.calls,[JOB])

    def test_unclear_post_with_missing_or_unrelated_state_does_not_consume_another_request(self):
        for kind in ('absent','head','job','job-id','run','actor','attempt','reservation','time','page'):
            with self.subTest(kind=kind):
                f = Fake(capacity=True)
                real_get = f.get
                def accepted(ident, *, failed=False):
                    f.calls.append(ident)
                    if kind != 'absent':
                        f.complete(2,kind='capacity')
                        f.run.update(status='queued',updated_at='2026-12-18T00:10:01Z',triggering_actor={'login':r.BOT,'id':333})
                    if kind == 'head':
                        f.pr['head']['sha'] = BASE
                    if kind == 'run':
                        f.run['workflow_id'] = 99
                    if kind == 'actor':
                        f.run['triggering_actor']['id'] = 999
                    if kind == 'attempt':
                        f.run['run_attempt'] = 3
                    if kind == 'time':
                        f.run['updated_at'] = '2026-12-18T00:08:59Z'
                    if kind == 'reservation':
                        f.comments[0]['issue_url'] += '0'
                    raise r.RetryResponseUnclear
                def get(path):
                    result = real_get(path)
                    if '/jobs?' in path:
                        if kind == 'job':
                            result['jobs'][0]['name'] = 'unrelated'
                        if kind == 'job-id':
                            result['jobs'][0]['id'] = JOB
                        if kind == 'page':
                            result['total_count'] += 1
                    return result
                f.get = get
                f.start = accepted
                with self.assertRaisesRegex(r.RetryProblem,'stage=request result=unresolved'):
                    r.handle(f,f.event(),'completed')
                self.assertEqual(r.ledger(f,NUM,HEAD)['auto'][3],'reserved')
                self.assertEqual(f.calls,[JOB])

    def test_reservation_confirmation_and_discovery_diagnostics_never_echo_errors(self):
        for method, stage, outcome in (
            ('comment', 'reservation', 'record-unverified'), ('edit', 'confirmation', 'unresolved'),
        ):
            with self.subTest(stage=stage):
                f = Fake(capacity=True)
                with patch.object(f,method,side_effect=RuntimeError('unexpected external details')):
                    with self.assertRaisesRegex(r.RetryProblem,f'stage={stage} result={outcome}') as hit:
                        r.handle(f,f.event(),'completed')
                self.assertNotIn('external details',str(hit.exception))
                self.assertEqual(f.calls,[JOB] if stage == 'confirmation' else [])
        stream = StringIO()
        with patch.object(r,'execute',side_effect=r.RetryProblem('discovery')), redirect_stdout(stream):
            self.assertEqual(r.main(),1)
        self.assertIn('stage=discovery result=unresolved',stream.getvalue())

    def test_reservation_post_classifies_http_without_echoing_response(self):
        api = r.GitHub(REPO)
        with patch.object(api, 'require_public'), patch.object(r.subprocess, 'run') as post:
            for status, errno, body, error in (
                (403, 1, 'provider details', 'stage=reservation result=write-refused'),
                (503, 1, 'provider details', None),
                (201, 0, 'not JSON', None),
            ):
                with self.subTest(status=status):
                    post.return_value = r.subprocess.CompletedProcess(
                        [], errno, f'HTTP/2 {status}\nContent-Type: application/json\n\n{body}',
                    )
                    if error:
                        with self.assertRaisesRegex(r.RetryProblem, error) as caught:
                            api.reserve(NUM, 'marker')
                        self.assertNotIn('provider details', str(caught.exception))
                    else:
                        with self.assertRaises(r.RetryResponseUnclear):
                            api.reserve(NUM, 'marker')
            post.return_value = r.subprocess.CompletedProcess([], 0, 'HTTP/2 201\n\n{"id": 100}')
            self.assertEqual(api.reserve(NUM, 'marker'), {'id': 100})

    def test_reservation_refusal_is_distinct_from_unclear_record(self):
        f = Fake(capacity=True)
        with patch.object(f, 'reserve', side_effect=r.RetryProblem('reservation', 'write-refused')) as reserve, \
             patch.object(f, 'get', wraps=f.get) as reads:
            with self.assertRaisesRegex(r.RetryProblem, 'stage=reservation result=write-refused'):
                r.handle(f, f.event(), 'completed')
            reserve.assert_called_once()
            self.assertFalse(any('/comments?' in call.args[0] for call in reads.call_args_list))
        self.assertFalse(f.calls or f.comments)

    def test_unclear_reservation_reads_once_without_more_writes(self):
        for variant, outcome in (
            ('found', 'record-found-no-retry'), ('absent', 'record-unverified'),
            ('wrong-issue', 'record-unverified'), ('page-limit', 'record-unverified'),
            ('changed-attempt', 'original-attempt-unverified'),
        ):
            with self.subTest(variant=variant):
                f = Fake(capacity=True)

                def reserve(number, marker):
                    if variant != 'absent':
                        f.comment(number, marker)
                    if variant == 'wrong-issue':
                        f.comments[0]['issue_url'] += '0'
                    if variant == 'page-limit':
                        f.comments *= 100
                    if variant == 'changed-attempt':
                        f.complete(2)
                    return {'body': 'unverified response format'}

                with patch.object(f, 'reserve', side_effect=reserve) as write, \
                     patch.object(f, 'get', wraps=f.get) as reads, \
                     patch.object(f, 'edit', wraps=f.edit) as edit:
                    with self.assertRaisesRegex(r.RetryProblem, f'stage=reservation result={outcome}'):
                        r.handle(f, f.event(), 'completed')
                    write.assert_called_once()
                    edit.assert_not_called()
                    lookup = [call for call in reads.call_args_list if '/comments?' in call.args[0]]
                    self.assertEqual(len(lookup), 0 if variant == 'changed-attempt' else 1)
                self.assertFalse(f.calls)

    def test_configured_aliases_replace_fixed_usernames(self):
        with patch.dict(r.os.environ, {'INSTINCT_LOGIN':' ReviewBot  ', 'MUSE_LOGIN':' NewPeer '}, clear=True):
            api = r.GitHub(REPO)
            self.assertEqual(api.agents, {'reviewbot','newpeer'})
            self.assertEqual(api.muse_login, 'newpeer')
            self.assertIsNone(r.requested(command('VetchTheSpy'), api.agents))
            self.assertIsNotNone(r.requested(command('NewPeer'), api.agents))
        with patch.dict(r.os.environ, {}, clear=True):
            self.assertIsNone(r.requested(command(), r.GitHub(REPO).agents))

    def test_stage_threshold_owner_and_supported_yaml(self):
        self.assertTrue(r.bounded_retries_enabled('4', REPO))
        self.assertTrue(r.bounded_retries_enabled('5', 'hothsys/.github'))
        self.assertTrue(r.bounded_retries_enabled('6', REPO))
        self.assertFalse(r.bounded_retries_enabled('3', REPO))
        self.assertFalse(r.bounded_retries_enabled('4', 'other/delta'))
        self.assertFalse(r.bounded_retries_enabled('4', 'hothsys/delta/other'))
        self.assertFalse(r.bounded_retries_enabled('5-other', REPO))
        if shutil.which('ruby'):
            self.graph_patch.stop()
            parsed=r.parse_yaml('permissions: {contents: read}\njobs: {test: {steps: [{run: echo test}]}}\n')
            self.assertTrue(r.is_leaf(parsed,'test'))
            self.assertIsNone(r.parse_yaml('--- !ruby/object:Object {}'))


class PublicScope(unittest.TestCase):
    repo = {
        'id': 75, 'owner': {'login': 'hothsys'}, 'full_name': REPO,
        'private': False, 'visibility': 'public',
    }

    def test_event_and_live_identity_fail_closed(self):
        self.assertTrue(r.public_repo(self.repo, REPO, 75))
        event = {k: v for k, v in self.repo.items() if k != 'visibility'}
        self.assertTrue(r.public_repo(event, REPO, 75, event=True))
        self.assertFalse(r.public_repo(event, REPO, 75))
        for bad in (
            None, {**self.repo, 'private': True}, {**self.repo, 'private': None},
            {**self.repo, 'private': 0}, {**self.repo, 'private': 'false'},
            {**self.repo, 'visibility': 'internal'}, {**self.repo, 'visibility': 'private'},
            {**self.repo, 'visibility': None}, {**self.repo, 'id': '75'},
            {**self.repo, 'id': 76}, {**self.repo, 'owner': {'login': 'other'}},
            {**self.repo, 'full_name': 'hothsys/other'},
        ):
            with self.subTest(bad=bad):
                self.assertFalse(r.public_repo(bad, REPO, 75))
                self.assertFalse(r.public_repo(bad, REPO, 75, event=True))

    def test_every_write_revalidates_live_identity_and_visibility(self):
        api = r.GitHub(REPO, 75)
        for write in (
            lambda: api.comment(NUM, 'attempt receipt'),
            lambda: api.edit(101, 'edit receipt'),
            lambda: api.hold(NUM),
            lambda: api.start(JOB),
            lambda: api.start(RUN, failed=True),
        ):
            with patch.object(r, 'gh', side_effect=[
                r.json.dumps(self.repo), r.json.dumps({**self.repo, 'private': True}),
            ]) as gh:
                api.require_public()  # Valid when the job started.
                with self.assertRaisesRegex((ValueError, r.RetryProblem), 'not verified public|stage=evidence'):
                    write()
                self.assertEqual(gh.call_args_list, [unittest.mock.call(api.root)] * 2)
        with (
            patch.object(r, 'gh', return_value=r.json.dumps(self.repo)),
            patch.object(r.subprocess, 'run', return_value=r.subprocess.CompletedProcess([], 0, 'HTTP/2 201', '')) as post,
        ):
            api.start(JOB)
            post.assert_called_once()

    def test_request_refusal_and_ambiguous_statuses_do_not_echo_response_text(self):
        api = r.GitHub(REPO, 75)
        for status in ('403','422','503'):
            with (
                self.subTest(status=status),
                patch.object(r,'gh',return_value=r.json.dumps(self.repo)),
                patch.object(r.subprocess,'run',return_value=r.subprocess.CompletedProcess([],1,f'HTTP/2 {status}\nprivate body','private stderr')) as post,
            ):
                error = r.RetryProblem if status == '403' else r.RetryResponseUnclear
                with self.assertRaises(error) as hit:
                    api.start(JOB)
                self.assertNotIn('private',str(hit.exception))
                if status == '403':
                    self.assertIn('stage=request result=refused',str(hit.exception))
                post.assert_called_once()

    def test_route_guards_match_for_all_entry_points_and_legacy_complement(self):
        if not shutil.which('ruby'):
            self.skipTest('Ruby is required for workflow inspection')
        workflows = ROOT / '.github/workflows'
        public_guard = (
            "fromJSON(vars.CHIEF_STAGE || '1') >= 4 && "
            "github.repository_owner == 'hothsys' && "
            "toJSON(github.event.repository.private) == 'false' && "
            "(github.event.repository.visibility == '' || "
            "github.event.repository.visibility == 'public')"
        )
        expected = {
            'reusable-chief-gate.yml': {
                'stage4-retry': public_guard + " && github.event_name == 'workflow_run' && "
                    "github.event.action == 'completed' && github.event.workflow_run.event == 'pull_request'",
            },
            'reusable-chief-respond.yml': {
                'stage4-retry': public_guard + " && github.event_name == 'issue_comment' && "
                    "github.event.action == 'created' && github.event.issue.pull_request && "
                    "(github.actor == vars.INSTINCT_LOGIN || github.actor == vars.MUSE_LOGIN)",
                'respond': '!(' + public_guard + " && (github.event.comment.body == '@admiral-worlock rerun'",
            },
            'reusable-chief-sweep.yml': {'stage4-retry': public_guard},
            'reusable-ci-rerun.yml': {
                'rerun': '!(' + public_guard + " && github.event.workflow_run.event == 'pull_request')",
            },
        }
        for file, jobs in expected.items():
            text = (workflows / file).read_text()
            data = r.parse_yaml(text)
            self.assertIsInstance(data, dict, file)
            for job, condition in jobs.items():
                self.assertIn(condition, ' '.join(data['jobs'][job]['if'].split()), (file, job))
        retry = r.parse_yaml((workflows / 'reusable-chief-retry.yml').read_text())
        locks = retry['jobs']['retry']['concurrency']
        self.assertEqual(locks['group'], 'stage4-retry-${{ github.repository }}-${{ matrix.pr }}')
        self.assertEqual(locks['queue'], 'max')
        self.assertFalse(locks['cancel-in-progress'])
        token = next(s for s in retry['jobs']['retry']['steps'] if s.get('id') == 'chief')
        self.assertEqual(token['with']['permission-pull-requests'], 'write')


if __name__=='__main__':unittest.main()
