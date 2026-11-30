class BBError(Exception):
    """Base error for the BB framework."""


class BudgetExceeded(BBError):
    """A run exceeded one of its hard budgets."""


class RunTimeout(BBError):
    """A run did not reach idle before its deadline."""


class EngineContractError(BBError):
    """An engine produced output that violates its output contract."""


class ToolContractError(BBError):
    """A tool call or tool result violated its Pydantic contract."""


class ToolNotAllowed(BBError):
    """A tool was called without authorization (whitelist / approval)."""


class MCPToolError(BBError):
    """An MCP tool call failed at the transport or server level."""