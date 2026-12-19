"""Entrypoint for the standalone RQ worker process (run via
`python -m app.worker.run_worker`). Bounded concurrency: run multiple worker
processes/containers if more throughput is needed, rather than unbounded
threads in one process — this keeps each worker's DB pool small and
predictable."""

from rq import Worker

from app.logging_conf import configure_logging, get_logger
from app.worker.queue import get_redis, QUEUE_NAME

logger = get_logger("worker")


def main() -> None:
    configure_logging()
    redis_conn = get_redis()
    worker = Worker([QUEUE_NAME], connection=redis_conn)
    logger.info("worker_starting", queue=QUEUE_NAME)
    worker.work(with_scheduler=True)


if __name__ == "__main__":
    main()
