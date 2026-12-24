"""Error types with stable codes."""


SYNTHETIC_DATA_WARNING = (
    "SYNTHETIC_DATA: current source is synthetic fixture and does not represent real market data"
)

ACTIONS_MISSING_WARNING = (
    "ACTIONS_MISSING: no corporate actions for this universe; dividends and splits are ignored, "
    "so ex-dividend drops may distort weights"
)


class InvVolError(Exception):
    def __init__(self, code: str, message: str) -> None:
        self.code = code
        self.message = message
        super().__init__(f"{code}: {message}")


def fail(code: str, message: str) -> None:
    raise InvVolError(code, message)
