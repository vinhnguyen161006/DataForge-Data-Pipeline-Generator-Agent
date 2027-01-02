"""The offline evaluation judges by code, so its judges need tests of their own."""

import csv
from pathlib import Path

import duckdb
import pytest
from fault_injection import FAULTS, FAULTY_ROWS, inject
from metrics import detects_fault, score_design, wrong_answers
from tasks import EvalTask, Fault, GoldenAnswer, load_tasks

from app.codegen.guard import check_design, check_generated_files
from app.jobs.reports import DbtTestResult, ExecutionReportData
from tests.sales import sales_design


@pytest.mark.parametrize("task", load_tasks(), ids=lambda task: task.task_id)
def test_reference_material_is_complete_and_approvable(task: EvalTask) -> None:
    assert check_design(task.reference_design()) == []
    assert check_generated_files(task.reference_models()) == []
    assert task.answers
    assert set(task.faults) == set(FAULTS)
    assert score_design(task.reference_design(), [task.reference_design()]) == 100


def test_design_score_accepts_other_names_but_not_another_grain() -> None:
    golden, renamed, wrong = sales_design(), sales_design(), sales_design()
    renamed.facts[0].name = "sales_lines"
    for constraint in renamed.constraints:
        if constraint.model == "fct_orders":
            constraint.model = "sales_lines"
    assert score_design(renamed, [golden]) == 100
    wrong.facts[0].source_tables = ["customers"]
    assert score_design(wrong, [golden]) == pytest.approx(60)
    assert score_design(wrong, [golden, wrong]) == 100


def make_mart(path: Path, *, extra: str = "") -> dict[str, dict[str, str]]:
    with duckdb.connect(str(path)) as connection:
        connection.execute(
            "CREATE SCHEMA mart; CREATE TABLE mart.dim_customer AS SELECT * FROM "
            "(VALUES ('1', 'Hue'), ('2', 'Hanoi')) t(customer_id, city); "
            "CREATE TABLE mart.fct_orders AS SELECT * FROM (VALUES "
            "(1, '1', DATE '2026-01-05', 10.5::DECIMAL(12, 2)), "
            f"(2, '2', DATE '2026-01-06', 5.25){extra}) "
            "t(order_id, customer_id, order_date, amount)"
        )
    return {
        "dim_customer": {"customer_id": "VARCHAR", "city": "VARCHAR"},
        "fct_orders": {
            "order_id": "INTEGER",
            "customer_id": "VARCHAR",
            "order_date": "DATE",
            "amount": "DECIMAL(12,2)",
        },
    }


def test_answers_are_compared_as_multisets_of_rows(tmp_path: Path) -> None:
    task = EvalTask(
        task_id="sales",
        dataset="sales",
        raw_folder="sales",
        request_text="Revenue",
        clarification="None",
        files=["orders.csv"],
        answers=[
            GoldenAnswer(name="total", question="Revenue", sql="SELECT 1"),
            GoldenAnswer(name="by_city", question="Revenue by city", sql="SELECT 1"),
        ],
        root=tmp_path,
    )
    (tmp_path / "expected").mkdir()
    (tmp_path / "expected" / "total.csv").write_text("revenue\n15.75\n")
    (tmp_path / "expected" / "by_city.csv").write_text("town,revenue\nHanoi,5.25\nHue,10.5\n")
    catalog = make_mart(tmp_path / "good.duckdb")
    assert wrong_answers(task, sales_design(), tmp_path / "good.duckdb", catalog) == []
    combined = sales_design()
    count = combined.metrics[0].model_copy(update={"name": "orders", "expression": "count(*)"})
    combined.metrics.append(count)
    combined.dashboard.cards[-1] = combined.dashboard.cards[-1].model_copy(
        update={"type": "combo", "metric": "orders", "second_metric": "revenue"}
    )
    assert wrong_answers(task, combined, tmp_path / "good.duckdb", catalog) == []
    make_mart(tmp_path / "bad.duckdb", extra=", (2, '2', DATE '2026-01-06', 5.25)")
    wrong = wrong_answers(task, sales_design(), tmp_path / "bad.duckdb", catalog)
    assert wrong == ["total", "by_city"]


@pytest.mark.parametrize(
    ("name", "column", "expected"),
    [
        ("null_key", "id", ""),
        ("orphan_child", "id", "999"),
        ("unknown_status", "status", "999"),
        ("bad_date", "day", "999"),
        ("negative_amount", "amount", "-7"),
    ],
)
def test_faults_change_a_reproducible_set_of_rows(
    tmp_path: Path, name: str, column: str, expected: str
) -> None:
    clean = tmp_path / "clean"
    clean.mkdir()
    (clean / "other.csv").write_text("a\n1\n")
    rows = "".join(f"{index},new,2026-01-01,7\n" for index in range(100))
    (clean / "orders.csv").write_text(f"id,status,day,amount\n{rows}")
    fault = Fault(file="orders.csv", column=column, value="999")
    for folder in ("first", "second"):
        inject(clean, tmp_path / folder, name, fault, seed=3)
    text = (tmp_path / "first" / "orders.csv").read_text()
    assert text == (tmp_path / "second" / "orders.csv").read_text()
    changed = [row for row in csv.DictReader(text.splitlines()) if row[column] == expected]
    assert len(changed) == FAULTY_ROWS
    assert (tmp_path / "first" / "other.csv").read_text() == "a\n1\n"


def test_duplicate_fault_adds_rows(tmp_path: Path) -> None:
    clean = tmp_path / "clean"
    clean.mkdir()
    (clean / "orders.csv").write_text("id\n" + "".join(f"{index}\n" for index in range(50)))
    inject(clean, tmp_path / "out", "duplicate_key", Fault(file="orders.csv", column="id"), seed=0)
    assert len((tmp_path / "out" / "orders.csv").read_text().splitlines()) == 1 + 50 + FAULTY_ROWS


def test_a_fault_counts_as_caught_only_with_new_evidence() -> None:
    def report(failures: int, quarantined: int) -> ExecutionReportData:
        test = DbtTestResult(
            test_name="unique", model_name="m", status="warn", failures=failures, message=None
        )
        return ExecutionReportData(
            compiled=True,
            succeeded=True,
            tests=[test],
            quarantine_counts={"quarantine_orders": quarantined},
        )

    clean = report(2, 1)
    assert not detects_fault(clean, report(2, 1))
    assert detects_fault(clean, report(3, 1))
    assert detects_fault(clean, report(2, 5))
    assert detects_fault(clean, clean.model_copy(update={"succeeded": False}))
