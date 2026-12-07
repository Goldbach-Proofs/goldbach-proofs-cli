"""Unit tests for goldbach_cli.archive_submit and entrypoint."""

from __future__ import annotations

import gzip
import io
import json
import tarfile
import tempfile
import unittest
import zipfile
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

from goldbach_cli import archive_submit, entrypoint


def _make_tar_gz(path: Path, files: dict[str, bytes]) -> None:
    with tarfile.open(path, "w:gz") as tf:
        for rel, data in files.items():
            info = tarfile.TarInfo(name=rel)
            info.size = len(data)
            tf.addfile(info, io.BytesIO(data))


def _make_zip(path: Path, files: dict[str, bytes]) -> None:
    with zipfile.ZipFile(path, "w") as zf:
        for rel, data in files.items():
            zf.writestr(rel, data)


class ArchiveSubmitTests(unittest.TestCase):
    def test_read_tar_zip_and_directory_and_infer_gap(self) -> None:
        entry = "lean/Conjectures/Cuts/Task43eedbd602c52072bc2f63c4.lean"
        helper = "lean/Conjectures/Cuts/Task43eedbd602c52072bc2f63c4/Part1.lean"
        payload = {
            entry: (
                b"import Mathlib\n"
                b"import Conjectures.Cuts.Task43eedbd602c52072bc2f63c4.Part1\n"
                b"theorem Conjectures.Cuts.Task43eedbd602c52072bc2f63c4 : True := trivial\n"
            ),
            helper: b"import Mathlib\ndef p1 := 1\n",
        }
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            tgz = root / "proof.tar.gz"
            zp = root / "proof.zip"
            folder = root / "folder"
            _make_tar_gz(tgz, payload)
            _make_zip(zp, payload)
            for rel, data in payload.items():
                p = folder / rel
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_bytes(data)

            for src in (tgz, zp, folder):
                got = archive_submit.read_proof_source(src)
                detected = archive_submit.detect_entry(got)
                self.assertEqual(detected, entry)
                mod = detected.removeprefix("lean/").removesuffix(".lean").replace("/", ".")
                self.assertEqual(
                    archive_submit.infer_gap_id(mod, "goldbach"),
                    "L-goldbach-cut-43eedbd602c52072bc2f63c4",
                )
                manifest, sha = archive_submit.validate_bundle(got, entry)
                self.assertEqual(len(manifest), 2)
                self.assertEqual(len(sha), 64)
                packed = archive_submit.pack_gbdl_v2(manifest, got)
                self.assertTrue(gzip.decompress(packed).startswith(b"GBDL\x02"))

    def test_validate_bundle_rejects_unreachable_and_cycle(self) -> None:
        entry = "lean/Conjectures/Goldbach/Main.lean"
        h1 = "lean/Conjectures/Goldbach/Main/H1.lean"
        h2 = "lean/Conjectures/Goldbach/Main/H2.lean"
        files = {
            entry: b"import Mathlib\ntheorem Main : True := trivial\n",
            h1: b"import Conjectures.Goldbach.Main.H2\n",
            h2: b"import Conjectures.Goldbach.Main.H1\n",
        }
        with self.assertRaises(SystemExit) as ctx:
            archive_submit.validate_bundle(files, entry)
        msg = str(ctx.exception)
        self.assertIn("unreachable", msg)

    def test_validate_bundle_enforces_128_kib_per_file_and_subdir_depth(self) -> None:
        entry = "lean/Conjectures/Goldbach/Sized.lean"
        oversized = (
            "import Mathlib\ntheorem Conjectures.Goldbach.Sized : True := trivial\n"
            + ("-- " + "a" * 76 + "\n") * 1700
        ).encode("utf-8")
        self.assertGreater(len(oversized), 128 * 1024)
        with self.assertRaises(SystemExit) as ctx:
            archive_submit.validate_bundle({entry: oversized}, entry)
        self.assertIn("128 KiB", str(ctx.exception))

        # Split across two <= 128 KiB files (> 128 KiB total) passes cleanly
        pad = ("-- " + "b" * 76 + "\n") * 1000  # ~80 KiB each
        h1 = "lean/Conjectures/Goldbach/Sized/PartA.lean"
        h2 = "lean/Conjectures/Goldbach/Sized/Sub/PartB.lean"
        split_files = {
            h1: ("import Mathlib\n" + pad + "lemma partA : True := trivial\n").encode("utf-8"),
            h2: ("import Mathlib\nimport Conjectures.Goldbach.Sized.PartA\n" + pad + "lemma partB : True := partA\n").encode("utf-8"),
            entry: b"import Mathlib\nimport Conjectures.Goldbach.Sized.Sub.PartB\ntheorem Conjectures.Goldbach.Sized : True := partB\n",
        }
        self.assertGreater(sum(len(v) for v in split_files.values()), 128 * 1024)
        manifest, _ = archive_submit.validate_bundle(split_files, entry)
        self.assertEqual(len(manifest), 3)

        # Helper subdir depth > 3 rejected
        too_deep = "lean/Conjectures/Goldbach/Sized/A/B/C/D/Leaf.lean"
        with self.assertRaises(SystemExit) as ctx_deep:
            archive_submit.validate_bundle(
                {
                    entry: b"import Mathlib\nimport Conjectures.Goldbach.Sized.A.B.C.D.Leaf\ntheorem Conjectures.Goldbach.Sized : True := trivial\n",
                    too_deep: b"import Mathlib\nlemma leaf : True := trivial\n",
                },
                entry,
            )
        self.assertIn("depth", str(ctx_deep.exception))

    def test_submit_gap_dry_run_via_cli(self) -> None:
        entry = "lean/Conjectures/Cuts/Task43eedbd602c52072bc2f63c4.lean"
        stmt = "1 + 1 = 2"
        files = {
            entry: f"import Mathlib\ntheorem Conjectures.Cuts.Task43eedbd602c52072bc2f63c4 : {stmt} := rfl\n".encode("utf-8")
        }
        with tempfile.TemporaryDirectory() as tmp:
            tgz = Path(tmp) / "bundle.tar.gz"
            _make_tar_gz(tgz, files)
            buf = io.StringIO()
            with (
                patch(
                    "goldbach_cli.archive_submit._http_json",
                    return_value=(200, {"gap": {"statement": stmt, "claims_closed": False}}),
                ),
                patch("sys.argv", ["goldbach_cli.py", "submit-gap", str(tgz), "--dry-run"]),
                redirect_stdout(buf),
            ):
                entrypoint.main()
            out = json.loads(buf.getvalue())
            self.assertTrue(out["dry_run"])
            self.assertEqual(out["preflight"], "PASS")
            self.assertEqual(out["gap"], "L-goldbach-cut-43eedbd602c52072bc2f63c4")
            self.assertTrue(out["statement_matched"])


if __name__ == "__main__":
    unittest.main()
