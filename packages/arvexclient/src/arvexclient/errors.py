"""Errors for the independent HTTP client and its local tools."""


class ArvexError(Exception):
    """An Arvex operation could not be completed."""


class ClientError(ArvexError):
    """An HTTP request, client configuration, or server response failed."""
