from util.ErrorCodes import ErrorCodes
from task.buy_helpers import extract_order_id, is_create_success

REVIEW_CODES = {100016, 100017, 100034, 100039, 100041, 100044, 412}
EXISTING = {100003, 100048, 100079}


def requires_review(result, *, creating):
    try:
        code = int(result.get("errno", result.get("code")))
    except (AttributeError, TypeError, ValueError, OverflowError):
        return True
    if code in EXISTING:
        return not creating
    if code in REVIEW_CODES or code not in ErrorCodes.MESSAGES:
        return True
    if creating and code == 0:
        return not is_create_success(result, code) or not extract_order_id(result)
    return False
