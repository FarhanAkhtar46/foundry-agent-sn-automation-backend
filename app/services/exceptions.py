class AutomationError(Exception):
    pass


class ExternalServiceError(AutomationError):
    pass


class ExternalServiceDisabledError(ExternalServiceError):
    pass


class PolicyDeniedError(AutomationError):
    pass


class ResourceNotFoundError(AutomationError):
    pass
