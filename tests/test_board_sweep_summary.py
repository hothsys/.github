"""Exercise the workflow's renderer and existing public-scope checks offline."""

import io
import textwrap
import unittest
from pathlib import Path

workflow = Path(__file__).resolve().parents[1] / '.github/workflows/board-sweep.yml'
source = workflow.read_text().split("python3 - <<'PY'\n", 1)[1].rsplit('          PY\n', 1)[0]
functions = {'__name__': 'board_sweep_fixture'}
exec(compile(textwrap.dedent(source), str(workflow), 'exec'), functions)


class BoardSweepSummary(unittest.TestCase):
    def render(self, data):
        output = io.StringIO()
        functions['write_summary'](data, output)
        return output.getvalue()

    def test_grouped_validated_results(self):
        repo = 'https://api.github.com/repos/hothsys/example'
        review = {'repository_url': repo, 'number': 2, 'pull_request': {}, 'title': 'Review [labels]'}
        mention = {'repository_url': repo, 'number': 3, 'title': 'One\nline <title>'}
        match = {
            'object_url': f'{repo}/issues/comments/91', 'object_type': 'IssueComment',
            'property': 'body', 'fragment': '@mindfazer fixture-only text',
        }
        other = {'repository_url': 'https://api.github.com/repos/hothsys/audit', 'number': 5,
                 'title': 'Excluded title'}
        responses = iter((
            {'total_count': 1, 'items': [review]},
            {'total_count': 3, 'items': [{**review, 'text_matches': [match]}, mention, other]},
            [{'full_name': 'hothsys/example', 'id': 4, 'private': False, 'visibility': 'public'}],
        ))
        data = functions['report'](lambda *_: next(responses), 'cutoff', 'slot', lambda: None)
        out = self.render(data)
        self.assertIn('Sweep incomplete.', out)
        self.assertIn('#### Review requested (1)', out)
        self.assertIn('#### Mentions (1)', out)
        self.assertEqual(out.count('[#2]('), 1)
        self.assertEqual(out.count('##### example'), 2)
        self.assertIn('[#2](https://github.com/hothsys/example/pull/2) | Review &#91;labels&#93;', out)
        self.assertIn('also mentioned · [comment](https://github.com/hothsys/example/pull/2#issuecomment-91)', out)
        self.assertIn('[#3](https://github.com/hothsys/example/issues/3) | One line &#60;title&#62;', out)
        for text in ('Mention (item link)', 'fixture-only text', 'Excluded title'):
            self.assertNotIn(text, out)

    def test_empty_and_failed(self):
        for state, warning, expected in (
            ('complete', [], 'No matching review requests or mentions.'),
            ('failed', ['Fixture failure'], 'Sweep failed. No results verified.\n\nFixture failure'),
        ):
            out = self.render({'state': state, 'items': [], 'warnings': warning})
            self.assertIn(expected, out)
            self.assertNotIn('#### Mentions', out)


if __name__ == '__main__':
    unittest.main()
