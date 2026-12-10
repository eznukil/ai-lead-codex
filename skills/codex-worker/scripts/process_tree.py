"""Own a command and its descendants for one monitored run.

Windows starts the command suspended, assigns a kill-on-close Job Object, then
resumes its initial thread. No command code can spawn outside that job first.
Unix uses a new session/process group. Only the Python standard library is used.
"""

import os
import signal
import subprocess
from contextlib import contextmanager


if os.name == "nt":
    import ctypes
    from ctypes import wintypes

    _kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

    class _BasicLimits(ctypes.Structure):
        _fields_ = [
            ("PerProcessUserTimeLimit", ctypes.c_longlong),
            ("PerJobUserTimeLimit", ctypes.c_longlong),
            ("LimitFlags", wintypes.DWORD),
            ("MinimumWorkingSetSize", ctypes.c_size_t),
            ("MaximumWorkingSetSize", ctypes.c_size_t),
            ("ActiveProcessLimit", wintypes.DWORD),
            ("Affinity", ctypes.c_size_t),
            ("PriorityClass", wintypes.DWORD),
            ("SchedulingClass", wintypes.DWORD),
        ]

    class _IoCounters(ctypes.Structure):
        _fields_ = [(name, ctypes.c_ulonglong) for name in (
            "ReadOperationCount", "WriteOperationCount", "OtherOperationCount",
            "ReadTransferCount", "WriteTransferCount", "OtherTransferCount",
        )]

    class _ExtendedLimits(ctypes.Structure):
        _fields_ = [
            ("BasicLimitInformation", _BasicLimits),
            ("IoInfo", _IoCounters),
            ("ProcessMemoryLimit", ctypes.c_size_t),
            ("JobMemoryLimit", ctypes.c_size_t),
            ("PeakProcessMemoryUsed", ctypes.c_size_t),
            ("PeakJobMemoryUsed", ctypes.c_size_t),
        ]

    class _ThreadEntry(ctypes.Structure):
        _fields_ = [
            ("dwSize", wintypes.DWORD), ("cntUsage", wintypes.DWORD),
            ("th32ThreadID", wintypes.DWORD), ("th32OwnerProcessID", wintypes.DWORD),
            ("tpBasePri", wintypes.LONG), ("tpDeltaPri", wintypes.LONG),
            ("dwFlags", wintypes.DWORD),
        ]

    def _api(name, restype, *argtypes):
        function = getattr(_kernel32, name)
        function.restype = restype
        function.argtypes = argtypes
        return function

    _create_job = _api("CreateJobObjectW", wintypes.HANDLE, ctypes.c_void_p, wintypes.LPCWSTR)
    _set_job = _api("SetInformationJobObject", wintypes.BOOL, wintypes.HANDLE,
                    ctypes.c_int, ctypes.c_void_p, wintypes.DWORD)
    _assign_job = _api("AssignProcessToJobObject", wintypes.BOOL, wintypes.HANDLE, wintypes.HANDLE)
    _terminate_job = _api("TerminateJobObject", wintypes.BOOL, wintypes.HANDLE, wintypes.UINT)
    _close_handle = _api("CloseHandle", wintypes.BOOL, wintypes.HANDLE)
    _snapshot = _api("CreateToolhelp32Snapshot", wintypes.HANDLE, wintypes.DWORD, wintypes.DWORD)
    _thread_first = _api("Thread32First", wintypes.BOOL, wintypes.HANDLE, ctypes.POINTER(_ThreadEntry))
    _thread_next = _api("Thread32Next", wintypes.BOOL, wintypes.HANDLE, ctypes.POINTER(_ThreadEntry))
    _open_thread = _api("OpenThread", wintypes.HANDLE, wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
    _resume_thread = _api("ResumeThread", wintypes.DWORD, wintypes.HANDLE)

    def _resume_initial_thread(pid):
        # Popen closes CreateProcess's thread handle; Toolhelp obtains it again.
        snapshot = _snapshot(0x00000004, 0)  # TH32CS_SNAPTHREAD
        if snapshot == ctypes.c_void_p(-1).value:
            raise ctypes.WinError(ctypes.get_last_error())
        try:
            entry = _ThreadEntry()
            entry.dwSize = ctypes.sizeof(entry)
            present = _thread_first(snapshot, ctypes.byref(entry))
            while present:
                if entry.th32OwnerProcessID == pid:
                    thread = _open_thread(0x0002, False, entry.th32ThreadID)  # THREAD_SUSPEND_RESUME
                    if not thread:
                        raise ctypes.WinError(ctypes.get_last_error())
                    try:
                        if _resume_thread(thread) == 0xFFFFFFFF:
                            raise ctypes.WinError(ctypes.get_last_error())
                        return
                    finally:
                        _close_handle(thread)
                present = _thread_next(snapshot, ctypes.byref(entry))
            error = ctypes.get_last_error()
            if error != 18:  # ERROR_NO_MORE_FILES
                raise ctypes.WinError(error)
            raise OSError(f"No initial thread found for suspended process {pid}")
        finally:
            _close_handle(snapshot)

    class _WindowsJob:
        def __init__(self):
            self.handle = _create_job(None, None)
            if not self.handle:
                raise ctypes.WinError(ctypes.get_last_error())
            limits = _ExtendedLimits()
            limits.BasicLimitInformation.LimitFlags = 0x00002000  # KILL_ON_JOB_CLOSE
            if not _set_job(self.handle, 9, ctypes.byref(limits), ctypes.sizeof(limits)):
                error = ctypes.WinError(ctypes.get_last_error())
                self.close()
                raise error

        def assign(self, proc):
            if not _assign_job(self.handle, int(proc._handle)):
                raise ctypes.WinError(ctypes.get_last_error())

        def terminate(self):
            if not _terminate_job(self.handle, 1):
                raise ctypes.WinError(ctypes.get_last_error())

        def close(self):
            if self.handle:
                _close_handle(self.handle)
                self.handle = None


def terminate(proc):
    """Terminate a process tree created by managed_process, then reap its root."""
    if os.name == "nt":
        proc._worker_job.terminate()
        proc.wait()
        return
    try:
        os.killpg(proc.pid, signal.SIGTERM)
    except ProcessLookupError:
        pass
    try:
        proc.wait(timeout=10)
    except subprocess.TimeoutExpired:
        pass
    finally:
        # The root may already have exited while descendants remain in its group.
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        proc.wait()


@contextmanager
def managed_process(argv, **kwargs):
    """Yield Popen; clean up the entire tree on success, failure, or interruption.

    The caller owns any PIPE streams, just as with Popen. This context owns the
    process lifecycle and Windows job handle, and always waits for the root.
    """
    if os.name != "nt":
        kwargs["start_new_session"] = True
        proc = subprocess.Popen(argv, **kwargs)
        try:
            yield proc
        finally:
            terminate(proc)
        return

    job = _WindowsJob()
    proc = None
    try:
        kwargs.pop("start_new_session", None)
        kwargs["creationflags"] = kwargs.get("creationflags", 0) | 0x00000004 | subprocess.CREATE_NO_WINDOW
        proc = subprocess.Popen(argv, **kwargs)
        proc._worker_job = job
        try:
            job.assign(proc)
            _resume_initial_thread(proc.pid)
        except BaseException:
            # Assignment can fail under an incompatible enclosing host job. Never
            # resume an unmanaged command or leave a suspended process behind.
            proc.kill()
            proc.wait()
            for stream in (proc.stdin, proc.stdout, proc.stderr):
                if stream is not None:
                    stream.close()
            raise
        yield proc
    finally:
        # Close even when the root already exited, to stop remaining descendants.
        job.close()
        if proc is not None:
            proc.wait()
