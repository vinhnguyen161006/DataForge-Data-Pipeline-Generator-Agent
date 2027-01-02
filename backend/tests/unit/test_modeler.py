import asyncio
import json
from pathlib import Path
from typing import Any, cast
from unittest.mock import AsyncMock, patch

import pytest

from app.agents.codegen import generate_models
from app.agents.completeness import dashboard_gaps, star_gaps
from app.agents.llm import StructuredLLM
from app.agents.modeler import (
    DASHBOARD_REPAIRS,
    finish_star,
    plan_from_board,
    propose_design,
)
from app.agents.prompting import MAX_REPAIRS
from app.agents.schemas import (
    Band,
    ClarificationQuestion,
    DashboardPlan,
    DataDesign,
    DimensionTable,
    ModelerOutput,
    RelationshipDefinition,
    StarDesign,
    StarOutput,
)
from app.graph.context import check_modeler_output
from app.metabase.cards import join_problems
from app.profiler.schemas import ColumnProfile, DataProfile, TableProfile


@pytest.fixture
def design() -> DataDesign:
    """Build a small design with consistent table and metric references."""
    return DataDesign.model_validate(
        {
            "facts": [
                {
                    "name": "fct_orders",
                    "grain": "One row per order.",
                    "source_tables": ["orders"],
                    "measures": ["amount"],
                    "dimension_keys": [],
                    "rationale": "The request explicitly requires order-level analysis.",
                }
            ],
            "dimensions": [],
            "keys": [
                {
                    "table": "fct_orders",
                    "columns": ["order_id"],
                    "kind": "primary",
                    "rationale": "Order ID identifies an order; approval is required.",
                }
            ],
            "relationships": [],
            "metrics": [
                {
                    "name": "revenue",
                    "definition": "Total paid order amount after refunds.",
                    "expression": "sum(amount)",
                    "fact_table": "fct_orders",
                    "rationale": "The user confirmed the meaning of amount.",
                }
            ],
            "cleaning_rules": [],
            "update_policy": {
                "mode": "snapshot_replace",
                "required_files": ["orders.csv"],
                "rationale": "Each input batch is a complete snapshot.",
            },
            "dashboard": {
                "pages": [{"title": "Overview", "question": "How much is sold?"}],
                "metrics": ["revenue"],
                "dimensions": [],
                "filters": [],
                "cards": [
                    {
                        "page": "Overview",
                        "key": "revenue_kpi",
                        "title": "Revenue",
                        "type": "kpi",
                        "metric": "revenue",
                    }
                ],
                "rationale": "A KPI displays the requested total revenue.",
            },
            "constraints": [],
            "assumptions": [],
        }
    )


def star_of(design: DataDesign) -> StarOutput:
    fields = design.model_dump(exclude={"dashboard"})
    return StarOutput(design=StarDesign.model_validate(fields))


def both_steps(design: DataDesign) -> list[StarOutput | DashboardPlan]:
    """The two answers the Modeler gives for a design: its star, then its dashboard."""
    return [star_of(design), plan_from_board(design.dashboard)]


def run_modeler(*answers: StarOutput | DashboardPlan) -> ModelerOutput:
    """Run the Modeler with mocked LLM responses; the last one repeats."""
    left = list(answers)
    llm = StructuredLLM(api_key="fake-key", model="fake-model")
    profile = DataProfile(
        tables=[],
        key_candidates=[],
        relationship_candidates=[],
    )

    with patch.object(
        StructuredLLM,
        "generate",
        new_callable=AsyncMock,
        side_effect=lambda **_: (left.pop(0) if len(left) > 1 else left[0]).model_copy(deep=True),
    ):
        return asyncio.run(
            propose_design(
                llm,
                request_text="Analyze orders.",
                profile=profile,
                answers=[],
            )
        )


def test_returns_questions_and_passes_context() -> None:
    """Preserve clarification questions and pass the supplied context."""
    output = StarOutput(
        questions=[
            ClarificationQuestion(
                topic="metric",
                question="Does amount include refunds?",
                why="The profile cannot establish the business meaning of amount.",
                options=["Before refunds", "After refunds"],
            )
        ]
    )
    llm = StructuredLLM(api_key="fake-key", model="fake-model")
    profile = DataProfile(
        tables=[
            TableProfile(
                name="orders",
                source_file="orders.csv",
                row_count=2,
                columns=[
                    ColumnProfile(
                        name="status",
                        inferred_type="string",
                        row_count=2,
                        null_ratio=0.0,
                        distinct_count=2,
                        sample_values=["paid", "refunded"],
                    )
                ],
            )
        ],
        key_candidates=[],
        relationship_candidates=[],
    )
    answers = [{"question": "What is the grain?", "answer": "One row per order."}]

    with patch.object(
        StructuredLLM,
        "generate",
        new_callable=AsyncMock,
        return_value=output,
    ) as generate:
        result = asyncio.run(
            propose_design(
                llm,
                request_text="Analyze revenue.",
                profile=profile,
                answers=answers,
            )
        )

    assert result.design is None
    assert result.questions == output.questions
    generate.assert_awaited_once()

    call = generate.call_args
    assert call is not None
    assert call.kwargs["schema"] is StarOutput
    assert "snapshot_replace" in call.kwargs["system"]

    prompt = call.kwargs["prompt"]
    context = json.loads(prompt.split("\n\n", 1)[1])
    assert set(context) == {
        "request_text",
        "profile",
        "answers",
        "returned_design",
        "reviewer_feedback",
    }
    column = context["profile"]["tables"][0]["columns"][0]
    assert column["sample_values"] == ["paid", "refunded"]
    assert context["request_text"] == "Analyze revenue."
    assert context["profile"] == profile.model_dump(mode="json")
    assert context["answers"] == answers
    assert context["returned_design"] is None
    assert context["reviewer_feedback"] is None


def test_returns_valid_design(design: DataDesign) -> None:
    """Accept a design whose table and metric references are consistent."""
    result = run_modeler(*both_steps(design))

    assert result.design == design
    assert result.questions == []


@pytest.mark.parametrize("include_design", [False, True])
def test_rejects_invalid_output_branches(
    design: DataDesign,
    include_design: bool,
) -> None:
    """Reject neither branch or both branches being populated."""
    questions = [
        ClarificationQuestion(
            topic="grain",
            question="What should one row represent?",
            why="The requested analysis grain is unclear.",
        )
    ]
    output = StarOutput(
        design=star_of(design).design if include_design else None,
        questions=questions if include_design else [],
    )

    with pytest.raises(ValueError, match="either a design or clarification questions"):
        run_modeler(output)


@pytest.mark.parametrize("invalid_reference", ["key", "relationship", "metric", "card"])
def test_rejects_unknown_references(
    design: DataDesign,
    invalid_reference: str,
) -> None:
    """Reject references to tables or metrics absent from the design."""
    if invalid_reference == "key":
        design.keys[0].table = "missing_table"
    elif invalid_reference == "relationship":
        design.relationships = [
            RelationshipDefinition(
                child_table="fct_orders",
                child_columns=["customer_id"],
                parent_table="missing_table",
                parent_columns=["customer_id"],
                cardinality="many_to_one",
                rationale="Test an unknown parent table.",
            )
        ]
    elif invalid_reference == "metric":
        design.metrics[0].fact_table = "missing_table"
    else:
        design.dashboard.cards[0].metric = "missing_metric"

    with pytest.raises(ValueError, match="unknown"):
        run_modeler(*(both_steps(design) if invalid_reference == "card" else [star_of(design)]))


@pytest.mark.parametrize(
    "invalid_profile",
    [
        "orders.csv",
        Path("orders.csv"),
        [{"order_id": 1, "amount": 100}],
    ],
)
def test_rejects_non_profile_input(invalid_profile: object) -> None:
    """Reject paths and raw rows before calling the LLM."""
    llm = StructuredLLM(api_key="fake-key", model="fake-model")

    with patch.object(
        StructuredLLM,
        "generate",
        new_callable=AsyncMock,
    ) as generate:
        with pytest.raises(TypeError, match="profile must be a DataProfile"):
            asyncio.run(
                propose_design(
                    llm,
                    request_text="Analyze orders.",
                    profile=cast("DataProfile", invalid_profile),
                    answers=[],
                )
            )

        generate.assert_not_called()


@pytest.mark.parametrize(
    "invalid_profile",
    [
        "orders.csv",
        Path("orders.csv"),
        [{"order_id": 1, "amount": 100}],
    ],
)
def test_codegen_rejects_non_profile_input(
    design: DataDesign,
    invalid_profile: object,
) -> None:
    """Reject source paths and raw rows before calling the Codegen LLM."""
    llm = StructuredLLM(api_key="fake-key", model="fake-model")

    with patch.object(
        StructuredLLM,
        "generate",
        new_callable=AsyncMock,
    ) as generate:
        with pytest.raises(TypeError, match="profile must be a DataProfile"):
            asyncio.run(
                generate_models(
                    llm,
                    design=design,
                    profile=cast("DataProfile", invalid_profile),
                    examples=[],
                )
            )

        generate.assert_not_called()


def column(name: str, kind: str, rows: int, distinct: int) -> ColumnProfile:
    return ColumnProfile(
        name=name, inferred_type=kind, row_count=rows, null_ratio=0.0, distinct_count=distinct
    )


@pytest.fixture
def order_profile() -> DataProfile:
    """Orders with lines: a fact keyed by order cannot hold the 300 lines."""
    return DataProfile(
        tables=[
            TableProfile(
                name="orders",
                source_file="orders.csv",
                row_count=100,
                columns=[
                    column("order_id", "BIGINT", 100, 100),
                    column("status", "VARCHAR", 100, 3),
                    column("amount", "DOUBLE", 100, 90),
                ],
            ),
            TableProfile(
                name="lines",
                source_file="lines.csv",
                row_count=300,
                columns=[
                    column("order_id", "BIGINT", 300, 100),
                    column("line_number", "BIGINT", 300, 5),
                    column("sold_on", "DATE", 300, 40),
                ],
            ),
        ],
        key_candidates=[],
        relationship_candidates=[],
    )


def detailed(design: DataDesign) -> DataDesign:
    """The same analysis at line grain, with everything the small profile supports."""
    fuller = design.model_copy(deep=True)
    fact = fuller.facts[0]
    fact.source_tables = ["orders", "lines"]
    fact.dimension_keys = ["status", "sold_on", "amount_band"]
    fuller.keys[0].columns = ["order_id", "line_number"]
    fuller.dimensions = [
        DimensionTable(
            name="dim_status",
            business_key=["status"],
            source_table="orders",
            attributes=[],
            rationale="Order status.",
        ),
        DimensionTable(
            name="dim_amount_band",
            business_key=["amount_band"],
            source_table="orders",
            attributes=[],
            bands=[
                Band(label="Low", condition="amount < 10"),
                Band(label="High", condition="amount >= 10"),
            ],
            rationale="Order size.",
        ),
    ]
    fuller.relationships = [
        RelationshipDefinition(
            child_table="fct_orders",
            child_columns=["status"],
            parent_table="dim_status",
            parent_columns=["status"],
            cardinality="many_to_one",
            rationale="Every order has one status.",
        )
    ]
    metric = fuller.metrics[0]
    fuller.metrics = [
        metric.model_copy(update={"name": name, "expression": expression, "format": form})
        for name, expression, form in (
            ("revenue", "sum(amount)", "number"),
            ("order_count", "count(distinct order_id)", "number"),
            ("line_count", "count(*)", "number"),
            ("average_amount", "avg(amount)", "number"),
            ("highest_amount", "max(amount)", "number"),
            ("paid_rate", "avg(case when status = 'paid' then 1 else 0 end)", "percent"),
        )
    ]
    kpi = fuller.dashboard.cards[0]
    fuller.dashboard.cards = [
        kpi,
        *(
            kpi.model_copy(update={"key": name, "metric": name, "title": title})
            for name, title in (("order_count", "Order count"), ("paid_rate", "Paid rate"))
        ),
        *(
            kpi.model_copy(update={"key": f"{kind}_card", "type": kind, **fields})
            for kind, fields in (
                ("line", {"dimension": "sold_on"}),
                ("combo", {"dimension": "status", "second_metric": "paid_rate"}),
                ("table", {"dimension": "status"}),
                ("scatter", {"dimension": "status", "second_metric": "paid_rate"}),
                ("heatmap", {"dimension": "status", "second_dimension": "amount_band"}),
                ("bar", {"dimension": "amount_band", "second_dimension": "status"}),
            )
        ),
    ]
    star = finish_star(StarDesign.model_validate(fuller.model_dump(exclude={"dashboard"})))
    for name in StarDesign.model_fields:
        setattr(fuller, name, getattr(star, name))
    board = fuller.dashboard
    board.metrics = list(dict.fromkeys(n for card in board.cards for n in card.metric_names()))
    board.dimensions = list(
        dict.fromkeys(n for card in board.cards for n in card.dimension_names())
    )
    return fuller


def test_a_band_gets_its_key_join_and_test_without_being_asked(design: DataDesign) -> None:
    fuller = detailed(design)
    band = fuller.dimensions[1]
    assert band.attributes == ["sort_order"]
    assert any(key.table == band.name and key.columns == ["amount_band"] for key in fuller.keys)
    assert any(link.parent_table == band.name for link in fuller.relationships)
    assert [item.params["to_model"] for item in fuller.constraints] == [band.name]
    again = finish_star(StarDesign.model_validate(fuller.model_dump(exclude={"dashboard"})))
    assert again.model_dump() == fuller.model_dump(exclude={"dashboard"})


def test_a_kpi_cannot_show_a_figure_under_another_name(design: DataDesign) -> None:
    padded = detailed(design)
    total, bar = padded.dashboard.cards[0], padded.dashboard.cards[-1]
    padded.dashboard.cards += [
        total.model_copy(update={"key": "average", "title": "Average order value"}),
        bar.model_copy(update={"key": "again", "title": "The same bars"}),
    ]
    assert run_modeler(*both_steps(padded)).design == detailed(design)


def test_table_names_are_replaced_by_their_key_columns(design: DataDesign) -> None:
    fuller = detailed(design)
    wrong = fuller.model_copy(deep=True)
    wrong.facts[0].dimension_keys = ["dim_status", "sold_on", "dim_amount_band"]
    wrong.relationships[0].child_columns = ["dim_status"]
    wrong.dashboard.cards[-1].dimension = "dim_amount_band"
    assert run_modeler(*both_steps(wrong)).design == fuller


def test_star_gaps_report_lost_detail_and_a_thin_star(
    design: DataDesign, order_profile: DataProfile
) -> None:
    summary = design.model_copy(deep=True)
    summary.facts[0].source_tables = ["orders", "lines"]
    gaps = star_gaps(summary, order_profile)
    for expected in (
        "lines has 300 rows",
        "0 dimensions; the data supports at least 2",
        "Numbers to group: amount",
        "1 metrics; aim for at least 6",
        "No rate or share",
    ):
        assert any(expected in gap for gap in gaps), expected
    assert any("not used at all: lines" in gap for gap in star_gaps(design, order_profile))
    fuller = detailed(design)
    assert star_gaps(fuller, order_profile) == []
    fuller.relationships.pop()
    assert star_gaps(fuller, order_profile)[0].startswith(
        "Dimensions that no fact reaches: dim_amount_band"
    )


def test_star_gaps_accept_flattened_lookups(design: DataDesign, order_profile: DataProfile) -> None:
    fuller = detailed(design)
    lookup = order_profile.tables[0].model_copy(update={"name": "country", "columns": []})
    order_profile.tables.append(lookup)
    assert star_gaps(fuller, order_profile) == ["Source tables not used at all: country."]
    fuller.dimensions[0].rationale = "Flattens country into the order status."
    assert star_gaps(fuller, order_profile) == []


def test_dashboard_gaps_report_missing_and_unreadable_charts(
    design: DataDesign, order_profile: DataProfile
) -> None:
    fuller = detailed(design)
    assert dashboard_gaps(fuller, order_profile) == []

    thin = fuller.model_copy(deep=True)
    thin.dashboard.cards = thin.dashboard.cards[:1]
    gaps = dashboard_gaps(thin, order_profile)
    for expected in (
        "0 charts",
        "Page Overview has 1 KPI cards and 0 charts",
        "No line card",
        "No combo",
        "No table",
        "No scatter",
        "No heatmap",
        "No bar or line with a second_dimension",
        "Dimensions without any chart or filter: dim_status, dim_amount_band",
    ):
        assert any(expected in gap for gap in gaps), expected

    order_profile.tables[1].columns[2].distinct_count = 250
    assert dashboard_gaps(fuller, order_profile) == [
        "Line or combo cards on daily dates: sold_on. Use derived month columns."
    ]
    order_profile.tables[1].columns[2].distinct_count = 40
    order_profile.tables[0].columns[1].distinct_count = 31
    gaps = dashboard_gaps(fuller, order_profile)
    assert any("more than 30 values: status" in gap for gap in gaps)
    assert any("more than 6 values in second_dimension: status" in gap for gap in gaps)


def test_small_data_is_not_asked_for_a_rich_design(
    design: DataDesign, order_profile: DataProfile
) -> None:
    """The targets follow the columns: one category and no number or date need one chart."""
    small = order_profile.model_copy(update={"tables": order_profile.tables[:1]})
    small.tables[0].columns = small.tables[0].columns[:2]
    design.facts[0].dimension_keys = ["status"]
    design.metrics = [
        design.metrics[0].model_copy(update={"name": name, "expression": sql, "format": form})
        for name, sql, form in (
            ("order_count", "count(*)", "number"),
            ("status_count", "count(distinct status)", "number"),
            ("paid_rate", "avg(case when status = 'paid' then 1 else 0 end)", "percent"),
        )
    ]
    design.dimensions = [
        DimensionTable(
            name="dim_status",
            business_key=["status"],
            source_table="orders",
            attributes=[],
            rationale="Order status.",
        )
    ]
    design.relationships = [
        RelationshipDefinition(
            child_table="fct_orders",
            child_columns=["status"],
            parent_table="dim_status",
            parent_columns=["status"],
            cardinality="many_to_one",
            rationale="Every order has one status.",
        )
    ]
    kpi = design.dashboard.cards[0]
    design.dashboard.cards = [
        kpi.model_copy(update={"key": metric.name, "metric": metric.name})
        for metric in design.metrics
    ]
    table = {"key": "by_status", "metric": "order_count", "dimension": "status"}
    combo = table | {"key": "rate", "type": "combo", "second_metric": "paid_rate"}
    design.dashboard.cards += [
        kpi.model_copy(update=table | {"type": "table"}),
        kpi.model_copy(update=combo),
    ]
    assert star_gaps(design, small) == []
    assert dashboard_gaps(design, small) == []


def test_completeness_expects_nothing_from_an_empty_profile(design: DataDesign) -> None:
    empty = DataProfile(tables=[], key_candidates=[], relationship_candidates=[])
    assert star_gaps(design, empty) == []
    assert dashboard_gaps(design, empty) == []


Answer = StarOutput | DashboardPlan


def propose(
    profile: DataProfile, answers: list[Answer], returned: DataDesign | None = None
) -> tuple[ModelerOutput, AsyncMock]:
    llm = StructuredLLM(api_key="fake-key", model="fake-model")
    with patch.object(
        StructuredLLM,
        "generate",
        new_callable=AsyncMock,
        side_effect=[answer.model_copy(deep=True) for answer in answers],
    ) as generate:
        output = asyncio.run(
            propose_design(
                llm,
                request_text="Analyze orders.",
                profile=profile,
                answers=[],
                returned_design=returned,
                reviewer_feedback="Only one KPI, please." if returned else None,
                advise=join_problems,
            )
        )
    return output, generate


def context_of(generate: AsyncMock, call: int) -> dict[str, Any]:
    prompt = generate.await_args_list[call].kwargs["prompt"]
    context: dict[str, Any] = json.loads(prompt.split("\n\n", 1)[1])
    return context


def test_thin_star_and_thin_dashboard_each_get_a_fuller_revision(
    design: DataDesign, order_profile: DataProfile
) -> None:
    fuller = detailed(design)
    star, plan = both_steps(fuller)

    output, generate = propose(
        order_profile, [star_of(design), star, plan_from_board(design.dashboard), plan]
    )

    assert output.design == fuller
    assert generate.await_count == 4
    context = context_of(generate, 1)
    assert context["returned_design"] == design.model_dump(mode="json", exclude={"dashboard"})
    assert "not used at all: lines" in context["reviewer_feedback"]
    context = context_of(generate, 3)
    assert len(context["star_schema"]["metrics"]) == 6
    assert "0 charts" in context["reviewer_feedback"]
    assert len(context["returned_dashboard"]["pages"][0]["cards"]) == 1


def test_revisions_continue_while_they_close_gaps(
    design: DataDesign, order_profile: DataProfile
) -> None:
    fuller = detailed(design)
    halfway = fuller.model_copy(deep=True)
    halfway.metrics = halfway.metrics[:1]
    star, plan = both_steps(fuller)

    output, generate = propose(order_profile, [star_of(design), star_of(halfway), star, plan])

    assert output.design == fuller
    assert generate.await_count == 4


def test_unresolved_joins_are_shown_to_the_engineer_instead_of_failing_the_run(
    design: DataDesign, order_profile: DataProfile
) -> None:
    stuck = detailed(design)
    stuck.metrics[0].expression = "sum(amounts)"
    star, plan = both_steps(stuck)

    output, generate = propose(
        order_profile, [*[star] * 2 * (MAX_REPAIRS + 1), *[plan] * (DASHBOARD_REPAIRS + 1)]
    )

    assert output.design is not None
    assert len(output.design.assumptions) == 1
    assert output.design.assumptions[0].startswith("Unresolved, check before approving: Metric")
    assert len(output.design.dashboard.cards) == len(stuck.dashboard.cards)
    assert generate.await_count == 2 * (MAX_REPAIRS + 1) + DASHBOARD_REPAIRS + 1

    clean = detailed(design)
    clean.assumptions = list(output.design.assumptions)
    output, _ = propose(order_profile, both_steps(clean), returned=stuck)
    assert output.design is not None
    assert output.design.assumptions == []


def test_cards_the_star_cannot_answer_are_left_out_and_named(
    design: DataDesign, order_profile: DataProfile
) -> None:
    fuller = detailed(design)
    wrong = fuller.model_copy(deep=True)
    wrong.dashboard.cards.append(
        wrong.dashboard.cards[-1].model_copy(
            update={"key": "by_region", "title": "By region", "dimension": "region"}
        )
    )
    star, plan = both_steps(wrong)

    output, _ = propose(order_profile, [star, *[plan] * (DASHBOARD_REPAIRS + 1)])

    assert output.design is not None
    assert output.design.dashboard == fuller.dashboard
    assert output.design.assumptions == [
        "Left out because the tables cannot answer them: By region"
    ]


def test_first_design_stands_when_the_revision_is_no_better(
    design: DataDesign, order_profile: DataProfile
) -> None:
    first, plan = both_steps(design)
    question = ClarificationQuestion(topic="grain", question="Which grain?", why="Unclear.")

    for second in (first, StarOutput(questions=[question])):
        output, generate = propose(order_profile, [first, second, plan, plan])
        assert output.design == design
        assert generate.await_count == 4

    failed: list[Answer] = [StarOutput()] * (MAX_REPAIRS + 1)
    output, generate = propose(order_profile, [first, *failed, plan, plan])
    assert output.design == design
    assert generate.await_count == MAX_REPAIRS + 4


def test_user_feedback_is_not_overruled_by_the_completeness_check(
    design: DataDesign, order_profile: DataProfile
) -> None:
    output, generate = propose(order_profile, both_steps(design), returned=design)
    assert output.design == design
    assert generate.await_count == 2
    assert context_of(generate, 1)["reviewer_feedback"] == "Only one KPI, please."


def test_proposal_rejects_a_card_its_fact_cannot_join(design: DataDesign) -> None:
    design.dimensions = [
        DimensionTable(
            name="dim_customer",
            business_key=["customer_id"],
            source_table="customers",
            attributes=["segment"],
            rationale="Customers place the orders.",
        )
    ]
    design.dashboard.dimensions = ["segment"]
    card = design.dashboard.cards[0]
    design.dashboard.cards.append(
        card.model_copy(update={"key": "by_segment", "type": "bar", "dimension": "segment"})
    )
    problems = join_problems(design)
    assert len(problems) == 1
    assert (
        "Card by_segment needs segment, which fct_orders neither lists nor reaches" in problems[0]
    )
    assert check_modeler_output(ModelerOutput(design=design)) == []

    design.relationships = [
        RelationshipDefinition(
            child_table="fct_orders",
            child_columns=["customer_id"],
            parent_table="dim_customer",
            parent_columns=["customer_id"],
            cardinality="many_to_one",
            rationale="Every order has one customer.",
        )
    ]
    assert join_problems(design) == []


def test_proposal_rejects_a_partial_parent_key_and_an_unlisted_measure(
    design: DataDesign,
) -> None:
    design.metrics[0].expression = "sum(amounts)"
    design.dimensions = [
        DimensionTable(
            name="dim_member",
            business_key=["member_id", "season"],
            source_table="members",
            attributes=[],
            rationale="One row per member and season.",
        )
    ]
    design.relationships = [
        RelationshipDefinition(
            child_table="fct_orders",
            child_columns=["member_id"],
            parent_table="dim_member",
            parent_columns=["member_id"],
            cardinality="many_to_one",
            rationale="Orders belong to members.",
        )
    ]
    relationship, metric = join_problems(design)
    assert "one row of dim_member is identified by member_id, season" in relationship
    assert "Metric revenue needs amounts, which fct_orders neither lists" in metric


def test_a_file_name_is_not_a_source_table(design: DataDesign, order_profile: DataProfile) -> None:
    wrong = design.model_copy(deep=True)
    wrong.facts[0].source_tables = ["orders.csv"]
    fixed = detailed(design)

    output, generate = propose(order_profile, [star_of(wrong), *both_steps(fixed)])

    assert output.design == fixed
    assert "Unknown source tables orders.csv" in generate.await_args_list[1].kwargs["prompt"]
