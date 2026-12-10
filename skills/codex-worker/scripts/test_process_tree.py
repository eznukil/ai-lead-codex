"""Process-tree lifecycle tests using real local Python child processes."""

import os
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import process_tree as pt


class ProcessTreeTests(unittest.TestCase):
    def launch(self, source):
        return pt.managed_process(
            [sys.executable, "-c", source], stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
        )

    def test_success_preserves_exit_code_and_output(self):
        with self.launch("print('ready')") as proc:
            out, err = proc.communicate(timeout=5)
        self.assertEqual((out.strip(), err, proc.returncode), ("ready", "", 0))

    def test_timeout_reaps_root(self):
        with self.launch("import time; time.sleep(60)") as proc:
            with self.assertRaises(subprocess.TimeoutExpired):
                proc.wait(timeout=0.1)
        proc.stdout.close()
        proc.stderr.close()
        self.assertIsNotNone(proc.returncode)

    def test_interrupt_reaps_root(self):
        with self.assertRaises(KeyboardInterrupt):
            with self.launch("import time; time.sleep(60)") as proc:
                raise KeyboardInterrupt
        proc.stdout.close()
        proc.stderr.close()
        self.assertIsNotNone(proc.returncode)

    def test_missing_executable_raises(self):
        with self.assertRaises(OSError):
            with pt.managed_process(["missing-codex-test-executable-497315"]):
                self.fail("missing executable started")


@unittest.skipUnless(os.name == "nt", "Windows Job Object behavior")
class WindowsJobTests(unittest.TestCase):
    launch = ProcessTreeTests.launch

    def child_handle(self, pid):
        import ctypes
        from ctypes import wintypes
        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        kernel.OpenProcess.restype = wintypes.HANDLE
        kernel.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
        kernel.WaitForSingleObject.restype = wintypes.DWORD
        kernel.CloseHandle.argtypes = [wintypes.HANDLE]
        kernel.CloseHandle.restype = wintypes.BOOL
        handle = kernel.OpenProcess(0x00100000, False, pid)  # SYNCHRONIZE
        self.assertTrue(handle, f"cannot open child {pid}")
        self.addCleanup(kernel.CloseHandle, handle)
        return kernel, handle

    def child_source(self, exit_parent=False):
        return (
            "import subprocess,sys,time; "
            "child=subprocess.Popen([sys.executable,'-c','import time; time.sleep(60)'],"
            "stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL); "
            "print(child.pid,flush=True); "
            + ("sys.exit(0)" if exit_parent else "time.sleep(60)")
        )

    def test_timeout_cleans_descendants(self):
        with self.launch(self.child_source()) as proc:
            kernel, child = self.child_handle(int(proc.stdout.readline()))
            with self.assertRaises(subprocess.TimeoutExpired):
                proc.wait(timeout=0.1)
        proc.stdout.close()
        proc.stderr.close()
        self.assertEqual(kernel.WaitForSingleObject(child, 5000), 0)

    def test_interrupt_cleans_descendants(self):
        with self.assertRaises(KeyboardInterrupt):
            with self.launch(self.child_source()) as proc:
                kernel, child = self.child_handle(int(proc.stdout.readline()))
                raise KeyboardInterrupt
        proc.stdout.close()
        proc.stderr.close()
        self.assertEqual(kernel.WaitForSingleObject(child, 5000), 0)

    def test_success_cleans_descendants_after_root_exits(self):
        with self.launch(self.child_source(exit_parent=True)) as proc:
            kernel, child = self.child_handle(int(proc.stdout.readline()))
            self.assertEqual(proc.wait(timeout=5), 0)
            self.assertEqual(kernel.WaitForSingleObject(child, 0), 258)  # WAIT_TIMEOUT: still alive
        proc.stdout.close()
        proc.stderr.close()
        self.assertEqual(kernel.WaitForSingleObject(child, 5000), 0)
        self.assertEqual(proc.returncode, 0)

    def test_assignment_failure_never_runs_command(self):
        with tempfile.TemporaryDirectory() as directory:
            marker = Path(directory) / "executed.txt"
            source = f"from pathlib import Path; Path({str(marker)!r}).write_text('ran')"
            processes = []

            def refuse_assignment(job, proc):
                processes.append(proc)
                raise OSError("job refused")

            with mock.patch.object(pt._WindowsJob, "assign", autospec=True, side_effect=refuse_assignment):
                with self.assertRaisesRegex(OSError, "job refused"):
                    with self.launch(source):
                        self.fail("unassigned command ran")
            self.assertFalse(marker.exists())
            self.assertIsNotNone(processes[0].returncode)
            self.assertTrue(processes[0].stdout.closed)
            self.assertTrue(processes[0].stderr.closed)

    def test_monitor_timeouts_clean_descendants_and_release_logs(self):
        import codex_review as cr

        source = (
            "import json,subprocess,sys,time; "
            "child=subprocess.Popen([sys.executable,'-c','import time; time.sleep(60)'],"
            "stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL); "
            "print(json.dumps({'type':'item.started','item':{'type':'command_execution',"
            "'child_pid':child.pid}}),flush=True); time.sleep(60)"
        )
        for timeout, idle_timeout, expected in ((1, 0, "timeout"), (0, 1, "idle_timeout")):
            with self.subTest(reason=expected), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                observed = []
                original_poll = cr.TurnActivity.poll

                def track_child(activity):
                    if not observed:
                        for line in (root / "events.jsonl").read_bytes().splitlines():
                            event = json.loads(line)
                            pid = event.get("item", {}).get("child_pid")
                            if pid:
                                observed.append(self.child_handle(pid))
                    return original_poll(activity)

                with mock.patch.object(cr.TurnActivity, "poll", autospec=True, side_effect=track_child):
                    result = cr.run_monitored(
                        [sys.executable, "-c", source], root, b"task", root,
                        timeout=timeout, idle_timeout=idle_timeout, ephemeral=True,
                    )
                self.assertEqual(result.reason, expected)
                self.assertIsNotNone(result.returncode)
                self.assertEqual(len(observed), 1)
                kernel, child = observed[0]
                self.assertEqual(kernel.WaitForSingleObject(child, 5000), 0)
                # Windows disallows renaming these logs while their writer handles remain open.
                (root / "events.jsonl").rename(root / "events.closed.jsonl")
                (root / "stderr.log").rename(root / "stderr.closed.log")


if __name__ == "__main__":
    unittest.main()
