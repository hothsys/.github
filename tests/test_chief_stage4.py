"""Offline Stage 4 gate replays: exact approvals, holds and complete proof."""
import ast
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
    def test_method_names_and_policy_threshold(self):
        for name in ('gate.py', 'rerun.py', 'obligations.py'):
            path = ROOT / '.github/scripts/chief' / name
            for node in ast.walk(ast.parse(path.read_text())):
                if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    self.assertNotRegex(node.name, r'(?i)stage_?\d+', f'{path.name}:{node.lineno}')
        for stage, enabled in (('3', False), ('4', True), ('5', True), ('6', True)):
            self.assertEqual(g.uses_verified_gate_policy(stage), enabled)

    def test_stage_and_risk_boundaries(self):
        files = ['src/matrix.py']
        evaluate = lambda **cfg: g.decide(PR, files, [APPROVAL], 0, GREEN, [], [], {**CFG, **cfg})
        self.assertEqual(evaluate()['action'], 'merge')
        self.assertEqual(evaluate(stage='3')['action'], 'wait_human')
        self.assertEqual(evaluate(stage='5')['action'], 'merge')
        self.assertEqual(evaluate(stage='6')['action'], 'merge')
        self.assertEqual(evaluate(stage='5-unknown')['action'], 'wait_human')
        for file in ('README.md', '.github/workflows/tests.yml'):
            for stage in ('4', '5', '6'):
                self.assertEqual(g.decide(PR, [file], [APPROVAL], 0, GREEN, [], [], {**CFG, 'stage':stage})['action'],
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
        self.assertTrue(g.required_checks_are_green(rules('Tests', 42), GREEN, []))
        self.assertFalse(g.required_checks_are_green(rules('Tests', 99), GREEN, []))
        self.assertFalse(g.required_checks_are_green(rules('Missing', None), GREEN, []))
        self.assertFalse(g.required_checks_are_green([{'type':'required_workflows'}], GREEN, []))

    def test_merge_checks_live_head_and_expected_sha(self):
        data = (PR, ['src/main.py'], [APPROVAL], 0, GREEN, [], [])
        decision = g.decide(*data, CFG)
        with patch.object(g, 'collect', return_value=(data, None)), patch.object(g, 'api') as api:
            g.merge_if_verified('hothsys/matrix', decision, CFG)
            api.assert_called_once_with('repos/hothsys/matrix/pulls/25/merge', method='PUT', fields={'sha':HEAD, 'merge_method':'squash'})
        changed = deepcopy(data)
        changed[0]['head']['sha'] = BASE
        with patch.object(g, 'collect', return_value=(changed, None)), patch.object(g, 'api') as api:
            g.merge_if_verified('hothsys/matrix', decision, CFG)
            api.assert_not_called()

    def test_unknown_gets_one_extra_read_and_no_write_retry(self):
        ready = (deepcopy(PR), ['src/main.py'], [APPROVAL], 0, GREEN, [], [])
        pending = deepcopy(ready)
        pending[0]['mergeable_state'] = 'unknown'
        decision = g.decide(*ready, CFG)
        for final, success, reason in (
            (ready, True, ''), (pending, False, 'mergeability unknown'),
            (({**PR, 'mergeable_state': 'blocked'}, *ready[1:]), False, 'mergeability blocked'),
            (({**PR, 'head': {'sha': BASE}}, *ready[1:]), False, 'head changed'),
        ):
            with patch.object(g, 'collect', side_effect=[(pending, None), (final, None)]) as reads, \
                 patch.object(g.time, 'sleep') as delay:
                self.assertEqual(g.recheck_merge_evidence('hothsys/matrix', decision, CFG), '' if success else reason)
                self.assertEqual(reads.call_count, 2)
                delay.assert_called_once_with(2)
        with patch.object(g, 'collect', side_effect=[(pending, None), (ready, None)]) as reads, \
             patch.object(g.time, 'sleep'), patch.object(g, 'api', side_effect=RuntimeError('ambiguous write')) as api:
            g.merge_if_verified('hothsys/matrix', decision, CFG)
            self.assertEqual(reads.call_count, 2)
            api.assert_called_once_with('repos/hothsys/matrix/pulls/25/merge', method='PUT',
                                        fields={'sha':HEAD, 'merge_method':'squash'})

    def test_definitive_states_and_changed_evidence_do_not_wait(self):
        ready = (deepcopy(PR), ['src/main.py'], [APPROVAL], 0, GREEN, [], [])
        decision = g.decide(*ready, CFG)
        for state, reason in (
            ('dirty', 'mergeability dirty'), ('blocked', 'mergeability blocked'),
            ('unstable', 'mergeability unstable'), (None, 'mergeability not verified clean'),
        ):
            changed = ({**PR, 'mergeable_state': state}, *ready[1:])
            with patch.object(g, 'collect', return_value=(changed, None)) as read, patch.object(g.time, 'sleep') as delay:
                self.assertEqual(g.recheck_merge_evidence('hothsys/matrix', decision, CFG), reason)
                read.assert_called_once()
                delay.assert_not_called()
        for data, reason in (
            (({**PR, 'base': {'sha': HEAD}}, *ready[1:]), 'base changed'),
            (({**PR, 'labels': [{'name': 'hold'}]}, *ready[1:]), 'hold state changed'),
            ((PR, ready[1], [], 0, GREEN, [], []), 'review evidence changed'),
            ((PR, ready[1], [APPROVAL], 1, GREEN, [], []), 'review threads changed'),
            ((PR, ready[1], [APPROVAL], 0, [{**GREEN[0], 'id': 44}], [], []), 'CI evidence changed'),
            (({**PR, '_stage4_proven': False}, *ready[1:]), 'required checks or protection evidence incomplete'),
        ):
            with patch.object(g, 'collect', return_value=(data, None)), patch.object(g.time, 'sleep') as delay:
                self.assertEqual(g.recheck_merge_evidence('hothsys/matrix', decision, CFG), reason)
                delay.assert_not_called()

    def test_only_a_cancelled_gate_run_may_leave_the_head_unstable(self):
        gate = {'name':'gate / admiral-worlock-gate', 'status':'completed', 'conclusion':'cancelled', 'app':{'slug':'github-actions'}}
        ok = [{'state':'success'}]
        for state, extra, statuses, reason in (
            ('unstable', [gate], ok, ''),
            ('unstable', [], ok, 'mergeability unstable'),
            ('unstable', [{**gate, 'name':'Tests'}], ok, None),
            ('unstable', [{**gate, 'conclusion':'failure'}], ok, 'mergeability unstable'),
            ('unstable', [{**gate, 'status':'in_progress', 'conclusion':None}], ok, 'mergeability unstable'),
            ('unstable', [{**gate, 'app':{'slug':'other'}}], ok, 'mergeability unstable'),
            ('unstable', [gate], [{'state':'pending'}], None),
            ('blocked', [gate], ok, 'mergeability blocked'),
            ('dirty', [gate], ok, 'mergeability dirty'),
        ):
            data = ({**PR, 'mergeable_state':state}, ['src/main.py'], [APPROVAL], 0, GREEN + extra, statuses, [])
            decision = g.decide(*data, CFG)
            with patch.object(g, 'collect', return_value=(data, None)):
                got = g.recheck_merge_evidence('hothsys/matrix', decision, CFG)
            if reason is None:
                self.assertNotEqual(got, '', (state, extra, statuses))
            else:
                self.assertEqual(got, reason, (state, extra, statuses))

    def test_deferred_gate_posts_no_merge_announcement(self):
        pr = {**PR, 'labels': [{'name': 'risk:medium'}]}
        data = (pr, ['src/main.py'], [APPROVAL], 0, GREEN, [], [])
        decision = g.decide(*data, CFG)
        blocked = ({**pr, 'mergeable_state': 'blocked'}, *data[1:])
        with patch.object(g, 'collect', return_value=(blocked, None)) as read, \
             patch.object(g.time, 'sleep'), patch.object(g, 'api', return_value=[]) as api:
            g.apply('hothsys/matrix', decision, '4', False, {**CFG, 'label_policy': ([], [])})
            read.assert_called_once()
            posts = [c.kwargs['fields']['body'] for c in api.call_args_list
                     if c.kwargs.get('method') == 'POST' and 'body' in c.kwargs.get('fields', {})]
            self.assertEqual(len(posts), 1)
            self.assertIn('Automatic Stage 4 merge pending', posts[0])
            self.assertIn('once a fresh check passes', posts[0])
            self.assertIn('`hold` label', posts[0])
            self.assertNotIn('press Merge', posts[0])
            self.assertNotIn('will merge', posts[0])
            self.assertFalse(any(c.kwargs.get('method') == 'PUT' for c in api.call_args_list))

    def test_renovate_dependency_exception_survives_stage4(self):
        pr = {**PR, 'user':{'login':'renovate[bot]'}, '_verified_dependency_head':HEAD,
              '_patches':[{'filename':'package.json', 'patch':'@@ -1 +1 @@\n-"example": "1.0.0"\n+"example": "1.0.1"'}]}
        result = g.decide(pr, ['package.json'], [], 0, GREEN, [], [], CFG)
        self.assertTrue(result['auto3'])
        self.assertEqual(result['action'], 'merge')
        report = g.report_body(result, '4')
        self.assertNotIn('auto-approved', report)
        self.assertNotIn('will merge', report)


if __name__ == '__main__':
    unittest.main()
