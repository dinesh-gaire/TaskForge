import itertools

import pytest

from app.models.enums import JobStatus
from app.services.state_machine import (
    ALLOWED_TRANSITIONS,
    InvalidTransitionError,
    assert_transition,
    can_transition,
    is_terminal,
    sources_for,
)

S = JobStatus

VALID = {
    (S.QUEUED, S.RUNNING),
    (S.QUEUED, S.CANCELLED),
    (S.RUNNING, S.SUCCEEDED),
    (S.RUNNING, S.FAILED),
}


@pytest.mark.parametrize(("src", "dst"), list(itertools.product(JobStatus, JobStatus)))
def test_full_transition_matrix(src, dst):
    assert can_transition(src, dst) == ((src, dst) in VALID)


def test_every_status_is_defined_in_the_table():
    assert set(ALLOWED_TRANSITIONS) == set(JobStatus)


@pytest.mark.parametrize("status", [S.SUCCEEDED, S.FAILED, S.CANCELLED])
def test_terminal_states_have_no_exits(status):
    assert is_terminal(status)


@pytest.mark.parametrize("status", [S.QUEUED, S.RUNNING])
def test_non_terminal_states(status):
    assert not is_terminal(status)


def test_assert_transition_raises_with_context():
    with pytest.raises(InvalidTransitionError) as exc:
        assert_transition(S.CANCELLED, S.RUNNING)
    assert exc.value.from_status == S.CANCELLED
    assert exc.value.to_status == S.RUNNING


def test_assert_transition_allows_valid():
    assert_transition(S.QUEUED, S.RUNNING)

def test_sources_for():
    assert sources_for(S.CANCELLED) == frozenset({S.QUEUED})
    assert sources_for(S.RUNNING) == frozenset({S.QUEUED})
    assert sources_for(S.SUCCEEDED) == frozenset({S.RUNNING})
    assert sources_for(S.QUEUED) == frozenset()