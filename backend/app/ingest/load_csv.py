"""Stage raw CSV files as UTF-8 for the bronze models.

Standard library only: the sandbox worker imports this module, and every generated
project carries it as scripts/load_csv.py for Airflow and for the exported bundle.
"""

import json
import shutil
import sys
from pathlib import Path

CHUNK_CHARACTERS = 64 * 1024


def stage_csv(source: Path, target: Path, encoding: str) -> None:
    with (
        source.open("r", encoding=encoding, newline="") as original,
        target.open("w", encoding="utf-8", newline="") as staged,
    ):
        shutil.copyfileobj(original, staged, length=CHUNK_CHARACTERS)


def stage_batch(
    raw_dir: Path, staged_dir: Path, read_configs: dict[str, dict[str, object]]
) -> None:
    """Refuse an incomplete batch, then stage every source file of the approved version."""
    missing = [name for name in sorted(read_configs) if not (raw_dir / name).is_file()]
    if missing:
        raise FileNotFoundError(f"Missing source files in {raw_dir}: {', '.join(missing)}")
    staged_dir.mkdir(parents=True, exist_ok=True)
    for name, config in sorted(read_configs.items()):
        stage_csv(raw_dir / name, staged_dir / name, str(config["encoding"]))


def main() -> None:
    raw_dir, staged_dir, configs = (Path(value) for value in sys.argv[1:4])
    stage_batch(raw_dir, staged_dir, json.loads(configs.read_text(encoding="utf-8")))


if __name__ == "__main__":
    main()
