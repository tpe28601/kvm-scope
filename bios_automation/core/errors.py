"""統一錯誤類型：CLI／Web／MCP 共用錯誤碼（大寫底線）。"""


class ToolError(Exception):
    def __init__(self, code, message, http=400):
        super().__init__(message)
        self.code = code
        self.message = message
        self.http = http

    def to_dict(self):
        return {"code": self.code, "message": self.message}
