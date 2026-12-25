"""Worker process entrypoint:  python -m app.ingestion.worker"""

from __future__ import annotations

import logging

from app.config import get_settings
from app.context.engine import get_context_engine
from app.db import create_all, session_factory
from app.ingestion.queue import RedisQueue


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    s = get_settings()
    create_all()
    with session_factory()() as db:
        get_context_engine().warm_from_db(db)
    RedisQueue(s.redis_url).work_forever()


if __name__ == "__main__":
    main()
