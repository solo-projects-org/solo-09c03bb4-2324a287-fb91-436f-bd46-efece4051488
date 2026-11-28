"""业务异常，由 FastAPI 统一转成 HTTP 响应。"""


class DomainError(Exception):
    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.message = message
        self.status = status
