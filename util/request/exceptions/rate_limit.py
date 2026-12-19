class BiliRateLimitError(RuntimeError):
    def __init__(self, message: str, *, response=None, code=429):
        super().__init__(message)
        self.response = response
        self.code = code
