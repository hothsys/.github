import hashlib
import io
import json
import pathlib
import sys
import unittest
import zipfile
from typing import ClassVar

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / ".github/scripts"))
from board_sweep_checkpoint import MEMBER, NAME, artifact_for, decode_checkpoint


class AdapterTests(unittest.TestCase):
    config: ClassVar = dict(
        repo="hothsys/.github", workflow_id=5, current_run=109, current_number=19, cutover_run=11
    )

    def run_event(self, id, number, status):
        return dict(
            id=id,
            run_number=number,
            run_attempt=1,
            status="completed",
            conclusion=status,
            event="workflow_dispatch",
            head_branch="main",
            workflow_id=5,
            repository={"full_name": "hothsys/.github"},
        )

    def artifact(self, run, **kw):
        return dict(
            dict(
                id=12,
                name=NAME,
                size_in_bytes=14,
                expired=False,
                digest="sha256:" + "a" * 64,
                workflow_run={"id": run},
            ),
            **kw,
        )

    def test_interrupted_runs_never_advance(self):
        runs = [
            self.run_event(108, 18, "cancelled"),
            self.run_event(107, 17, "failure"),
            self.run_event(106, 16, "success"),
            self.run_event(105, 15, "success"),
        ]

        def lookup(id):
            self.assertEqual(id, 106)
            return {"total_count": 1, "artifacts": [self.artifact(id)]}

        self.assertEqual(artifact_for(runs, lookup, **self.config)[0], 12)

    def test_expired_missing_or_wrong_run_does_not_fall_back(self):
        runs = [self.run_event(106, 16, "success"), self.run_event(105, 15, "success")]
        for artifacts in ([], [self.artifact(106, expired=True)], [self.artifact(105)]):
            with self.subTest(artifacts=artifacts), self.assertRaises(ValueError):
                artifact_for(
                    runs,
                    lambda _, rows=artifacts: {"total_count": len(rows), "artifacts": rows},
                    **self.config,
                )

    def test_explicit_cutover_only(self):
        self.assertIsNone(artifact_for([], None, **dict(self.config, current_number=11)))
        with self.assertRaises(ValueError):
            artifact_for([], None, **self.config)

    def test_bounded_cutover_can_recover_from_a_missed_or_failed_start(self):
        cfg = dict(self.config, current_number=12, cutover_last=12)
        earlier = self.run_event(90, 10, "success")
        failed = self.run_event(91, 11, "failure")
        self.assertIsNone(artifact_for([earlier, failed], None, **cfg))
        with self.assertRaises(ValueError):
            artifact_for([earlier, failed], None, **dict(cfg, current_number=13))

    def test_an_existing_success_prevents_reset_even_during_cutover(self):
        cfg = dict(self.config, current_number=12, cutover_last=12)
        success = self.run_event(91, 11, "success")
        with self.assertRaises(ValueError):
            artifact_for([dict(success, run_attempt=2)], None, **cfg)
        with self.assertRaises(ValueError):
            artifact_for([success], lambda _: {"total_count": 0, "artifacts": []}, **cfg)
        self.assertEqual(
            artifact_for(
                [success], lambda run: {"total_count": 1, "artifacts": [self.artifact(run)]}, **cfg
            )[0],
            12,
        )

    def test_validate_bytes_and_schema(self):
        state = {"version": 1, "items": {}, "complete_at": 100}
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as archive:
            archive.writestr(MEMBER, json.dumps(state))
        blob = buf.getvalue()
        digest = "sha256:" + hashlib.sha256(blob).hexdigest()
        self.assertEqual(decode_checkpoint(blob, digest), state)
        with self.assertRaises(ValueError):
            decode_checkpoint(blob + b"!", digest)


if __name__ == "__main__":
    unittest.main()
