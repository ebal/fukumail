"""Errors that mean "the request itself is wrong", shared by the mail code (which has no
web framework) and the API, which answers them with 400 and the message."""


class BadInput(ValueError):
    """Input FukuMail refuses before it reaches a mail server: a search that is too large,
    or a value with a line break where the protocol can't carry one."""
