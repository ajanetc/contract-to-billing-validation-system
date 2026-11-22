"""Save and retrieve extraction results."""

import hashlib
import json
from pathlib import Path


def make_run_id(model: str, prompt: str) -> str:
    """Identify a request by its model and complete prompt."""
    request = json.dumps(
        {"model": model, "prompt": prompt},
        sort_keys=True,
        ensure_ascii=False,
    )
    return hashlib.sha256(request.encode("utf-8")).hexdigest()


def load_result(path: str | Path) -> dict | None:
    """Return a saved result, or None if there isn't one."""
    path = Path(path)

    if not path.exists():
        return None

    return json.loads(path.read_text(encoding="utf-8"))


def save_result(path: str | Path, result: dict) -> None:
    """Save a result without overwriting an existing file."""
    path = Path(path)
    serialized = json.dumps(result, indent=2, ensure_ascii=False)

    path.parent.mkdir(parents=True, exist_ok=True)

    # "x" creates the file only if it doesn't already exist.
    with path.open("x", encoding="utf-8") as file:
        file.write(serialized)