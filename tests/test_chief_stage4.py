"""Offline Stage 4 gate replays: exact approvals, holds and complete proof."""
from copy import deepcopy
import importlib.util
from pathlib import Path
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('gate', ROOT / '.github/scripts/chief/gate.py')
g = importlib.util.module_from_spec(spec)
spec.loader.exec_module(g)
HEAD = 'c' * 40
BASE = 'd' * 40
APPROVAL = {'state':'APPROVED', 'user':{'login':'VetchTheSpy'}, 'author_association':'MEMBER', 'commit_id':HEAD}
GREEN = [{'name':'Tests', 'status':'completed', 'conclusion':'success', 'app':{'id':42}}]
CFG = {'stage':'4', 'bot':'admiral-worlock[bot]', 'approvers':set(), 'agents':set(), 'advisory':{'advisory'}}
PR = {'number':25, 'user':{'login':'mindfazer'}, 'state':'open', 'draft':False, 'head':{'sha':HEAD}, 'mergeable_state':'clean', 'base':{'sha':BASE}, '_stage4_proven':True}


class Stage4Gate(unittest.TestCase):
    def test_stage_and_risk_boundaries(self):
        files = ['src/matrix.py']
        evaluate = lambda **cfg: g.decide(PR, files, [APPROVAL], 0, GREEN, [], [], {**CFG, **cfg})
        self.assertEqual(evaluate()['action'], 'merge')
        self.assertEqual(evaluate(stage='3')['action'], 'wait_human')
        self.assertEqual(evaluate(stage='5')['action'], 'merge')
        self.assertEqual(evaluate(stage='5-unknown')['action'], 'wait_human')
        for file in ('README.md', '.github/workflows/tests.yml'):
            self.assertEqual(g.decide(PR, [file], [APPROVAL], 0, GREEN, [], [], CFG)['action'],
                             'merge' if file == 'README.md' else 'wait_human')

    def test_refuses_incomplete_or_changed_evidence(self):
        red = {'name':'advisory', 'status':'completed', 'conclusion':'failure'}
        for pr, approval, threads, checks in (
            (PR, {**APPROVAL, 'commit_id':BASE}, 0, GREEN),
            (PR, APPROVAL, 1, GREEN), (PR, APPROVAL, 0, []),
            (PR, APPROVAL, 0, GREEN + [red]),
            ({**PR, '_stage4_proven':False}, APPROVAL, 0, GREEN),
            ({**PR, 'labels':[{'name':'do-not-merge'}]}, APPROVAL, 0, GREEN),
            ({**PR, 'labels':[{'name':'needs-human'}]}, APPROVAL, 0, GREEN),
        ):
            self.assertNotEqual(g.decide(pr, ['src/main.py'], [approval], threads, checks, [], [], CFG)['action'], 'merge')

    def test_required_context_must_be_green_from_expected_provider(self):
        def rules(name, integration):
            return [{'type':'required_status_checks', 'parameters':{'required_status_checks':[{'context':name, 'integration_id':integration}]}}]
        self.assertTrue(g.stage4_required_green(rules('Tests', 42), GREEN, []))
        self.assertFalse(g.stage4_required_green(rules('Tests', 99), GREEN, []))
        self.assertFalse(g.stage4_required_green(rules('Missing', None), GREEN, []))
        self.assertFalse(g.stage4_required_green([{'type':'required_workflows'}], GREEN, []))

    def test_merge_checks_live_head_and_expected_sha(self):
        data = (PR, ['src/main.py'], [APPROVAL], 0, GREEN, [], [])
        decision = g.decide(*data, CFG)
        with patch.object(g, 'collect', return_value=(data, None)), patch.object(g, 'api') as api:
            g.stage4_merge('hothsys/matrix', decision, CFG)
            api.assert_called_once_with('repos/hothsys/matrix/pulls/25/merge', method='PUT', fields={'sha':HEAD, 'merge_method':'squash'})
        changed = deepcopy(data)
        changed[0]['head']['sha'] = BASE
        with patch.object(g, 'collect', return_value=(changed, None)), patch.object(g, 'api') as api:
            g.stage4_merge('hothsys/matrix', decision, CFG)
            api.assert_not_called()

    def test_dependency_exception_survives_stage4(self):
        pr = {**PR, 'user':{'login':'dependabot[bot]'}, '_verified_dependency_head':HEAD,
              '_patches':[{'filename':'package.json', 'patch':'@@ -1 +1 @@\n-"example": "1.0.0"\n+"example": "1.0.1"'}]}
        result = g.decide(pr, ['package.json'], [], 0, GREEN, [], [], CFG)
        self.assertTrue(result['auto3'])
        self.assertEqual(result['action'], 'merge')


if __name__ == '__main__':
    unittest.main()
