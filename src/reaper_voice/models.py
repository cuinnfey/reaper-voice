"""Where the models live and how they are fetched.

The app keeps them in <user dir>/models/<repo with / as -->. A developer install that never ran the downloader still
works: resolve() then returns the Hugging Face repo id and the library finds it in its own cache.
download() resumes: an interrupted file continues from its .incomplete part (huggingface_hub does that).
"""
from __future__ import annotations

from pathlib import Path
from typing import Callable

from .config import user_dir

DONE = ".reaper_voice_complete"


def local_dir(repo: str) -> Path:
    return user_dir() / "models" / repo.replace("/", "--")


def is_local(repo: str) -> bool:
    return (local_dir(repo) / DONE).is_file()


def resolve(repo: str) -> str:
    """Path of the downloaded copy if there is one, else `repo` unchanged (a Hub id or a folder the caller named)."""
    if is_local(repo):
        return str(local_dir(repo))
    try:                                           # a developer's Hugging Face cache: use the folder, no network check
        from huggingface_hub import try_to_load_from_cache
        c = try_to_load_from_cache(repo, "config.json")
        return str(Path(c).parent) if isinstance(c, str) else repo
    except Exception:  # noqa: BLE001
        return repo


def in_hf_cache(repo: str) -> bool:
    """True when the Hugging Face cache holds the model's config.json (newer huggingface_hub calls a snapshot without
    README.md incomplete, so snapshot_download(local_files_only=True) cannot be used)."""
    try:
        from huggingface_hub import try_to_load_from_cache
        return isinstance(try_to_load_from_cache(repo, "config.json"), str)
    except Exception:  # noqa: BLE001 - any failure means "not there"
        return False


def available(repo: str) -> bool:
    return Path(repo).is_dir() or is_local(repo) or in_hf_cache(repo)


def download(repo: str, progress: Callable[[int, int], None] | None = None) -> Path:
    """Fetch `repo` into local_dir(repo). progress(done_bytes, total_bytes). Safe to call again after a break."""
    from huggingface_hub import HfApi, snapshot_download
    from tqdm.auto import tqdm

    dest = local_dir(repo)
    dest.mkdir(parents=True, exist_ok=True)
    try:
        total = sum((s.size or 0) for s in HfApi().model_info(repo, files_metadata=True).siblings or [])
    except Exception:  # noqa: BLE001 - size is only for the progress bar
        total = 0
    state = {"done": 0}

    class Bar(tqdm):
        def __init__(self, *a, **kw):
            kw["disable"] = True                       # no terminal output; the callback is the display
            super().__init__(*a, **kw)
            self._bytes = kw.get("unit") == "B"
            if self._bytes and kw.get("initial"):
                state["done"] += int(kw["initial"])    # a resumed file counts what it already has
                self._tell()

        def update(self, n=1):
            if self._bytes and n:
                state["done"] += int(n)
                self._tell()
            return super().update(n)

        def _tell(self):
            if progress:
                progress(min(state["done"], total) if total else state["done"], total)

    snapshot_download(repo, local_dir=str(dest), tqdm_class=Bar)
    (dest / DONE).write_text(repo + "\n")
    if progress:
        progress(total, total)
    return dest
