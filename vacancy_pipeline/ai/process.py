from dataclasses import dataclass

import psutil


@dataclass(frozen=True)
class Result:
    status: str
    detail: str = ""


def identify(pid, expected=None):
    """No signals. A missing/denied creation time cannot prove PID reuse."""
    if type(pid) is not int or pid <= 0:
        return Result("unknown")
    try:
        if expected is not None and (not isinstance(expected, str) or repr(float(expected)) != expected
                                     or not 0 < float(expected) < float("inf")):
            return Result("unknown")
        created = psutil.Process(pid).create_time()
        if not created:
            return Result("unknown")
        stamp = repr(created)
        if expected is None:
            return Result("present", stamp)
        return Result("match" if expected == stamp else "reused", stamp)
    except (psutil.AccessDenied, PermissionError):
        return Result("permission_denied")
    except psutil.ZombieProcess:
        return Result("unknown")
    except (psutil.NoSuchProcess, ProcessLookupError):
        return Result("gone")
    except (psutil.Error, OSError, ValueError, OverflowError):
        return Result("unknown")
