"""Bounded pipe handling for a single isolated CLI invocation."""
import logging
import os
import signal
import subprocess
import time
from threading import Event, Thread
from types import SimpleNamespace

import psutil

from vacancy_pipeline.ai.process import Result, identify


def launch_options(platform=os.name):
    if platform == "nt":
        return {"creationflags": getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 512)}
    return {"start_new_session": True}


def launch(argv, **options):
    child = subprocess.Popen(argv, **launch_options(), **options)
    child.owner_stamp = identify(child.pid).detail
    return child


def terminate(process, *, grace=.25, windows=None, group_signal=True):
    """Only for a child launched here. Never signal a PID from a file or a port."""
    windows = os.name == "nt" if windows is None else windows
    if process.poll() is not None:
        return Result("success", "already_exited")
    issues = []
    children = []
    stamp = getattr(process, "owner_stamp", None)
    state = identify(process.pid, stamp).status if stamp else "unknown"
    if state in ("gone", "reused"):
        return Result("partial_success", state)
    if state == "match":
        try:
            parent = psutil.Process(process.pid)
            if repr(parent.create_time()) != stamp:
                return Result("partial_success", "reused")
            children = parent.children(recursive=True)
        except (psutil.Error, OSError) as exc:
            issues.append(type(exc).__name__)
    else:
        issues.append(state)

    group = False
    try:
        if windows:
            if state == "match":
                process.send_signal(getattr(signal, "CTRL_BREAK_EVENT", 1))
            else:
                process.terminate()  # Windows Popen uses its retained handle.
        elif group_signal and os.getpgid(process.pid) == process.pid:
            os.killpg(process.pid, signal.SIGTERM)
            group = True
        else:
            process.terminate()
    except ProcessLookupError:
        pass
    except OSError as exc:
        issues.append(type(exc).__name__)
        try:
            process.terminate()
        except OSError as fallback:
            issues.append(type(fallback).__name__)
    try:
        if group:
            # Keep the leader unreaped throughout grace so its PGID cannot be reused.
            time.sleep(grace)
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            except OSError as exc:
                issues.append(type(exc).__name__)
                process.kill()
        else:
            process.wait(timeout=grace)
    except subprocess.TimeoutExpired:
        try:
            if not windows and os.getpgid(process.pid) == process.pid:
                os.killpg(process.pid, signal.SIGKILL)
            else:
                process.kill()
        except OSError as exc:
            issues.append(type(exc).__name__)
            try:
                process.kill()
            except OSError as final:
                issues.append(type(final).__name__)
    except OSError as exc:
        issues.append(type(exc).__name__)

    # The group leader may have exited. Only address descendants observed before TERM.
    for child in reversed(children):
        try:
            if child.is_running():
                child.kill()
        except psutil.NoSuchProcess:
            pass
        except (psutil.Error, OSError) as exc:
            issues.append(type(exc).__name__)
    try:
        process.wait(timeout=.5)
    except (OSError, subprocess.TimeoutExpired) as exc:
        issues.append(type(exc).__name__)
    if children:
        try:
            _, alive = psutil.wait_procs(children, timeout=.25)
            if alive:
                issues.append("descendants_pending")
        except (psutil.Error, OSError) as exc:
            issues.append(type(exc).__name__)
    denied = any(name in issues for name in ("PermissionError", "AccessDenied", "permission_denied"))
    status = "permission_denied" if denied else "timeout" if process.returncode is None else (
        "partial_success" if issues else "success")
    result = Result(status, ",".join(issues))
    process.stop_result = result
    if status != "success":
        logging.getLogger(__name__).warning("process_stop pid=%s status=%s detail=%s", process.pid, status, result.detail)
    return result


def run_helper(argv, *, timeout, **options):
    """Bounded no-output utility, e.g. Office conversion."""
    child = launch(argv, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                   stderr=subprocess.DEVNULL, **options)
    try:
        child.wait(timeout=timeout)
        return child
    except BaseException:
        terminate(child)
        raise


def capture_helper(argv, *, timeout, payload=b"", **options):
    started = time.monotonic()
    child = launch(argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                   bufsize=0, **options)
    request = SimpleNamespace(stop=Event(), timeout=timeout, max_output_bytes=2**20)
    out, err, problem = communicate(child, request, started, payload=payload)
    if problem == "timeout":
        raise subprocess.TimeoutExpired(argv, timeout)
    if problem:
        raise OSError(problem)
    return subprocess.CompletedProcess(argv, child.returncode, out.decode("utf-8", "replace"),
                                       err.decode("utf-8", "replace"))


def communicate(process, request, started, *, payload=None):
    stdout, stderr = bytearray(), bytearray()
    overflow, failed = Event(), Event()
    deadline = started + request.timeout
    if payload is None:
        payload = request.text.encode()

    def drain(stream, target, limit):
        with stream:
            try:
                while chunk := stream.read(65536):
                    room = limit - len(target)
                    target.extend(chunk[:room])
                    if len(chunk) > room:
                        overflow.set()
                        return
            except OSError:
                failed.set()

    def feed():
        with process.stdin as stream:
            data = memoryview(payload)
            try:
                while data:
                    data = data[stream.write(data):]
            except BrokenPipeError:
                pass
            except OSError:
                failed.set()

    # JSONL includes escaping, tool events and usage in addition to the answer.
    wire_limit = 2**20 + 6 * (request.max_output_bytes or 2**20)
    workers = [Thread(target=drain, args=(process.stdout, stdout, wire_limit), daemon=True),
               Thread(target=drain, args=(process.stderr, stderr, 2**20), daemon=True),
               Thread(target=feed, daemon=True)]
    problem = None
    try:
        for worker in workers:
            worker.start()
        while True:
            if request.stop.is_set():
                problem = "interrupted"
            elif overflow.is_set():
                problem = "output_limit"
            elif failed.is_set():
                problem = "transport"
            elif time.monotonic() >= deadline:
                problem = "timeout"
            elif not any(w.is_alive() for w in workers) and process.poll() is not None:
                break
            if problem:
                terminate(process)
                break
            request.stop.wait(.01)
    except BaseException:
        terminate(process)
        raise
    finally:
        for worker in workers:
            if worker.ident is not None:
                worker.join(timeout=.15)
    if not problem and (overflow.is_set() or failed.is_set()):
        problem = "output_limit" if overflow.is_set() else "transport"
    return bytes(stdout), bytes(stderr), problem
