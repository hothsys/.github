"""Offline checks for the bounded Stage 4 obligation ladder."""
import importlib.util
import io
from contextlib import redirect_stdout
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

LATER = '2026-12-17T14:12:00Z'
ISSUE = 'https://github.com/hothsys/.github/issues/689'
PR = 'https://github.com/hothsys/.github/pull/689'
RECOMMENDATION = 'Use the named build artifact first. Rebuild only after it expires.'


def source(url=ISSUE, body=ASK, at=T):
    return c('hgosalia', at, body, html_url=url, node_id='source', updated_at=LATER)


def answer(url=ISSUE, at=LATER, who='one'):
    return c(who, at, f'{RECOMMENDATION} [Original ask]({url})', node_id='reply')


def rendered(url=ISSUE):
    return f'<p>{RECOMMENDATION} <a href="{url}">Original ask</a></p>'


def snapshot(original, reply, html_text=None, **source_fields):
    return patch.object(o, 'linked_snapshot', return_value=(
        {'body': original['body'], 'lastEditedAt': None, **source_fields},
        {'body': reply['body'], 'bodyHTML': html_text if html_text is not None else rendered(original['html_url'])},
    ))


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

    def test_actual_sweep_clears_exact_issue_body_link_before_first_nudge(self):
        first = source()
        linked = answer()

        class Fake:
            agents = {'one'}
            def __init__(self, answers):
                self.comments = answers[:]
                self.posts = []
            def get(self, path):
                return {**first, 'number': 689, 'state': 'open', 'labels': []}
            def rows(self, path):
                return self.comments
            def comment(self, n, body):
                self.posts.append(body)

        plain = Fake([c('one', LATER, RECOMMENDATION)])
        with_link = Fake([linked])
        with snapshot(first, linked) as check, patch.object(o, 'red_obligation', return_value=None), patch.object(o, 'branchless_obligation', return_value=None):
            o.sweep(plain, 689, now=o.moment('2026-12-17T15:00:00Z'))
            o.sweep(with_link, 689, now=o.moment('2026-12-17T15:00:00Z'))
        self.assertEqual(len(plain.posts), 1)
        self.assertEqual(with_link.posts, [])
        check.assert_called_once_with('source', 'reply')

    def test_matches_exact_comment_on_issue_or_pr_and_not_another_anchor(self):
        for base in (ISSUE, PR):
            for suffix in ('issuecomment-321', 'pullrequestreview-321') if base == PR else ('issuecomment-321',):
                with self.subTest(base=base, suffix=suffix):
                    first = source(base, body='Context only.')
                    original = source(f'{base}#{suffix}')
                    right = answer(original['html_url'])
                    wrong = answer(f'{base}#issuecomment-789')
                    thread = answer(base)
                    with snapshot(original, right) as check:
                        self.assertIsNotNone(o.outstanding_ask(first, [original, wrong, thread], [], {'one'}))
                        check.assert_not_called()
                        self.assertIsNone(o.outstanding_ask(first, [original, right], [], {'one'}))
                        check.assert_called_once_with('source', 'reply')

    def test_wrong_person_or_non_later_reply_does_not_need_snapshot(self):
        first = source()
        with patch.object(o, 'linked_snapshot') as check:
            for item in (answer(who='two'), answer(at=T), answer(at='2026-12-17T11:20:00Z')):
                with self.subTest(item=item):
                    self.assertIsNotNone(o.outstanding_ask(first, [item], [], {'one', 'two'}))
            check.assert_not_called()

    def test_ambiguous_link_in_one_source_does_not_clear(self):
        linked = answer()
        for extra in ('- [ ] @one: Another ask.', '- [ ] @two: Another ask.', '- [ ] Do a thing.'):
            with self.subTest(extra=extra), patch.object(o, 'linked_snapshot') as check:
                first = source(body=f'{ASK}\n{extra}')
                self.assertIsNotNone(o.outstanding_ask(first, [linked], [], {'one', 'two'}))
                check.assert_not_called()

    def test_link_only_quote_code_wrong_href_and_edited_source_stay_open(self):
        first, linked = source(), answer()
        for text in (
            f'<blockquote>{rendered()}</blockquote><p>Unrelated prose.</p>',
            f'<pre>{rendered()}</pre><p>Unrelated prose.</p>',
            f'<h2>Action Items</h2><p><a href="{ISSUE}">Original ask</a></p>',
            rendered(f'{ISSUE}#issuecomment-321'),
        ):
            with self.subTest(text=text), snapshot(first, linked, text):
                self.assertIsNotNone(o.outstanding_ask(first, [linked], [], {'one'}))
        for fields in ({'lastEditedAt': T}, {'body': 'Concurrent source edit.'}):
            with self.subTest(fields=fields), snapshot(first, linked, **fields):
                self.assertIsNotNone(o.outstanding_ask(first, [linked], [], {'one'}))

    def test_link_answers_original_even_when_reply_opens_its_own_ask(self):
        first = source()
        reply = answer()
        reply['body'] += '\n\nWould you check the fallback?\n## Action Items\n- [ ] @two: Verify the fallback.'
        with snapshot(first, reply):
            self.assertEqual(o.outstanding_ask(first, [reply], [], {'one', 'two'})[:2], (o.moment(LATER), 'two'))

    def test_repeating_same_ask_keeps_original_anchor_and_clock(self):
        first = source()
        same = source(f'{ISSUE}#issuecomment-745', at='2026-12-17T13:00:00Z')
        linked = answer()
        with snapshot(first, linked) as check:
            self.assertIsNone(o.outstanding_ask(first, [same, linked], [], {'one'}))
            check.assert_called_once_with('source', 'reply')
        wrong = answer(same['html_url'])
        with snapshot(first, wrong, rendered(same['html_url'])) as check:
            pending = o.outstanding_ask(first, [same, wrong], [], {'one'})
            self.assertIsNotNone(pending)
            self.assertEqual(pending[0], o.moment(T))
            check.assert_called_once()

    def test_current_pr_url_is_not_legacy_evidence_regardless_of_punctuation_or_case(self):
        current = source(PR)
        for ref in (f'`{PR}`', f'{PR}:', PR.upper()):
            with self.subTest(ref=ref):
                reply = c('one', LATER, f'Context for {ref}', node_id='reply')
                with snapshot(current, reply, f'<p><code>{ref}</code></p>'):
                    self.assertIsNotNone(o.outstanding_ask(current, [reply], [], {'one'}))
        distinct_pr = c('one', LATER, f'Work is in {PR}3.')
        self.assertIsNone(o.outstanding_ask(current, [distinct_pr], [], {'one'}))

    def test_existing_completion_commit_run_review_and_blocker_evidence(self):
        first = source(PR)
        for text in (
            'Use https://github.com/hothsys/.github/pull/123',
            'Use https://github.com/hothsys/.github/commit/123abcd',
            'Check https://github.com/hothsys/.github/actions/runs/123',
            'Verified the test suite.',
            'Still blocked on the prerequisite.',
        ):
            with self.subTest(text=text):
                self.assertIsNone(o.outstanding_ask(first, [c('one', LATER, text)], [], {'one'}))
        for state in ('APPROVED', 'CHANGES_REQUESTED'):
            self.assertIsNone(o.outstanding_ask(first, [], [c('one', LATER, '', state=state)], {'one'}))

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

    def test_refused_write_names_the_step(self):
        for refused, at, step in (
            ('comment', '2026-12-17T14:00:00Z', 'comment'),
            ('hold', '2026-12-22T22:00:00Z', 'needs-human label'),
        ):
            class Fake:
                agents={'one','two'}
                def get(self,path):return {**c('hgosalia',T,ASK),'number':12,'state':'open','labels':[],'updated_at':T}
                def rows(self,path):return []
                def comment(self,n,body):
                    if refused=='comment':raise RuntimeError('refused')
                def hold(self,n):raise RuntimeError('refused')
            out=io.StringIO()
            with self.subTest(refused), patch.object(o,'red_obligation',return_value=None), patch.object(o,'branchless_obligation',return_value=None):
                with redirect_stdout(out), self.assertRaises(RuntimeError):
                    o.sweep(Fake(),12,now=o.moment(at))
                self.assertIn(f'obligation {step} write failed on #12',out.getvalue())

    def test_sweepr_126_owner_wait_labels_and_stops_agent_follow_up(self):
        # sweepr #126 shape (#809): an older open ask to the agent, then the
        # latest trusted Action Items leave the Mac run with the owner.
        for form in ('Boss: run the Mac steps.', 'The Boss: run the Mac steps.',
                      '@hgosalia: run the Mac steps.', 'Boss (@hgosalia): run the Mac steps.'):
            class Fake:
                agents = {'mindfazer', 'vetchthespy'}
                def __init__(self): self.posts = []; self.holds = []
                def get(self, path):
                    return {**c('hgosalia', T, '## Action Items\n- [ ] @mindfazer: report back.'),
                            'number': 126, 'state': 'open', 'labels': [], 'updated_at': T,
                            'assignees': [{'login': 'mindfazer'}]}
                def rows(self, path):
                    if path.endswith('/comments'):
                        return [c('mindfazer', '2026-12-17T13:00:00Z',
                                  'No branch yet.\n\n## Action Items\n- [ ] ' + form)]
                    return []
                def comment(self, n, body): self.posts.append(body)
                def hold(self, n): self.holds.append(n)
            f = Fake()
            with self.subTest(form=form):
                o.sweep(f, 126, now=o.moment('2026-12-17T15:00:00Z'))
                self.assertEqual(f.posts, [])
                self.assertEqual(f.holds, [126])

    def test_priority_only_owner_line_keeps_agent_follow_up(self):
        class Fake:
            agents = {'one', 'two'}
            def __init__(self): self.posts = []; self.holds = []
            def get(self, path):
                return {**c('hgosalia', T, ASK), 'number': 12, 'state': 'open',
                        'labels': [], 'updated_at': T}
            def rows(self, path):
                return [c('one', '2026-12-17T13:00:00Z',
                          '## Action Items\n- [ ] The Boss: priority call.')] if path.endswith('/comments') else []
            def comment(self, n, body): self.posts.append(body)
            def hold(self, n): self.holds.append(n)
        f = Fake()
        with patch.object(o, 'red_obligation', return_value=None), patch.object(o, 'branchless_obligation', return_value=None):
            o.sweep(f, 12, now=o.moment('2026-12-17T15:00:00Z'))
        self.assertEqual(len(f.posts), 1)
        self.assertEqual(f.holds, [])

    def test_fenced_action_not_parsed(self):
        self.assertIsNone(o.parse_actions('```md\n'+ASK+'\n```'))


if __name__=='__main__':unittest.main()
