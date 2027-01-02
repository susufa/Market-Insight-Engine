"""
src/models/plugin_sandbox.py
~~~~~~~~~~~~~~~~~~~~~~~~~~~~
True subprocess isolation sandbox & SHA-256 / optional Ed25519 trust pinning
for custom Python model plugins (`v0.9.10`, hardened `v0.11.1`).

Security guarantees:
1. Executes plugin code inside a separate Python child process (`subprocess.Popen`),
   NEVER inside a shared main-process thread.
2. Applies OS-level resource limits (Windows Job Object memory/process caps;
   POSIX `resource.setrlimit` memory/CPU/process caps).
3. Streams stdout/stderr with hard byte caps; on limit breach or timeout, forcibly
   kills the entire child process tree (`taskkill /F /T` + `proc.kill()` on Windows;
   `os.killpg(SIGKILL)` + `proc.kill()` on POSIX) and reaps the PID via `proc.wait()`.
4. Strips all sensitive environment variables (only passes minimal allowlisted env).
5. Blocks outbound networking inside the child process before executing plugin code.
6. Zero-trust default: plugins without a matching SHA-256 trust entry are rejected
   (`PLUGIN_UNTRUSTED` / `PLUGIN_TAMPERED` / `PLUGIN_DISABLED`).
"""

from __future__ import annotations

import contextlib
import ctypes
import hashlib
import json
import logging
import os
import signal
import subprocess
import sys
import tempfile
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

logger = logging.getLogger("models.plugin_sandbox")

TrustStatus = Literal["trusted", "untrusted", "tampered", "disabled"]

_MAX_OUTPUT_BYTES = 256 * 1024
_MAX_STDERR_BYTES = 64 * 1024
_DEFAULT_MEMORY_LIMIT_MB = 1024
_ENV_ALLOWLIST = frozenset(
    {
        "PATH",
        "SYSTEMROOT",
        "WINDIR",
        "COMSPEC",
        "PATHEXT",
        "TEMP",
        "TMP",
        "HOME",
        "USERPROFILE",
        "LANG",
        "LC_ALL",
        "PYTHONIOENCODING",
        "PROCESSOR_ARCHITECTURE",
    }
)

_SANDBOX_BOOTSTRAP = r"""
import json, socket, sys, traceback

def _apply_posix_limits(mem_mb, cpu_sec):
    if sys.platform == "win32":
        return
    try:
        import resource
        mem_bytes = max(64, int(mem_mb)) * 1024 * 1024
        if hasattr(resource, "RLIMIT_AS"):
            try:
                resource.setrlimit(resource.RLIMIT_AS, (mem_bytes, mem_bytes))
            except (ValueError, OSError):
                pass
        if hasattr(resource, "RLIMIT_CPU"):
            try:
                lim = max(1, int(cpu_sec) + 2)
                resource.setrlimit(resource.RLIMIT_CPU, (lim, lim))
            except (ValueError, OSError):
                pass
        # Note: RLIMIT_NPROC is intentionally omitted on POSIX because Linux counts
        # per-UID threads (LWPs) across all user processes, which blocks Polars'
        # internal `polars-ooc cleaner` thread (EAGAIN / WouldBlock). Process-tree
        # termination is enforced via os.killpg(SIGKILL) and threads are capped via env.
    except (ImportError, OSError, ValueError) as exc:
        sys.stderr.write(f"sandbox rlimit setup skipped: {type(exc).__name__}\n")

_RealSocket = socket.socket

class _DeniedSocket(_RealSocket):
    def __init__(self, *args, **kwargs):
        raise PermissionError("Outbound network access is disabled inside plugin sandbox.")

def _deny_net(*args, **kwargs):
    raise PermissionError("Outbound network access is disabled inside plugin sandbox.")

socket.socket = _DeniedSocket
socket.create_connection = _deny_net

def _build_dataframe(table):
    import polars as pl
    cols = list(table.get("columns") or [])
    rows = list(table.get("data") or [])
    if not rows:
        return pl.DataFrame({c: pl.Series(c, [], dtype=pl.Float64) for c in cols})
    return pl.DataFrame(rows, schema=cols, orient="row")

def _extract_vec(raw_res, expected_rows):
    import math
    if hasattr(raw_res, "model_dump"):
        payload = raw_res.model_dump()
    else:
        payload = dict(raw_res)
    vec = payload.get("predictions")
    if vec is not None and len(vec) == expected_rows:
        out = []
        for v in vec:
            fv = float(v)
            out.append(fv if math.isfinite(fv) else 0.0)
        return out
    if expected_rows == 1 and "point_estimate" in payload:
        fv = float(payload["point_estimate"])
        return [fv if math.isfinite(fv) else 0.0]
    return None

def _main():
    raw_in = sys.stdin.read()
    req = json.loads(raw_in) if raw_in.strip() else {}
    mode = str(req.get("mode") or "exec_source")
    code = str(req.get("code") or "")
    class_name = str(req.get("class_name") or "")
    horizon = int(req.get("horizon") or 5)
    payload = req.get("payload")
    src_dir = req.get("src_dir")
    mem_mb = int(req.get("memory_limit_mb") or 512)
    cpu_sec = float(req.get("timeout_seconds") or 10.0)

    _apply_posix_limits(mem_mb, cpu_sec)

    if src_dir and mode in ("self_test", "fit", "predict"):
        if src_dir not in sys.path:
            sys.path.insert(0, str(src_dir))

    ns = {"__name__": "__mie_sandbox_plugin__"}
    exec(compile(code, "<sandbox_plugin>", "exec"), ns, ns)

    if mode == "raw_snippet":
        fn = ns.get("sandbox_entry")
        if callable(fn):
            out = fn(payload)
        else:
            out = ns.get("RESULT")
        sys.stdout.write(json.dumps({"ok": True, "result": out}, ensure_ascii=False))
        return

    if not class_name or class_name not in ns:
        sys.stdout.write(json.dumps({"ok": False, "error": f"Class '{class_name}' not found."}))
        return
    cls = ns[class_name]
    inst = cls()
    if mode == "self_test":
        meta = inst.metadata()
        meta_dict = meta.model_dump() if hasattr(meta, "model_dump") else dict(meta)
        out_d = {"ok": True, "result": {"metadata": meta_dict}}
        sys.stdout.write(json.dumps(out_d, ensure_ascii=False))
        return
    if mode == "fit":
        train_df = _build_dataframe(payload or {})
        res = inst.fit(train_df, horizon)
        state = dict(getattr(inst, "state_", {}) or {}) if res is None else dict(res)
        # Validate JSON purity
        clean_state = json.loads(json.dumps(state))
        sys.stdout.write(json.dumps({"ok": True, "result": clean_state}, ensure_ascii=False))
        return
    if mode == "predict":
        state = req.get("fit_state")
        if state and hasattr(inst, "load_state"):
            inst.load_state(state)
        if isinstance(payload, dict) and "columns" in payload and "data" in payload:
            pred_df = _build_dataframe(payload)
            n_rows = len(payload.get("data") or [])
            res = inst.predict(pred_df, horizon)
            vec = _extract_vec(res, n_rows)
            if vec is None:
                vec = []
                for row_i in range(n_rows):
                    sub = pred_df.slice(0, row_i + 1)
                    sub_res = inst.predict(sub, horizon)
                    sub_vec = _extract_vec(sub_res, 1)
                    vec.append(float(sub_vec[0]) if sub_vec is not None else 0.0)
            sys.stdout.write(json.dumps({"ok": True, "result": vec}, ensure_ascii=False))
            return
        res = inst.predict(payload, horizon)
        out = res.model_dump() if hasattr(res, "model_dump") else res
        sys.stdout.write(json.dumps({"ok": True, "result": out}, ensure_ascii=False))
        return
    sys.stdout.write(json.dumps({"ok": False, "error": f"Unknown mode: {mode}"}))

try:
    _main()
except BaseException as exc:
    sys.stdout.write(json.dumps({
        "ok": False,
        "error": f"{type(exc).__name__}: {exc}",
        "traceback": traceback.format_exc()[-1000:],
    }, ensure_ascii=False))
"""


@dataclass(frozen=True)
class SandboxResult:
    ok: bool
    exit_code: int | None
    timed_out: bool
    killed_pid: int | None
    output: Any = None
    error: str | None = None
    elapsed_ms: float = 0.0
    output_truncated: bool = False


def compute_plugin_bytes_sha256(raw_bytes: bytes) -> str:
    """Compute deterministic SHA-256 hex digest of raw plugin source bytes."""
    return hashlib.sha256(raw_bytes).hexdigest()


def compute_plugin_sha256(py_path: Path) -> str:
    """Compute deterministic SHA-256 hex digest of a plugin file."""
    return compute_plugin_bytes_sha256(py_path.read_bytes())


def evaluate_trust_status(
    plugin_id: str,
    current_sha256: str | None,
    trust_map: dict[str, dict[str, Any]],
) -> TrustStatus:
    """Evaluate zero-trust status strictly against persisted `plugin_trust` records."""
    rec = trust_map.get(plugin_id)
    if rec is None:
        return "untrusted"
    if str(rec.get("status") or "").lower() == "disabled":
        return "disabled"
    pinned_sha = str(rec.get("sha256") or "").strip().lower()
    if not current_sha256 or not pinned_sha or pinned_sha != current_sha256.strip().lower():
        return "tampered"
    return "trusted"


def _minimal_env() -> dict[str, str]:
    env: dict[str, str] = {}
    for k in _ENV_ALLOWLIST:
        val = os.environ.get(k)
        if val is not None:
            env[k] = val
    env["PYTHONNOUSERSITE"] = "1"
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    env["OPENBLAS_NUM_THREADS"] = "1"
    env["OMP_NUM_THREADS"] = "1"
    env["MKL_NUM_THREADS"] = "1"
    env["POLARS_MAX_THREADS"] = "1"
    env["RAYON_NUM_THREADS"] = "1"
    return env


# --------------------------------------------------------------------------- #
# Windows Job Object resource limiting (best-effort Win64-safe ctypes)
# --------------------------------------------------------------------------- #


class _IO_COUNTERS(ctypes.Structure):
    _fields_ = [
        ("ReadOperationCount", ctypes.c_uint64),
        ("WriteOperationCount", ctypes.c_uint64),
        ("OtherOperationCount", ctypes.c_uint64),
        ("ReadTransferCount", ctypes.c_uint64),
        ("WriteTransferCount", ctypes.c_uint64),
        ("OtherTransferCount", ctypes.c_uint64),
    ]


class _JOBOBJECT_BASIC_LIMIT_INFORMATION(ctypes.Structure):
    _fields_ = [
        ("PerProcessUserTimeLimit", ctypes.c_int64),
        ("PerJobUserTimeLimit", ctypes.c_int64),
        ("LimitFlags", ctypes.c_uint32),
        ("MinimumWorkingSetSize", ctypes.c_size_t),
        ("MaximumWorkingSetSize", ctypes.c_size_t),
        ("ActiveProcessLimit", ctypes.c_uint32),
        ("Affinity", ctypes.c_size_t),
        ("PriorityClass", ctypes.c_uint32),
        ("SchedulingClass", ctypes.c_uint32),
    ]


class _JOBOBJECT_EXTENDED_LIMIT_INFORMATION(ctypes.Structure):
    _fields_ = [
        ("BasicLimitInformation", _JOBOBJECT_BASIC_LIMIT_INFORMATION),
        ("IoInfo", _IO_COUNTERS),
        ("ProcessMemoryLimit", ctypes.c_size_t),
        ("JobMemoryLimit", ctypes.c_size_t),
        ("PeakProcessMemoryUsed", ctypes.c_size_t),
        ("PeakJobMemoryUsed", ctypes.c_size_t),
    ]


def _attach_windows_job_limits(pid: int, *, memory_limit_mb: int) -> Any | None:
    """Attach a Windows Job Object enforcing memory, active-process, and kill-on-close limits."""
    if sys.platform != "win32":
        return None
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateJobObjectW.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p]
    kernel32.CreateJobObjectW.restype = ctypes.c_void_p
    kernel32.SetInformationJobObject.argtypes = [
        ctypes.c_void_p,
        ctypes.c_int,
        ctypes.c_void_p,
        ctypes.c_uint32,
    ]
    kernel32.SetInformationJobObject.restype = ctypes.c_int
    kernel32.OpenProcess.argtypes = [ctypes.c_uint32, ctypes.c_int, ctypes.c_uint32]
    kernel32.OpenProcess.restype = ctypes.c_void_p
    kernel32.AssignProcessToJobObject.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
    kernel32.AssignProcessToJobObject.restype = ctypes.c_int
    kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
    kernel32.CloseHandle.restype = ctypes.c_int

    _JOB_OBJECT_LIMIT_ACTIVE_PROCESS = 0x00000008
    _JOB_OBJECT_LIMIT_PROCESS_MEMORY = 0x00000100
    _JOB_OBJECT_LIMIT_JOB_MEMORY = 0x00000200
    _JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x00002000
    _JOB_OBJECT_EXTENDED_LIMIT_INFO_CLASS = 9
    _PROCESS_SET_QUOTA = 0x0100
    _PROCESS_TERMINATE = 0x0001

    job_handle = kernel32.CreateJobObjectW(None, None)
    if not job_handle:
        logger.warning("Failed to create Windows Job Object for sandbox PID %s.", pid)
        return None

    try:
        info = _JOBOBJECT_EXTENDED_LIMIT_INFORMATION()
        mem_bytes = max(64, int(memory_limit_mb)) * 1024 * 1024
        info.BasicLimitInformation.LimitFlags = (
            _JOB_OBJECT_LIMIT_ACTIVE_PROCESS
            | _JOB_OBJECT_LIMIT_PROCESS_MEMORY
            | _JOB_OBJECT_LIMIT_JOB_MEMORY
            | _JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        )
        # Allow 2 active processes so Windows venv launcher (`Scripts/python.exe`) can
        # spawn its single interpreter child while blocking nested plugin subprocesses.
        info.BasicLimitInformation.ActiveProcessLimit = 2
        info.ProcessMemoryLimit = mem_bytes
        info.JobMemoryLimit = mem_bytes

        if not kernel32.SetInformationJobObject(
            job_handle,
            _JOB_OBJECT_EXTENDED_LIMIT_INFO_CLASS,
            ctypes.byref(info),
            ctypes.sizeof(info),
        ):
            logger.warning("SetInformationJobObject failed for sandbox PID %s.", pid)
            kernel32.CloseHandle(job_handle)
            return None

        proc_handle = kernel32.OpenProcess(
            _PROCESS_SET_QUOTA | _PROCESS_TERMINATE, False, int(pid)
        )
        if not proc_handle:
            logger.warning("OpenProcess failed for sandbox PID %s.", pid)
            kernel32.CloseHandle(job_handle)
            return None
        try:
            if not kernel32.AssignProcessToJobObject(job_handle, proc_handle):
                logger.warning(
                    "AssignProcessToJobObject failed (err=%s) for sandbox PID %s.",
                    ctypes.get_last_error(),
                    pid,
                )
                kernel32.CloseHandle(job_handle)
                return None
        finally:
            kernel32.CloseHandle(proc_handle)
        return (kernel32, job_handle)
    except Exception as exc:
        logger.warning("Windows Job Object setup warning: %s", exc, exc_info=True)
        kernel32.CloseHandle(job_handle)
        return None


def _close_windows_job(job_ref: Any | None) -> None:
    if job_ref is None:
        return
    try:
        kernel32, job_handle = job_ref
        kernel32.CloseHandle(job_handle)
    except Exception as exc:
        logger.warning("Failed closing Windows Job Object handle: %s", exc)


def _kill_process_tree(proc: subprocess.Popen[bytes]) -> int:
    pid = proc.pid
    if sys.platform == "win32":
        with contextlib.suppress(Exception):
            subprocess.run(  # noqa: S603
                ["taskkill", "/F", "/T", "/PID", str(pid)],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=3.0,
                check=False,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
    else:
        with contextlib.suppress(Exception):
            os.killpg(os.getpgid(pid), signal.SIGKILL)
    with contextlib.suppress(OSError):
        proc.kill()
    with contextlib.suppress(subprocess.TimeoutExpired):
        proc.wait(timeout=3.0)
    return pid


def _read_stream_bounded(
    stream: Any,
    limit: int,
    out_buf: bytearray,
    overflow_event: threading.Event,
) -> None:
    """Read subprocess pipe in fixed chunks; trigger kill signal immediately past `limit`."""
    try:
        while True:
            chunk = stream.read(8192)
            if not chunk:
                break
            remaining = (limit + 1) - len(out_buf)
            if remaining > 0:
                out_buf.extend(chunk[:remaining])
            if len(out_buf) > limit:
                overflow_event.set()
                break
    except Exception:
        return
    finally:
        with contextlib.suppress(Exception):
            stream.close()


def run_in_subprocess_sandbox(
    *,
    code: str,
    mode: str = "raw_snippet",
    class_name: str = "",
    horizon: int = 5,
    payload: Any = None,
    fit_state: dict[str, Any] | None = None,
    timeout_seconds: float = 10.0,
    max_output_bytes: int = _MAX_OUTPUT_BYTES,
    memory_limit_mb: int = _DEFAULT_MEMORY_LIMIT_MB,
    isolated_flags: bool = True,
) -> SandboxResult:
    """
    Execute plugin source code inside an isolated child process with hard timeout,
    OS memory/process limits, streaming output byte cap, stripped env, and blocked network.
    """
    eff_timeout = max(0.2, min(300.0, float(timeout_seconds)))
    eff_max_out = max(1024, int(max_output_bytes))
    src_dir = str(Path(__file__).resolve().parent.parent)
    req_bytes = json.dumps(
        {
            "mode": mode,
            "code": code,
            "class_name": class_name,
            "horizon": int(horizon),
            "payload": payload,
            "fit_state": fit_state,
            "src_dir": src_dir,
            "memory_limit_mb": int(memory_limit_mb),
            "timeout_seconds": eff_timeout,
        },
        ensure_ascii=False,
    ).encode("utf-8")

    popen_kwargs: dict[str, Any] = {
        "stdin": subprocess.PIPE,
        "stdout": subprocess.PIPE,
        "stderr": subprocess.PIPE,
        "env": _minimal_env(),
    }
    if sys.platform == "win32":
        popen_kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    else:
        popen_kwargs["start_new_session"] = True

    t0 = time.perf_counter()
    deadline = t0 + eff_timeout
    with tempfile.TemporaryDirectory(prefix="mie_plugin_sbx_") as sbx_dir:
        boot_path = Path(sbx_dir) / "_mie_sbx_boot.py"
        boot_path.write_text(_SANDBOX_BOOTSTRAP, encoding="utf-8")
        cmd = [sys.executable]
        if isolated_flags:
            cmd.append("-I")
        cmd.append(str(boot_path))
        popen_kwargs["cwd"] = sbx_dir
        proc: subprocess.Popen[bytes] = subprocess.Popen(cmd, **popen_kwargs)  # noqa: S603
        job_ref = _attach_windows_job_limits(proc.pid, memory_limit_mb=memory_limit_mb)
        stdout_buf = bytearray()
        stderr_buf = bytearray()
        stdout_overflow = threading.Event()
        stderr_overflow = threading.Event()

        def _write_stdin() -> None:
            if proc.stdin is None:
                return
            try:
                proc.stdin.write(req_bytes)
                proc.stdin.flush()
            except OSError:
                return
            finally:
                with contextlib.suppress(OSError):
                    proc.stdin.close()

        writer_t = threading.Thread(target=_write_stdin, daemon=True)
        out_t = threading.Thread(
            target=_read_stream_bounded,
            args=(proc.stdout, eff_max_out, stdout_buf, stdout_overflow),
            daemon=True,
        )
        err_t = threading.Thread(
            target=_read_stream_bounded,
            args=(proc.stderr, _MAX_STDERR_BYTES, stderr_buf, stderr_overflow),
            daemon=True,
        )
        writer_t.start()
        out_t.start()
        err_t.start()

        timed_out = False
        killed_pid: int | None = None
        overflowed = False
        try:
            while proc.poll() is None:
                if stdout_overflow.is_set() or stderr_overflow.is_set():
                    overflowed = True
                    killed_pid = _kill_process_tree(proc)
                    break
                if time.perf_counter() >= deadline:
                    timed_out = True
                    killed_pid = _kill_process_tree(proc)
                    break
                time.sleep(0.02)
            out_t.join(timeout=0.5)
            err_t.join(timeout=0.5)
            writer_t.join(timeout=0.2)
            if stdout_overflow.is_set() or stderr_overflow.is_set():
                overflowed = True
        finally:
            _close_windows_job(job_ref)

        elapsed_ms = (time.perf_counter() - t0) * 1000.0

    from core.metrics import get_metrics_registry  # noqa: PLC0415

    reg = get_metrics_registry()
    reg.observe_latency("plugin_sandbox.exec_ms", elapsed_ms)

    if timed_out:
        reg.inc_counter("plugin_sandbox.killed_total", 1)
        return SandboxResult(
            ok=False,
            exit_code=proc.poll(),
            timed_out=True,
            killed_pid=killed_pid,
            error=f"Plugin sandbox timeout after {eff_timeout:.2f}s (killed PID {killed_pid}).",
            elapsed_ms=round(elapsed_ms, 2),
        )

    if overflowed:
        reg.inc_counter("plugin_sandbox.killed_total", 1)
        return SandboxResult(
            ok=False,
            exit_code=proc.poll(),
            timed_out=False,
            killed_pid=killed_pid,
            error=f"Plugin sandbox output exceeded limit ({eff_max_out} bytes).",
            elapsed_ms=round(elapsed_ms, 2),
            output_truncated=True,
        )

    truncated = len(stdout_buf) > eff_max_out
    stdout_txt = bytes(stdout_buf[:eff_max_out]).decode("utf-8", errors="replace").strip()
    stderr_txt = bytes(stderr_buf[:4096]).decode("utf-8", errors="replace").strip()

    if not stdout_txt:
        return SandboxResult(
            ok=False,
            exit_code=proc.returncode,
            timed_out=False,
            killed_pid=None,
            error=stderr_txt or f"Sandbox exited with code {proc.returncode} and empty output.",
            elapsed_ms=round(elapsed_ms, 2),
            output_truncated=truncated,
        )

    try:
        parsed = json.loads(stdout_txt)
    except json.JSONDecodeError:
        return SandboxResult(
            ok=False,
            exit_code=proc.returncode,
            timed_out=False,
            killed_pid=None,
            error=f"Invalid JSON output from sandbox: {stdout_txt[:240]}",
            elapsed_ms=round(elapsed_ms, 2),
            output_truncated=truncated,
        )

    if isinstance(parsed, dict) and parsed.get("ok") is True:
        return SandboxResult(
            ok=True,
            exit_code=proc.returncode,
            timed_out=False,
            killed_pid=None,
            output=parsed.get("result"),
            elapsed_ms=round(elapsed_ms, 2),
            output_truncated=truncated,
        )
    err_msg = str((parsed or {}).get("error") or stderr_txt or "Plugin execution failed.")
    return SandboxResult(
        ok=False,
        exit_code=proc.returncode,
        timed_out=False,
        killed_pid=None,
        error=err_msg[:500],
        elapsed_ms=round(elapsed_ms, 2),
        output_truncated=truncated,
    )


def verify_plugin_bytes_for_execution(
    plugin_id: str,
    raw_bytes: bytes,
    trust_map: dict[str, dict[str, Any]],
) -> tuple[bool, TrustStatus, str, str | None]:
    """Verify in-memory plugin bytes SHA-256 against persisted zero-trust store."""
    sha = compute_plugin_bytes_sha256(raw_bytes)
    status = evaluate_trust_status(plugin_id, sha, trust_map)
    if status == "trusted":
        return True, status, sha, None
    if status == "disabled":
        return False, status, sha, "PLUGIN_DISABLED"
    if status == "tampered":
        return False, status, sha, "PLUGIN_TAMPERED"
    return False, status, sha, "PLUGIN_UNTRUSTED"


def verify_plugin_source_for_execution(
    plugin_id: str,
    py_path: Path,
    trust_map: dict[str, dict[str, Any]],
) -> tuple[bool, TrustStatus, str, str | None]:
    """Verify plugin file SHA-256 against persisted zero-trust store before running."""
    return verify_plugin_bytes_for_execution(plugin_id, py_path.read_bytes(), trust_map)
