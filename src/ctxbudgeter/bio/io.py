"""Local CTXBio file operations. No remote lookups or model calls."""

from __future__ import annotations

import json
import os
from importlib import resources
from pathlib import Path

from .ledger import Ledger
from .schema import Notice


def example_ledger(*, retracted: bool = False) -> Ledger:
    """Load the packaged fictional investigation, optionally after a retraction."""
    data = resources.files("ctxbudgeter.bio").joinpath("example.json").read_bytes()
    state = Ledger.model_validate_json(data)
    if retracted:
        state = state.update(
            Notice(
                source_id="10.0000/ctxbio-demo",
                change="retracted",
                reference="fictional-notice-1",
            )
        )
    return state


def load_ledger(path: Path, *, watch: Path | None = None) -> Ledger:
    """Read ledger JSON or verify a checkpoint, then optionally apply a local CSV."""
    data = path.read_text(encoding="utf-8-sig")
    obj = json.loads(data)
    if isinstance(obj, dict) and "format" in obj:
        state = Ledger.restore(data)
    else:
        state = Ledger.model_validate_json(data)
    if watch is not None:
        with watch.open(encoding="utf-8-sig", newline="") as stream:
            state = state.import_watch(stream)
    return state


def save_checkpoint(state: Ledger, path: Path) -> None:
    """Create a private checkpoint exclusively, refusing to overwrite an existing path."""
    payload = state.checkpoint()
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as stream:
        stream.write(payload)
        stream.flush()
        os.fsync(stream.fileno())
