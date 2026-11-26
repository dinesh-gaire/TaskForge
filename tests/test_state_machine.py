import itertools

import pytest

from app.models.enums import JobStatus
from app.services.state_machine import (
    ALLOWED_TRANSITIONS,
    InvalidTransitionError,
    assert_transition,
    can_transition,
    immediately_cancellable,
    is_terminal,
    sources_for,
)

S = JobStatus

VALID = {
    (S.QUEUED, S.RUNNING),
    (S.QUEUED, S.CANCELLED),
    (S.RETRY_SCHEDULED, S.RUNNING),
    (S.RETRY_SCHEDULED, S.CANCELLED),
    (S.RUNNING, S.SUCCEEDED),
    (S.RUNNING, S.FAILED),
    (S.RUNNING, S.RETRY_SCHEDULED),
    (S.RUNNING, S.DEAD_LETTER),
    (S.RUNNING, S.CANCELLED),
    (S.DEAD_LETTER, S.QUEUED),
}


@pytest.mark.parametrize(("src", "dst"), list(itertools.product(JobStatus, JobStatus)))
def test_full_transition_matrix(src, dst):
    assert can_transition(src, dst) == ((src, dst) in VALID)


def test_every_status_is_defined_in_the_table():
    assert set(ALLOWED_TRANSITIONS) == set(JobStatus)


@pytest.mark.parametrize("status", [S.SUCCEEDED, S.FAILED, S.CANCELLED])
def test_terminal_states_have_no_exits(status):
    assert is_terminal(status)


@pytest.mark.parametrize("status", [S.QUEUED, S.RETRY_SCHEDULED, S.RUNNING, S.DEAD_LETTER])
def test_non_terminal_states(status):
    assert not is_terminal(status)


def test_assert_transition_raises_with_context():
    with pytest.raises(InvalidTransitionError) as exc:
        assert_transition(S.CANCELLED, S.RUNNING)
    assert exc.value.from_status == S.CANCELLED
    assert exc.value.to_status == S.RUNNING


def test_assert_transition_allows_valid():
    assert_transition(S.QUEUED, S.RUNNING)
    assert_transition(S.DEAD_LETTER, S.QUEUED)


def test_sources_for():
    assert sources_for(S.CANCELLED) == {S.QUEUED, S.RETRY_SCHEDULED, S.RUNNING}
    assert sources_for(S.RUNNING) == {S.QUEUED, S.RETRY_SCHEDULED}
    assert sources_for(S.DEAD_LETTER) == {S.RUNNING}
    assert sources_for(S.QUEUED) == {S.DEAD_LETTER}


def test_running_jobs_are_never_cancelled_immediately():
    assert immediately_cancellable() == {S.QUEUED, S.RETRY_SCHEDULED}