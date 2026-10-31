from celery import Celery

from app.core.config import settings

celery_app = Celery("biletflow", broker=settings.redis_url, include=["app.workers.tasks"])
celery_app.conf.update(
    task_always_eager=settings.celery_task_always_eager,
    task_eager_propagates=True,
    task_acks_late=True,
    task_serializer="json",
    timezone="UTC",
)
