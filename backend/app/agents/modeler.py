"""Propose a design in two steps: the star schema first, then a dashboard of several pages."""

import logging
from collections.abc import Callable

from app.agents.completeness import dashboard_gaps, star_gaps, unknown_sources
from app.agents.llm import StructuredLLM
from app.agents.prompting import InvalidAnswerError, ask
from app.agents.schemas import (
    UNKNOWN_MEMBER,
    CardPlan,
    CardSpec,
    Constraint,
    DashboardPage,
    DashboardPlan,
    DashboardRequirements,
    DataDesign,
    KeyDefinition,
    ModelerOutput,
    PagePlan,
    RelationshipDefinition,
    StarDesign,
    StarOutput,
    validate_modeler_output,
)
from app.profiler.schemas import DataProfile

logger = logging.getLogger(__name__)

MAX_REVISIONS = 2
DASHBOARD_REPAIRS = 1
UNRESOLVED = "Unresolved, check before approving: "
DROPPED = "Left out because the tables cannot answer them: "
COMPLETENESS_FEEDBACK = (
    "Automatic completeness check, not a user request. Keep what is right and return a fuller "
    "version, not questions. Leave a point as it is only when the request or an answer "
    "explicitly asks for the narrower result, or the data cannot support it:"
)


def _columns_for(star: StarDesign, names: list[str]) -> list[str]:
    """Replace the name of a dimension table by its key, where a column name belongs."""
    keys = {item.name: item.business_key for item in star.dimensions}
    return list(dict.fromkeys(column for name in names for column in keys.get(name, [name])))


def finish_star(star: StarDesign) -> StarDesign:
    """Write columns where tables were named, and add what every band needs by definition."""
    for fact in star.facts:
        fact.dimension_keys = _columns_for(star, fact.dimension_keys)
    for link in star.relationships:
        link.child_columns = _columns_for(star, link.child_columns)
        link.parent_columns = _columns_for(star, link.parent_columns)
    for band in star.dimensions:
        if not band.members or len(band.business_key) != 1:
            continue
        label = band.business_key[0]
        why = f"Every row gets one {label} label, or {UNKNOWN_MEMBER}."
        band.attributes = ["sort_order"]
        if all(key.table != band.name for key in star.keys):
            star.keys.append(
                KeyDefinition(table=band.name, columns=[label], kind="business", rationale=why)
            )
        users = [fact.name for fact in star.facts if label in fact.dimension_keys] + [
            item.name for item in star.dimensions if label in item.attributes
        ]
        for child in users:
            if any(
                link.child_table == child and link.parent_table == band.name
                for link in star.relationships
            ):
                continue
            star.relationships.append(
                RelationshipDefinition(
                    child_table=child,
                    child_columns=[label],
                    parent_table=band.name,
                    parent_columns=[label],
                    cardinality="many_to_one",
                    rationale=why,
                )
            )
        tested = {
            item.model
            for item in star.constraints
            if item.kind == "relationship" and item.params.get("to_model") == band.name
        }
        star.constraints += [
            Constraint(
                layer="mart",
                model=child,
                columns=[label],
                kind="relationship",
                params={"to_model": band.name, "to_columns": [label]},
            )
            for child in users
            if child not in tested
        ]
    return star


def with_dashboard(star: StarDesign, board: DashboardRequirements) -> DataDesign:
    """Join both steps; the lists of metrics, dimensions and keys follow from the cards."""
    seen: set[str] = set()
    board.filters = _columns_for(star, board.filters)
    for card in board.cards:
        if card.dimension:
            card.dimension = _columns_for(star, [card.dimension])[0]
        if card.second_dimension:
            card.second_dimension = _columns_for(star, [card.second_dimension])[0]
        key, number = card.key, 2
        while card.key in seen:
            card.key, number = f"{key}_{number}", number + 1
        seen.add(card.key)
    names = [name for card in board.cards for name in card.metric_names()]
    columns = [name for card in board.cards for name in card.dimension_names()]
    board.metrics = list(dict.fromkeys(names))
    board.dimensions = list(dict.fromkeys(columns))
    return DataDesign(
        **{name: getattr(star, name) for name in StarDesign.model_fields}, dashboard=board
    )


def board_from_plan(plan: DashboardPlan) -> DashboardRequirements:
    """Name each KPI after its metric and keep one card per figure.

    A model short of metrics shows one figure several times under titles it does not match.
    """
    cards: list[CardSpec] = []
    seen: set[tuple[str | None, ...]] = set()
    for page in plan.pages:
        for item in page.cards:
            card = CardSpec(**item.model_dump(), page=page.title)
            figure = (card.type, *card.metric_names(), *card.dimension_names())
            if card.type == "kpi":
                card.title = card.metric.replace("_", " ").capitalize()
                figure = (page.title, *figure)
            if figure not in seen:
                seen.add(figure)
                cards.append(card)
    shown = {card.page for card in cards}
    return DashboardRequirements(
        rationale=plan.rationale,
        open_questions=plan.open_questions,
        pages=[
            DashboardPage(title=page.title, question=page.question)
            for page in plan.pages
            if page.title in shown
        ],
        metrics=[],
        dimensions=[],
        filters=plan.filters,
        cards=cards,
    )


def plan_from_board(board: DashboardRequirements) -> DashboardPlan:
    """Show a stored dashboard in the form the Designer answers in."""
    pages = board.pages or [DashboardPage(title="Overview", question="What does the data show?")]
    plans = []
    for page in pages:
        cards = [
            CardPlan(**card.model_dump(exclude={"page"}))
            for card in board.cards
            if card.page == page.title or not board.pages
        ]
        if cards:
            plans.append(PagePlan(title=page.title, question=page.question, cards=cards))
    return DashboardPlan(
        rationale=board.rationale,
        open_questions=board.open_questions,
        pages=plans,
        filters=board.filters,
    )


def _placeholder(star: StarDesign) -> DataDesign:
    """Wrap a star in the smallest dashboard, so that one set of checks serves both steps."""
    card = CardSpec(key="total", title="Total", type="kpi", metric=star.metrics[0].name)
    board = DashboardRequirements(
        metrics=[], dimensions=[], filters=[], cards=[card], rationale="Placeholder."
    )
    return with_dashboard(star, board)


def _shortfall(gaps: list[str], star: StarDesign) -> tuple[int, int]:
    """Order two versions: fewer gaps first, then more dimensions and metrics."""
    return len(gaps), -len(star.dimensions) - len(star.metrics)


def _as_feedback(gaps: list[str]) -> str:
    return COMPLETENESS_FEEDBACK + "\n- ".join(["", *gaps])


async def propose_design(
    llm: StructuredLLM,
    *,
    request_text: str,
    profile: DataProfile,
    answers: list[dict[str, str]],
    returned_design: DataDesign | None = None,
    reviewer_feedback: str | None = None,
    check: Callable[[ModelerOutput], list[str]] = validate_modeler_output,
    advise: Callable[[DataDesign], list[str]] = lambda _design: [],
) -> ModelerOutput:
    """Propose a justified design or ask clarification questions.

    Uses the statistical profile rather than complete source rows. A first version that is
    thinner than the data is revised a few times, as long as each revision closes some gaps.
    A design that breaks `check` is never returned. Problems of the star from `advise` are
    repaired when possible; the remaining ones are listed in the assumptions for the Engineer.
    Cards that the star cannot answer are repaired once and then left out.
    """
    if not isinstance(profile, DataProfile):
        raise TypeError("profile must be a DataProfile instance.")
    context = {
        "request_text": request_text,
        "profile": profile.model_dump(mode="json"),
        "answers": answers,
    }

    def blocking(output: StarOutput) -> list[str]:
        if output.design is None:
            return check(ModelerOutput(questions=output.questions))
        finish_star(output.design)
        return unknown_sources(output.design, profile) or check(
            ModelerOutput(design=_placeholder(output.design), questions=output.questions)
        )

    def check_star(output: StarOutput) -> list[str]:
        problems = blocking(output)
        if problems or output.design is None:
            return problems
        return advise(_placeholder(output.design))

    async def propose_star(previous: StarDesign | None, feedback: str | None) -> StarOutput:
        try:
            return await ask(
                llm,
                prompt_name="modeler.md",
                task="Use the following input to propose a design or ask clarification questions.",
                context={
                    **context,
                    "returned_design": (
                        previous.model_dump(mode="json", exclude={"dashboard"})
                        if previous
                        else None
                    ),
                    "reviewer_feedback": feedback,
                },
                schema=StarOutput,
                check=check_star,
            )
        except InvalidAnswerError as error:
            output = StarOutput.model_validate(error.output)
            if blocking(output):
                raise
            return output

    def star_defects(star: StarDesign) -> list[str]:
        return [*advise(_placeholder(star)), *star_gaps(star, profile)]

    output = await propose_star(returned_design, reviewer_feedback)
    if output.design is None:
        return ModelerOutput(questions=output.questions)
    star = output.design
    revisions = MAX_REVISIONS if returned_design is None else 0
    for _ in range(revisions):
        found = star_defects(star)
        if not found:
            break
        try:
            fuller = (await propose_star(star, _as_feedback(found))).design
        except ValueError as error:
            logger.warning("revision discarded: %s", error)
            break
        if fuller is None or _shortfall(star_defects(fuller), fuller) >= _shortfall(found, star):
            break
        star = fuller
    star.assumptions = [
        *(item for item in star.assumptions if not item.startswith((UNRESOLVED, DROPPED))),
        *(UNRESOLVED + problem for problem in advise(_placeholder(star))),
    ]

    def check_plan(plan: DashboardPlan) -> list[str]:
        return check_board(board_from_plan(plan))

    def check_board(board: DashboardRequirements) -> list[str]:
        design = with_dashboard(star, board)
        return check(ModelerOutput(design=design)) or advise(design)

    async def propose_board(
        previous: DashboardRequirements | None, feedback: str | None
    ) -> tuple[DashboardRequirements, list[str]]:
        try:
            plan = await ask(
                llm,
                prompt_name="dashboard.md",
                task="Use the following input to design the dashboard.",
                context={
                    **context,
                    "star_schema": star.model_dump(mode="json"),
                    "returned_dashboard": (
                        plan_from_board(previous).model_dump(mode="json") if previous else None
                    ),
                    "reviewer_feedback": feedback,
                },
                schema=DashboardPlan,
                check=check_plan,
                repairs=DASHBOARD_REPAIRS,
            )
        except InvalidAnswerError as error:
            board = board_from_plan(DashboardPlan.model_validate(error.output))
            cards = board.cards
            accepted = set(advise(_placeholder(star)))
            usable = [
                card
                for card in cards
                if set(check_board(board.model_copy(update={"cards": [card]}))) <= accepted
            ]
            if not usable:
                raise
            shown = {card.page for card in usable}
            pages = [page for page in board.pages if page.title in shown]
            board = board.model_copy(update={"cards": usable, "pages": pages})
            return board, [card.title for card in cards if card not in usable]
        return board_from_plan(plan), []

    def board_gaps(board: DashboardRequirements) -> list[str]:
        return dashboard_gaps(with_dashboard(star, board), profile)

    board, dropped = await propose_board(
        returned_design.dashboard if returned_design else None, reviewer_feedback
    )
    for _ in range(revisions):
        found = board_gaps(board)
        if not found:
            break
        try:
            richer, missing = await propose_board(board, _as_feedback(found))
        except ValueError as error:
            logger.warning("revision discarded: %s", error)
            break
        if (len(board_gaps(richer)), -len(richer.cards)) >= (len(found), -len(board.cards)):
            break
        board, dropped = richer, missing
    if dropped:
        star.assumptions.append(DROPPED + ", ".join(dropped))
    return ModelerOutput(design=with_dashboard(star, board))
