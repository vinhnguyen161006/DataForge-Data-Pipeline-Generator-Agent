"""Copy a clean batch and inject one deliberate, reproducible error into it."""

import csv
import os
import shutil
from collections.abc import Callable, Iterator
from itertools import islice
from pathlib import Path

from tasks import EvalTask, Fault

FAULTY_ROWS = 25
Row = dict[str, str]


def _set(value: str) -> Callable[[Row, str], Iterator[Row]]:
    def change(row: Row, column: str) -> Iterator[Row]:
        yield {**row, column: value}

    return change


def _repeat(row: Row, _column: str) -> Iterator[Row]:
    yield row
    yield row


def _negate(row: Row, column: str) -> Iterator[Row]:
    yield {**row, column: f"-{row[column].lstrip('-') or '1'}"}


FAULTS: dict[str, Callable[[Fault], Callable[[Row, str], Iterator[Row]]]] = {
    "null_key": lambda _: _set(""),
    "duplicate_key": lambda _: _repeat,
    "orphan_child": lambda fault: _set(fault.value),
    "unknown_status": lambda fault: _set(fault.value),
    "bad_date": lambda fault: _set(fault.value),
    "negative_amount": lambda _: _negate,
}


def copy_batch(task: EvalTask, raw_dir: Path, out_dir: Path) -> None:
    """Copy every source file, keeping only the first rows of the ones named in fault_sample."""
    out_dir.mkdir(parents=True)
    for name in task.files:
        limit = task.fault_sample.get(name)
        if limit is None:
            shutil.copyfile(raw_dir / name, out_dir / name)
            continue
        with (raw_dir / name).open("rb") as source, (out_dir / name).open("wb") as target:
            target.writelines(islice(source, limit + 1))


def inject(clean_dir: Path, out_dir: Path, name: str, fault: Fault, seed: int) -> None:
    """Link the untouched files and rewrite the faulty one, changing evenly spread rows."""
    out_dir.mkdir(parents=True)
    for path in clean_dir.iterdir():
        if path.name != fault.file:
            os.link(path, out_dir / path.name)
    with (clean_dir / fault.file).open(encoding="utf-8", newline="") as source:
        rows = sum(1 for _ in csv.DictReader(source))
    step = max(rows // FAULTY_ROWS, 1)
    change = FAULTS[name](fault)
    with (
        (clean_dir / fault.file).open(encoding="utf-8", newline="") as source,
        (out_dir / fault.file).open("w", encoding="utf-8", newline="") as target,
    ):
        reader = csv.DictReader(source)
        writer = csv.DictWriter(target, reader.fieldnames or [])
        writer.writeheader()
        for index, row in enumerate(reader):
            faulty = index % step == seed % step
            writer.writerows(change(row, fault.column) if faulty else [row])
