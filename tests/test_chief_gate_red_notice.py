"""One CI author nudge per exact head, and no author nudge for owner-only policy."""
import importlib.util
from pathlib import Path
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('gate', ROOT / '.github/scripts/chief/gate.py')
g = importlib.util.module_from_spec(spec)
spec.loader.exec_module(g)
BOT = 'admiral-worlock[bot]'
SHA = 'c' * 40
REPO = 'hothsys/.github'
POLICY = 'policy / chief-policy'
CFG = {'bot':BOT,'agents':{'mindfazer','VetchTheSpy'}}
D = {'head':SHA,'ci':'failing','failing':[POLICY],'author':'mindfazer','requested':['VetchTheSpy']}


class RedNotice(unittest.TestCase):
    def test_owner_policy_failure_not_nudged_but_remains_red(self):
        d = {**D,'owner_policy_checks':[POLICY]}
        self.assertIsNone(g.red_notice(d,[],CFG))
        self.assertEqual(d['ci'],'failing')
        d['failing'] = [POLICY,'Tests']
        body = g.red_notice(d,[],CFG)
        self.assertIn('Tests',body)
        self.assertNotIn('chief-policy',body)
        self.assertIn('@mindfazer',body)

    def test_notice_dedupes_only_authentic_marker_on_exact_head(self):
        body=g.red_notice(D,[],CFG)
        self.assertIsNotNone(body)
        for author, msg in [('someone',body),(BOT,body.replace(SHA,'d'*40)),(BOT,'quoted\n'+body)]:
            self.assertIsNotNone(g.red_notice(D,[{'user':{'login':author},'body':msg}],CFG))
        self.assertIsNone(g.red_notice(D,[{'user':{'login':BOT},'body':body}],CFG))
        self.assertIsNone(g.red_notice(D,[],{**CFG,'ci_red_nudge':False}))

    def test_only_exact_owner_only_log_suppresses_nudge(self):
        red = {'name':POLICY,'status':'completed','conclusion':'failure','head_sha':SHA,
               'app':{'slug':'github-actions'},'details_url':f'https://github.com/{REPO}/actions/runs/10/job/20'}
        expected = '2026-12-18T00:14:43.113Z ' + g.POLICY_OWNER_FINDING
        with patch.object(g,'gh',return_value=expected) as gh:
            self.assertEqual(g.owner_policy_check_names(REPO,SHA,[red]),[POLICY])
            gh.assert_called_once_with(['api',f'repos/{REPO}/actions/jobs/20/logs'])
        with patch.object(g,'gh',side_effect=RuntimeError('no log access')):
            self.assertEqual(g.owner_policy_check_names(REPO,SHA,[red]),[])
        for log in ['', 'FAIL other policy rule', expected+'\nFAIL caller deleted']:
            with patch.object(g,'gh',return_value=log):
                self.assertEqual(g.owner_policy_check_names(REPO,SHA,[red]),[])
        with patch.object(g,'gh',return_value=expected) as gh:
            self.assertEqual(g.owner_policy_check_names(REPO,SHA,[{**red,'head_sha':'d'*40}]),[])
            gh.assert_not_called()

    def test_recheck_and_gate_share_repository_serialization(self):
        group = 'group: admiral-gate-write-${{ github.repository }}\n      cancel-in-progress: false'
        for f in ('reusable-chief-gate.yml','reusable-chief-respond.yml'):
            self.assertIn(group,(ROOT/'.github/workflows'/f).read_text())


if __name__=='__main__':unittest.main()
