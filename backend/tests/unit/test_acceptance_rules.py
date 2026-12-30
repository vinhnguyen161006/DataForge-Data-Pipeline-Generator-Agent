import pytest

from app.compare.benchmark import SpeedVerdict
from app.compare.multiset import ComparisonResult
from app.optimizer.judge import CandidateOutcome, RewriteDecision, judge, select_best
from app.versioning import StaleApprovalError, VersionParts, assert_approval_matches

ORIGINAL = "SELECT id FROM t"
FASTER = SpeedVerdict(
    faster=True,
    baseline_median=1.0,
    candidate_median=0.1,
    relative_improvement=0.9,
    required_improvement=0.1,
)


def outcome(*, equivalent: bool) -> CandidateOutcome:
    return CandidateOutcome(
        model_name="fct",
        candidate_sql="SELECT DISTINCT id FROM t",
        equivalence=ComparisonResult(equivalent=equivalent, schema_match=True),
        speed=FASTER,
    )


def test_faster_rewrite_that_changes_result_is_rejected() -> None:
    judgement = judge(outcome(equivalent=False))
    assert judgement.decision is RewriteDecision.WRONG_RESULT
    assert select_best(ORIGINAL, [judgement]) == ORIGINAL


def test_faster_equivalent_rewrite_is_kept() -> None:
    judgement = judge(outcome(equivalent=True))
    assert judgement.decision is RewriteDecision.KEPT
    assert select_best(ORIGINAL, [judgement]) == "SELECT DISTINCT id FROM t"


@pytest.mark.parametrize("part", list(VersionParts.model_fields))
def test_any_change_after_approval_invalidates_it(part: str) -> None:
    approved = VersionParts(**dict.fromkeys(VersionParts.model_fields, "a"))
    assert_approval_matches(approved, approved)
    with pytest.raises(StaleApprovalError):
        assert_approval_matches(approved, approved.model_copy(update={part: "b"}))
