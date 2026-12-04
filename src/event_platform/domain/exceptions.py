"""领域层异常。"""


class DomainError(Exception):
    """领域错误基类。"""


class EventNotFound(DomainError):
    def __init__(self, event_id: int) -> None:
        super().__init__(f"event {event_id} not found")
        self.event_id = event_id


class InvalidTransition(DomainError):
    def __init__(self, event_id: int, action: str, status: str) -> None:
        super().__init__(f"cannot {action} on event {event_id} in status {status}")


class UnknownEventType(DomainError):
    def __init__(self, type_code: str) -> None:
        super().__init__(f"unknown event type: {type_code}")
        self.type_code = type_code


class VerdictConflict(DomainError):
    """同一用户对同一事件的重复投票（唯一约束兜底触发）。"""
