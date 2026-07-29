from datetime import datetime
from enum import IntFlag, StrEnum

from sentry.issues.derived.framework import DateTimeCodec, EnumCodec, Feature, OptionalCodec
from sentry.issues.progress_state import IssueProgressState
from sentry.types.group import IssueAutofixStep, IssueBlocker


class IssueStatus(StrEnum):
    OPEN = "open"
    CLOSED = "closed"


# Number of times this issue has been viewed. Not important, mostly here for demonstration purposes.
VIEW_COUNT = Feature[int]("view_count", default=0)

# Status of the issue based on the log.
STATUS = Feature[IssueStatus](
    "status", default=IssueStatus.OPEN, codec=EnumCodec(IssueStatus), version=1
)

# The current Progress of the issue.
PROGRESS = Feature[IssueProgressState | None](
    "progress",
    default=IssueProgressState.IDENTIFIED,
    codec=OptionalCodec(EnumCodec(IssueProgressState)),
    version=2,
)

# The last time the progress state changed.
LAST_PROGRESSED_AT = Feature[datetime | None](
    "last_progressed_at", default=None, codec=OptionalCodec(DateTimeCodec()), version=1
)


class FixAttemptSignal(IntFlag):
    """Bounded facts about fix attempts that affect issue progress."""

    NONE = 0
    HAS_OPEN_PR = 1 << 0
    HAS_FAILED_AUTOMATED_FIX = 1 << 1


# Exact PR history remains in PullRequest and GroupActionLogEntry rather than
# accumulating in this fixed-size bitmask.
FIX_ATTEMPT_SIGNALS = Feature[int]("fix_attempt_signals", default=int(FixAttemptSignal.NONE))

# Whether the issue currently has an assignee.
IS_ASSIGNED = Feature[bool]("is_assigned", default=False)

# Whether the issue has a root cause identified.
HAS_ROOT_CAUSE = Feature[bool]("has_root_cause", default=False)

# The furthest autofix step the issue has reached, from the latest completed
LAST_COMPLETED_AUTOFIX_STEP = Feature[IssueAutofixStep](
    "last_completed_autofix_step", default=IssueAutofixStep.NONE, codec=EnumCodec(IssueAutofixStep)
)

# The current action blocking the issue's progress toward resolution.
BLOCKER = Feature[IssueBlocker]("blocker", default=IssueBlocker.NONE, codec=EnumCodec(IssueBlocker))
