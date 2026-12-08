"""Custom exceptions for TraxJourney application."""


class TraxJourneyException(Exception):
    """Base exception for TraxJourney."""

    pass


class ConfigurationError(TraxJourneyException):
    """Raised when configuration is invalid or missing."""

    pass


class AuthenticationError(TraxJourneyException):
    """Raised when authentication fails."""

    pass


class APIError(TraxJourneyException):
    """Raised when Strava API returns an error."""

    pass


class RateLimitError(APIError):
    """Raised when the app's own Strava quota window is full.

    A subclass of APIError so the existing app-level handler still maps it to a
    502 "integration temporarily unavailable" — the client-facing outcome is the
    same, but no request is sent to Strava at all.
    """

    pass


class QuotaExceeded(TraxJourneyException):
    """Raised when an action would push a user past their plan's limits.

    Carries the numbers so the API handler can turn it into a 402 the client can
    render ("2 of 1 trips used") without a second round trip.
    """

    def __init__(self, message: str, *, plan: str, limit: int | None,
                 used: int, resource: str, needed: int | None = None,
                 subscribed: bool | None = None,
                 account_id: int | None = None):
        super().__init__(message)
        self.plan = plan
        self.limit = limit
        self.used = used
        # "projects" | "storage" | "trip_days" | "videos" | "video_height"
        self.resource = resource
        # What the refused action would have needed. Lets the client recommend
        # the cheapest plan that actually covers it, rather than the priciest.
        self.needed = needed if needed is not None else used
        # Whether the account has a live subscription in any store (#718), so
        # the client knows to offer a plan change rather than a checkout:
        # during a trial ``plan`` is not what the account pays for. None when
        # the raiser does not say; the 402 then leaves the field out.
        self.subscribed = subscribed
        # The account whose plan was measured (#716): the trip owner's for trip
        # data, the caller's for a new trip or a video. The client compares it
        # with its own id to tell a limit it can lift from someone else's. None
        # when the raiser does not say; the 402 then leaves the field out.
        self.account_id = account_id


class AccountDeletionRefused(TraxJourneyException):
    """An account cannot be deleted yet; nothing has been removed (issue #429).

    Raised when the account's paid plan could not be cancelled at the payment
    provider. Deleting anyway would leave a subscription charging someone who
    no longer has an account to cancel it from. The message is user-facing.
    """

    def __init__(self, message: str, *, status_code: int, code: str):
        super().__init__(message)
        self.status_code = status_code
        self.code = code


class TokenError(TraxJourneyException):
    """Raised when token management fails."""

    pass


class ValidationError(TraxJourneyException):
    """Raised when data validation fails."""

    pass


class ExportError(TraxJourneyException):
    """Raised when export operation fails."""

    pass


class GPXError(TraxJourneyException):
    """Raised when GPX processing fails."""

    pass
