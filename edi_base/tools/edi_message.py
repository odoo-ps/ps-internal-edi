# Part of Odoo. See LICENSE file for full copyright and licensing details.
from dataclasses import dataclass, field

from odoo.exceptions import UserError


# the server is unavailable (overloaded, restarting, behind a gateway): not the fault of the request
TRANSIENT_STATUSES = (408, 429, 502, 503, 504)


class EdiTransportError(Exception):
    """Raised when the remote system cannot be reached or refuses a request.

    ``raw`` holds what the remote system answered, if anything (e.g. an HTTP error body),
    so that it can be stored for troubleshooting. ``status`` is the HTTP status of the answer, if
    any: without status (no answer, timeout) or with a status saying the server is unavailable (408,
    429, 502, 503, 504), the error is transient: the data is sent again later, without counting it as
    an attempt, and the integration pauses after too many in a row. Any other status (500 included:
    the request may be what makes the server fail) counts an attempt.
    """

    def __init__(self, message, raw=None, *, status=None):
        super().__init__(message)
        self.raw = raw
        self.status = status

    @property
    def transient(self):
        return self.status is None or self.status in TRANSIENT_STATUSES

    @property
    def critical(self):
        """The remote system refuses the credentials or the access: retrying cannot help until the connection is
        fixed, the records go to error right away."""
        return self.status in (401, 403)


class EdiConfigurationError(UserError):
    """The integration is not configured correctly (e.g. its mapper returns an invalid todo): retrying cannot help
    until it is fixed, the records go to error right away."""

    critical = True


class EdiFormatError(ValueError):
    """Raised when received data cannot be parsed, or data cannot be serialized, in the format of an integration.

    ``raw`` holds the faulty data, if any, so that it can be stored for troubleshooting.
    """

    def __init__(self, message, raw=None):
        super().__init__(message)
        self.raw = raw


@dataclass
class EdiMessage:
    """A unit of data exchanged with the remote system, independent of the transport.

    :param name: human readable name (file name, endpoint, ...)
    :param raw: the data as received, as bytes: parsing it is the job of the integration (its parser)
    :param ref: transport-specific locator (remote file path, URL, ...), used to acknowledge it
    :param meta: transport-specific extra information (HTTP status/headers, file size, ...)
    """

    name: str
    raw: bytes
    ref: str = ""
    meta: dict = field(default_factory=dict)
