from sentry.issues.action_log.types import (
    ArchiveAction,
    AssignAction,
    AutofixCodingCompleteAction,
    PullRequestClosedAction,
    PullRequestMergedAction,
    PullRequestOrigin,
    PullRequestReopenedAction,
    PullRequestUnlinkedAction,
    ReconcileStatusAction,
    ResolveAction,
    ResolvedInPullRequestAction,
    RootCauseIdentifiedAction,
    SeerCodingCompletedAction,
    SeerCodingStartedAction,
    SeerIterationCompletedAction,
    SeerIterationStartedAction,
    SeerPRCreatedAction,
    SeerRCACompletedAction,
    SeerRCAStartedAction,
    SeerSolutionCompletedAction,
    SeerSolutionStartedAction,
    SetEscalatingAction,
    SetRegressedAction,
    SetResolvedByAgeAction,
    SetResolvedInCommitAction,
    SetResolvedInReleaseAction,
    UnassignAction,
    UnresolveAction,
    ViewAction,
)
from sentry.issues.derived.features import (
    BLOCKER,
    FIX_ATTEMPT_SIGNALS,
    HAS_ROOT_CAUSE,
    IS_ASSIGNED,
    LAST_COMPLETED_AUTOFIX_STEP,
    LAST_PROGRESSED_AT,
    PROGRESS,
    STATUS,
    VIEW_COUNT,
    FixAttemptSignal,
    IssueStatus,
)
from sentry.issues.derived.framework import (
    Aggregator,
    AggregatorResult,
    StateView,
    aggregator,
    emit,
)
from sentry.issues.models.groupactionlogentry import GroupActionLogEntry
from sentry.issues.progress_state import IssueProgressState
from sentry.types.group import IssueAutofixStep, IssueBlocker


@aggregator((VIEW_COUNT,), scope=(ViewAction,))
def track_views(state: StateView, entry: GroupActionLogEntry) -> AggregatorResult:
    return emit(VIEW_COUNT.value(state[VIEW_COUNT] + 1))


@aggregator(
    (STATUS,),
    scope=(
        ResolveAction,
        SetResolvedInReleaseAction,
        SetResolvedByAgeAction,
        SetResolvedInCommitAction,
        ArchiveAction,
        UnresolveAction,
        SetEscalatingAction,
        SetRegressedAction,
        ReconcileStatusAction,
    ),
)
def track_status(state: StateView, entry: GroupActionLogEntry) -> AggregatorResult:
    current = state[STATUS]

    match entry.action:
        case ReconcileStatusAction(status=raw_status):
            new_status = IssueStatus(raw_status)
            if new_status != current:
                return emit(STATUS.value(new_status))
        case (
            ResolveAction()
            | SetResolvedInReleaseAction()
            | SetResolvedByAgeAction()
            | SetResolvedInCommitAction()
            | ArchiveAction()
        ) if current == IssueStatus.OPEN:
            return emit(STATUS.value(IssueStatus.CLOSED))
        case UnresolveAction() | SetRegressedAction() | SetEscalatingAction() if (
            current == IssueStatus.CLOSED
        ):
            return emit(STATUS.value(IssueStatus.OPEN))

    return None


# Progress for open issues (None when closed).
#
# For open issues, the first matching rule wins:
#
#   HAS_OPEN_PR              → FIX_PROPOSED
#   HAS_FAILED_AUTOMATED_FIX → ASSIGNED (overrides a stale diagnosis)
#   HAS_ROOT_CAUSE           → DIAGNOSED
#   IS_ASSIGNED              → ASSIGNED
#
# Fix-attempt state is stored as a bounded bitmask; exact PR history remains in
# PullRequest and GroupActionLogEntry.
# Closed issues have no internal progress value.


@aggregator(
    (IS_ASSIGNED,),
    scope=(
        AssignAction,
        UnassignAction,
    ),
)
def track_assignment(state: StateView, entry: GroupActionLogEntry) -> AggregatorResult:
    """Track whether the issue currently has an assignee."""
    is_assigned = isinstance(entry.action, AssignAction)
    if is_assigned != state[IS_ASSIGNED]:
        return emit(IS_ASSIGNED.value(is_assigned))
    return None


@aggregator(
    (HAS_ROOT_CAUSE,),
    scope=(
        RootCauseIdentifiedAction,
        SeerRCACompletedAction,
        SetRegressedAction,
    ),
)
def track_root_cause(state: StateView, entry: GroupActionLogEntry) -> AggregatorResult:
    """Track whether the issue has a root cause identified (i.e. is diagnosed).

    Set by ROOT_CAUSE_IDENTIFIED or SEER_RCA_COMPLETED and cleared on regression
    (SET_REGRESSED), since a regressed issue is a fresh occurrence that needs
    re-diagnosing. A manual reopen (UNRESOLVE) preserves the diagnosis.
    """
    has_root_cause = isinstance(entry.action, (RootCauseIdentifiedAction, SeerRCACompletedAction))
    if has_root_cause != state[HAS_ROOT_CAUSE]:
        return emit(HAS_ROOT_CAUSE.value(has_root_cause))
    return None


def _set_open_pr_signal(signals: FixAttemptSignal, *, has_open_pr: bool) -> FixAttemptSignal:
    if has_open_pr:
        return signals | FixAttemptSignal.HAS_OPEN_PR
    return signals & ~FixAttemptSignal.HAS_OPEN_PR


@aggregator(
    (FIX_ATTEMPT_SIGNALS,),
    scope=(
        ResolvedInPullRequestAction,
        PullRequestClosedAction,
        PullRequestReopenedAction,
        PullRequestMergedAction,
        PullRequestUnlinkedAction,
        RootCauseIdentifiedAction,
        SeerRCACompletedAction,
        SetRegressedAction,
    ),
)
def track_fix_attempt_signals(state: StateView, entry: GroupActionLogEntry) -> AggregatorResult:
    current_signals = FixAttemptSignal(state[FIX_ATTEMPT_SIGNALS])
    signals = current_signals

    match entry.action:
        case ResolvedInPullRequestAction() | PullRequestReopenedAction():
            signals |= FixAttemptSignal.HAS_OPEN_PR
        case PullRequestClosedAction(
            has_other_open_prs=has_other_open_prs,
            pull_request_origin=pull_request_origin,
        ):
            if has_other_open_prs is not None:
                signals = _set_open_pr_signal(signals, has_open_pr=has_other_open_prs)
            if pull_request_origin == PullRequestOrigin.AUTOMATED_FIX:
                signals |= FixAttemptSignal.HAS_FAILED_AUTOMATED_FIX
        case (
            PullRequestMergedAction(has_other_open_prs=has_other_open_prs)
            | PullRequestUnlinkedAction(has_other_open_prs=has_other_open_prs)
        ):
            if has_other_open_prs is not None:
                signals = _set_open_pr_signal(signals, has_open_pr=has_other_open_prs)
        case RootCauseIdentifiedAction() | SeerRCACompletedAction() | SetRegressedAction():
            signals &= ~FixAttemptSignal.HAS_FAILED_AUTOMATED_FIX

    if signals != current_signals:
        return emit(FIX_ATTEMPT_SIGNALS.value(int(signals)))
    return None


@aggregator(
    (PROGRESS, LAST_PROGRESSED_AT),
    deps=(STATUS, IS_ASSIGNED, HAS_ROOT_CAUSE, FIX_ATTEMPT_SIGNALS),
)
def track_progress(state: StateView, entry: GroupActionLogEntry) -> AggregatorResult:
    current_progress = state[PROGRESS]
    fix_attempt_signals = FixAttemptSignal(state[FIX_ATTEMPT_SIGNALS])

    if state[STATUS] != IssueStatus.OPEN:
        new_progress = None
    elif (
        current_progress == IssueProgressState.FIX_APPLIED
        or entry.type == PullRequestMergedAction.get_type()
    ):
        new_progress = IssueProgressState.FIX_APPLIED
    elif fix_attempt_signals & FixAttemptSignal.HAS_OPEN_PR:
        new_progress = IssueProgressState.FIX_PROPOSED
    elif fix_attempt_signals & FixAttemptSignal.HAS_FAILED_AUTOMATED_FIX:
        new_progress = IssueProgressState.ASSIGNED
    elif state[HAS_ROOT_CAUSE]:
        new_progress = IssueProgressState.DIAGNOSED
    elif state[IS_ASSIGNED]:
        new_progress = IssueProgressState.ASSIGNED
    else:
        new_progress = IssueProgressState.IDENTIFIED

    if new_progress != current_progress:
        return emit(PROGRESS.value(new_progress), LAST_PROGRESSED_AT.value(entry.date_added))
    return None


@aggregator(
    (LAST_COMPLETED_AUTOFIX_STEP,),
    scope=(
        AutofixCodingCompleteAction,
        RootCauseIdentifiedAction,
        SeerCodingCompletedAction,
        SeerCodingStartedAction,
        SeerIterationCompletedAction,
        SeerIterationStartedAction,
        SeerPRCreatedAction,
        SeerRCACompletedAction,
        SeerRCAStartedAction,
        SeerSolutionCompletedAction,
        SeerSolutionStartedAction,
    ),
)
def track_last_completed_autofix_step(
    state: StateView, entry: GroupActionLogEntry
) -> AggregatorResult:
    """Track how far along we are in the autofix flow. This feeds into the `BLOCKER` feature."""
    current_step = state[LAST_COMPLETED_AUTOFIX_STEP]
    new_step = current_step

    match entry.action:
        case RootCauseIdentifiedAction() | SeerRCAStartedAction() | SeerRCACompletedAction():
            new_step = IssueAutofixStep.ROOT_CAUSE
        case SeerSolutionStartedAction() | SeerSolutionCompletedAction():
            new_step = IssueAutofixStep.SOLUTION
        case (
            AutofixCodingCompleteAction() | SeerCodingStartedAction() | SeerCodingCompletedAction()
        ):
            new_step = IssueAutofixStep.CODE_CHANGES
        case SeerPRCreatedAction():
            new_step = IssueAutofixStep.PR_CREATED
        case SeerIterationStartedAction() | SeerIterationCompletedAction():
            new_step = IssueAutofixStep.PR_ITERATION

    if new_step != current_step:
        return emit(LAST_COMPLETED_AUTOFIX_STEP.value(new_step))
    return None


@aggregator(
    (BLOCKER,),
    deps=(STATUS, FIX_ATTEMPT_SIGNALS, LAST_COMPLETED_AUTOFIX_STEP),
)
def track_blocker(state: StateView, entry: GroupActionLogEntry) -> AggregatorResult:
    """Track the human action blocking the issue's progress toward resolution.
    If there are open PRs, the blocker is MERGE_PR.
    Otherwise, the blocker is decided by the last completed pre-PR autofix step.
    """
    current = state[BLOCKER]
    new_blocker = current
    fix_attempt_signals = FixAttemptSignal(state[FIX_ATTEMPT_SIGNALS])

    if state[STATUS] != IssueStatus.OPEN:
        new_blocker = IssueBlocker.NONE
    elif fix_attempt_signals & FixAttemptSignal.HAS_OPEN_PR:
        new_blocker = IssueBlocker.MERGE_PR
    else:
        match state[LAST_COMPLETED_AUTOFIX_STEP]:
            case (
                IssueAutofixStep.NONE | IssueAutofixStep.PR_CREATED | IssueAutofixStep.PR_ITERATION
            ):
                new_blocker = IssueBlocker.NONE
            case IssueAutofixStep.ROOT_CAUSE:
                new_blocker = IssueBlocker.APPROVE_ROOT_CAUSE
            case IssueAutofixStep.SOLUTION:
                new_blocker = IssueBlocker.APPROVE_PLAN
            case IssueAutofixStep.CODE_CHANGES:
                new_blocker = IssueBlocker.APPROVE_CODE_CHANGES

    if new_blocker != current:
        return emit(BLOCKER.value(new_blocker))
    return None


AGGREGATORS: list[Aggregator[GroupActionLogEntry]] = [
    track_views,
    track_status,
    track_assignment,
    track_root_cause,
    track_fix_attempt_signals,
    track_progress,
    track_last_completed_autofix_step,
    track_blocker,
]
