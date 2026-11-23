import json
import logging
from datetime import UTC, datetime

logger = logging.getLogger("uvicorn.error.curl_uploader")


def operation(action: str, result: str, **fields: str | int) -> None:
    details = {
        "time": datetime.now(UTC).isoformat(),
        "action": action,
        "result": result,
        **fields,
    }
    logger.log(
        logging.INFO if result == "ok" else logging.WARNING,
        "%s",
        json.dumps(details, ensure_ascii=False),
    )
