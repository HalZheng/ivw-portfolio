"""Error types with stable codes."""


SYNTHETIC_DATA_WARNING = (
    "SYNTHETIC_DATA: 当前使用合成测试数据，不代表真实行情，不能用于实盘决策"
)


class InvVolError(Exception):
    def __init__(self, code: str, message: str) -> None:
        self.code = code
        self.message = message
        super().__init__(f"{code}: {message}")


def fail(code: str, message: str) -> None:
    raise InvVolError(code, message)
