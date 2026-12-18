"""Stand-in for numba inside the Mac app. mlx-whisper imports numba only to speed up word-level timestamps, which this
project never asks for. The real numba + llvmlite weigh 135 MB; this keeps the import working and runs plain Python."""


def jit(*args, **kwargs):
    if len(args) == 1 and callable(args[0]) and not kwargs:
        return args[0]
    return lambda f: f


prange = range
