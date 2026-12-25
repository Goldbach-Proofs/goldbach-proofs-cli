"""Unit tests for goldbach_cli.leck_preflight and submit-gap --leck integration."""

from __future__ import annotations

import hashlib
import io
import json
import os
import stat
import subprocess
import tarfile
import tempfile
import unittest
import zipfile
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

from goldbach_cli import entrypoint, leck_preflight


def _make_fake_release_zip(version: str, target: str) -> tuple[bytes, str]:
    buf = io.BytesIO()
    prefix = f"leck-v{version}-{target}/bin/"
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr(prefix + "leck.exe", b"fake-leck-win")
        zf.writestr(prefix + "leck-worker.exe", b"fake-worker-win")
    raw = buf.getvalue()
    return raw, hashlib.sha256(raw).hexdigest()


def _make_fake_release_targz(version: str, target: str, *, include_kernel: bool = False) -> tuple[bytes, str]:
    buf = io.BytesIO()
    prefix = f"leck-v{version}-{target}/bin/"
    entries: list[tuple[str, bytes, int]] = [
        ("leck", b"fake-leck-unix", 0o755),
        ("leck-worker", b"fake-worker-unix", 0o755),
    ]
    if include_kernel:
        entries.append(("leck-kernel", b"fake-kernel-unix", 0o644))
    with tarfile.open(fileobj=buf, mode="w:gz") as tf:
        for name, data, mode in entries:
            info = tarfile.TarInfo(name=prefix + name)
            info.size = len(data)
            info.mode = mode
            tf.addfile(info, io.BytesIO(data))
    raw = buf.getvalue()
    return raw, hashlib.sha256(raw).hexdigest()


class LeckPreflightTests(unittest.TestCase):
    def test_detect_host_target_matrix(self) -> None:
        with patch("platform.system", return_value="Windows"), patch("platform.machine", return_value="AMD64"):
            self.assertEqual(leck_preflight.detect_host_target(), ("x86_64-pc-windows-msvc", "zip"))
        with patch("platform.system", return_value="Linux"), patch("platform.machine", return_value="x86_64"):
            self.assertEqual(leck_preflight.detect_host_target(), ("x86_64-unknown-linux-gnu", "tar.gz"))
        with patch("platform.system", return_value="Darwin"), patch("platform.machine", return_value="arm64"):
            self.assertEqual(leck_preflight.detect_host_target(), ("aarch64-apple-darwin", "tar.gz"))
        with patch("platform.system", return_value="FreeBSD"), patch("platform.machine", return_value="riscv64"):
            with self.assertRaises(SystemExit) as ctx:
                leck_preflight.detect_host_target()
            self.assertIn("Unsupported host platform", str(ctx.exception))

    def test_ensure_leck_binary_downloads_verifies_sha_and_caches(self) -> None:
        target, ext = leck_preflight.detect_host_target()
        ver = "0.5.3"
        archive_name = f"leck-v{ver}-{target}.{ext}"
        raw, digest = (
            _make_fake_release_zip(ver, target)
            if ext == "zip"
            else _make_fake_release_targz(ver, target, include_kernel=True)
        )
        sha_bytes = f"{digest}  {archive_name}\n".encode("utf-8")

        download_calls: list[str] = []

        def fake_download_bytes(url: str, *, timeout: int = 120) -> bytes:
            download_calls.append(url)
            self.assertTrue(url.endswith(f"{archive_name}.sha256"))
            return sha_bytes

        def fake_download_file(url: str, dst: Path, *, timeout: int = 300) -> None:
            download_calls.append(url)
            self.assertTrue(url.endswith(archive_name))
            dst.write_bytes(raw)

        with tempfile.TemporaryDirectory() as tmp:
            cache_root = Path(tmp) / "leck-cache"
            with (
                patch.dict(os.environ, {"GOLDBACH_LECK_BIN": ""}, clear=False),
                patch.object(leck_preflight, "_download_bytes", side_effect=fake_download_bytes),
                patch.object(leck_preflight, "_download_file", side_effect=fake_download_file),
            ):
                lb, wb, rver = leck_preflight.ensure_leck_binary(version=ver, cache_root=cache_root, quiet=True)
                self.assertEqual(rver, ver)
                self.assertTrue(lb.is_file())
                self.assertTrue(wb.is_file())
                if os.name != "nt":
                    kb = lb.parent / "leck-kernel"
                    self.assertTrue(kb.is_file())
                    self.assertTrue(bool(kb.stat().st_mode & stat.S_IXUSR))
                self.assertEqual(len(download_calls), 2)

                # Second call hits local cache with zero network requests
                lb2, wb2, _ = leck_preflight.ensure_leck_binary(version=ver, cache_root=cache_root, quiet=True)
                self.assertEqual(lb2, lb)
                self.assertEqual(wb2, wb)
                self.assertEqual(len(download_calls), 2)

    def test_ensure_leck_binary_rejects_sha_mismatch(self) -> None:
        target, ext = leck_preflight.detect_host_target()
        ver = "0.5.3"
        archive_name = f"leck-v{ver}-{target}.{ext}"
        raw, _ = _make_fake_release_zip(ver, target) if ext == "zip" else _make_fake_release_targz(ver, target)
        wrong_sha = f"{'0' * 64}  {archive_name}\n".encode("utf-8")

        with tempfile.TemporaryDirectory() as tmp:
            with (
                patch.dict(os.environ, {"GOLDBACH_LECK_BIN": ""}, clear=False),
                patch.object(leck_preflight, "_download_bytes", return_value=wrong_sha),
                patch.object(leck_preflight, "_download_file", side_effect=lambda _u, dst, **_kw: dst.write_bytes(raw)),
                self.assertRaises(SystemExit) as ctx,
            ):
                leck_preflight.ensure_leck_binary(version=ver, cache_root=Path(tmp), quiet=True)
            self.assertIn("SHA-256 mismatch", str(ctx.exception))

    def test_safe_extract_rejects_zip_slip(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            bad_zip = root / "evil.zip"
            with zipfile.ZipFile(bad_zip, "w") as zf:
                zf.writestr("../escape.txt", b"pwn")
            with self.assertRaises(SystemExit) as ctx:
                leck_preflight._safe_extract_archive(bad_zip, root / "out", "zip")
            self.assertIn("unsafe zip member", str(ctx.exception))

    def test_build_prepared_manifest_goldbach_baseline_and_grh(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            lean_dir = Path(tmp) / "lean"
            lean_dir.mkdir()
            (lean_dir / "lakefile.toml").write_text('name = "goldbach"\n', encoding="utf-8")
            (lean_dir / "lean-toolchain").write_text("leanprover/lean4:v4.36.0\n", encoding="utf-8")

            lib = lean_dir / ".lake" / "build" / "lib" / "lean"
            mathlib_lib = lean_dir / ".lake" / "packages" / "mathlib" / ".lake" / "build" / "lib" / "lean"
            grh_lib = lean_dir / ".lake" / "packages" / "grh" / ".lake" / "build" / "lib" / "lean"
            for p in (
                mathlib_lib / "Mathlib.olean",
                lib / "ResearchSupport" / "Defs.olean",
                grh_lib / "Main.olean",
                grh_lib / "Statements.olean",
                lib / "Conjectures" / "Cuts" / "Task111111111111111111111111" / "Helper.olean",
                lib / "Conjectures" / "Cuts" / "Task111111111111111111111111.olean",
            ):
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_bytes(b"olean-bytes")

            helper_src = lean_dir / "Conjectures" / "Cuts" / "Task111111111111111111111111" / "Helper.lean"
            entry_src = lean_dir / "Conjectures" / "Cuts" / "Task111111111111111111111111.lean"
            helper_src.parent.mkdir(parents=True, exist_ok=True)
            helper_src.write_text("import Mathlib\nimport Statements\nlemma h : True := trivial\n", encoding="utf-8")
            entry_src.write_text(
                "import Mathlib\nimport Conjectures.Cuts.Task111111111111111111111111.Helper\n"
                "theorem Conjectures.Cuts.Task111111111111111111111111 : True := h\n",
                encoding="utf-8",
            )

            built = leck_preflight.build_prepared_manifest(lean_dir, "Conjectures.Cuts.Task111111111111111111111111")
            self.assertIsNotNone(built)
            assert built is not None
            manifest, olean_dirs, missing = built
            self.assertEqual(missing, [])
            self.assertEqual(len(olean_dirs), 3)
            self.assertEqual(manifest["baseline"]["modules"], ["Mathlib", "ResearchSupport.Defs", "Main", "Statements"])
            names = [m["name"] for m in manifest["modules"]]
            self.assertEqual(
                names,
                [
                    "Conjectures.Cuts.Task111111111111111111111111.Helper",
                    "Conjectures.Cuts.Task111111111111111111111111",
                ],
            )

    def test_prepared_paths_follow_package_symlinks_in_discovery_order(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            project = root / "project"
            lib = project / ".lake/build/lib/lean"
            (lib / "ResearchSupport").mkdir(parents=True)
            (lib / "ResearchSupport/Defs.olean").write_bytes(b"defs")
            (lib / "Example.olean").write_bytes(b"module")
            (project / "Example.lean").write_text("import Mathlib\n", encoding="utf-8")
            pkgs = project / ".lake/packages"
            pkgs.mkdir()
            # The target names sort in reverse order to the package aliases.
            targets = [root / "z", root / "a"]
            for alias, target in zip(("first", "second"), targets):
                (target / ".lake/build/lib/lean").mkdir(parents=True)
                try:
                    (pkgs / alias).symlink_to(target, target_is_directory=True)
                except OSError as exc:
                    self.skipTest(f"directory symlinks unavailable: {exc}")
            dirs = [lib, *(p / ".lake/build/lib/lean" for p in targets)]
            (dirs[1] / "Mathlib.olean").write_bytes(b"mathlib")
            built = leck_preflight.build_prepared_manifest(project, "Example")
            self.assertIsNotNone(built)
            assert built is not None
            manifest, olean_dirs, missing = built
            self.assertEqual(missing, [])
            self.assertEqual(olean_dirs, dirs)
            self.assertEqual(manifest["baseline"]["search_path"], list(map(str, dirs)))

    def test_run_leck_preflight_enforces_axiom_allowlist(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            lean_dir = Path(tmp) / "lean"
            lean_dir.mkdir()
            (lean_dir / "lakefile.toml").write_text('name = "demo"\n', encoding="utf-8")
            fake_leck = Path(tmp) / "leck"
            fake_worker = Path(tmp) / "leck-worker"
            fake_leck.write_bytes(b"")
            fake_worker.write_bytes(b"")

            fake_report = {
                "module_outcome": "verified",
                "matches_goal": True,
                "code": "matched",
                "axioms": ["propext", "sorryAx"],
            }
            fake_proc = subprocess.CompletedProcess(
                args=["leck"],
                returncode=0,
                stdout=json.dumps(fake_report),
                stderr="",
            )
            with (
                patch.object(leck_preflight, "ensure_leck_binary", return_value=(fake_leck, fake_worker, "0.5.3")),
                patch("subprocess.run", return_value=fake_proc),
            ):
                res = leck_preflight.run_leck_preflight(
                    lean_dir=lean_dir,
                    module="Demo.Main",
                    expected_statement="True",
                    quiet=True,
                )
            self.assertFalse(res["ok"])
            self.assertEqual(res["verdict"], "REJECTED")
            self.assertEqual(res["forbidden_axioms"], ["sorryAx"])

    def test_submit_gap_dry_run_with_leck_flag(self) -> None:
        entry = "lean/Conjectures/Cuts/Task43eedbd602c52072bc2f63c4.lean"
        src_bytes = (
            b"import Mathlib\n"
            b"theorem Conjectures.Cuts.Task43eedbd602c52072bc2f63c4 : True := trivial\n"
        )
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            lean_dir = root / "lean"
            lean_dir.mkdir()
            (lean_dir / "lakefile.toml").write_text('name = "goldbach"\n', encoding="utf-8")
            p = root / entry
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_bytes(src_bytes)

            live_resp = {"kind": "prove", "gap": {
                "id": "L-goldbach-cut-43eedbd602c52072bc2f63c4", "statement": "True",
                "module": "Conjectures.Cuts.Task43eedbd602c52072bc2f63c4", "file": entry,
            }}
            fake_leck_out = {
                "ok": True,
                "verdict": "ACCEPTED",
                "mode": "match",
                "module": "Conjectures.Cuts.Task43eedbd602c52072bc2f63c4",
                "theorem": "Conjectures.Cuts.Task43eedbd602c52072bc2f63c4",
                "module_outcome": "verified",
                "matches_goal": True,
                "axioms": ["propext"],
                "forbidden_axioms": [],
                "elapsed_s": 0.42,
            }
            buf = io.StringIO()
            with (
                patch("goldbach_cli.archive_submit.desk", return_value=live_resp),
                patch.object(leck_preflight, "run_leck_preflight", return_value=fake_leck_out) as mock_run,
                patch("sys.argv", [
                    "goldbach_cli.py",
                    "submit-gap",
                    str(root),
                    "--dry-run",
                    "--leck",
                    "--project",
                    str(lean_dir),
                    "--leck-jobs",
                    "4",
                ]),
                redirect_stdout(buf),
            ):
                entrypoint.main()
            payload = json.loads(buf.getvalue())
            self.assertEqual(payload["preflight"], "PASS")
            self.assertEqual(payload["leck"]["verdict"], "ACCEPTED")
            self.assertEqual(mock_run.call_args.kwargs["jobs"], 4)

    def test_safe_extract_archive_rejects_zip_symlinks_and_backslashes(self) -> None:
        import stat
        import zipfile

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            dest = root / "out"
            dest.mkdir()

            sym_zip = root / "sym.zip"
            with zipfile.ZipFile(sym_zip, "w") as zf:
                info = zipfile.ZipInfo("bin/leck")
                info.external_attr = (stat.S_IFLNK | 0o777) << 16
                zf.writestr(info, "/etc/passwd")
            with self.assertRaisesRegex(SystemExit, "symlink"):
                leck_preflight._safe_extract_archive(sym_zip, dest, "zip")

            bs_zip = root / "backslash.zip"
            with zipfile.ZipFile(bs_zip, "w") as zf:
                zf.writestr(r"bin\..\evil", b"x")
            with self.assertRaisesRegex(SystemExit, "unsafe zip member"):
                leck_preflight._safe_extract_archive(bs_zip, dest, "zip")

    def test_ensure_leck_binary_surfaces_locked_install_dir_error(self) -> None:
        import hashlib
        import zipfile

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cache = root / "cache"
            ver = "0.5.3"
            target = "x86_64-pc-windows-msvc"
            install_dir = cache / f"v{ver}-{target}"
            install_dir.mkdir(parents=True)

            archive_bytes = io.BytesIO()
            with zipfile.ZipFile(archive_bytes, "w") as zf:
                zf.writestr("bin/leck.exe", b"bin")
                zf.writestr("bin/leck-worker.exe", b"worker")
            raw_zip = archive_bytes.getvalue()
            sha = hashlib.sha256(raw_zip).hexdigest()

            def fake_download_file(_url, dst, timeout=300):
                dst.write_bytes(raw_zip)

            real_rmtree = leck_preflight.shutil.rmtree

            def selective_rmtree(path, *args, **kwargs):
                if Path(path) == install_dir:
                    raise PermissionError("locked")
                return real_rmtree(path, *args, **kwargs)

            with (
                patch.object(leck_preflight, "detect_host_target", return_value=(target, "zip")),
                patch.object(leck_preflight, "_exe_suffix", return_value=".exe"),
                patch.object(leck_preflight, "_download_bytes", return_value=f"{sha}  leck-v{ver}-{target}.zip\n".encode()),
                patch.object(leck_preflight, "_download_file", side_effect=fake_download_file),
                patch.object(leck_preflight.shutil, "rmtree", side_effect=selective_rmtree),
            ):
                with self.assertRaisesRegex(SystemExit, "Could not replace existing leck directory"):
                    leck_preflight.ensure_leck_binary(version=ver, force=True, cache_root=cache, quiet=True)


if __name__ == "__main__":
    unittest.main()
