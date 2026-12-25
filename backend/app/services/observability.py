"""Optional Langfuse observations containing operational metadata only."""

import logging
from contextlib import contextmanager
from functools import lru_cache

from backend.app.config import settings

log = logging.getLogger(__name__)


@lru_cache(maxsize=1)
def get_tracer():
    if not settings.langfuse_enabled or not settings.langfuse_public_key or not settings.langfuse_secret_key:
        return None
    try:
        from langfuse import Langfuse

        return Langfuse(public_key=settings.langfuse_public_key,
                        secret_key=settings.langfuse_secret_key,
                        base_url=settings.langfuse_base_url)
    except Exception as exc:
        log.warning("Langfuse initialization failed: %s", type(exc).__name__)
        return None


@contextmanager
def observe(name: str, *, as_type: str = "span", **attributes):
    tracer = get_tracer()
    if tracer is None:
        yield None
        return
    try:
        manager = tracer.start_as_current_observation(name=name, as_type=as_type, **attributes)
        observation = manager.__enter__()
    except Exception as exc:
        log.warning("Langfuse observation failed: %s", type(exc).__name__)
        yield None
        return
    try:
        yield observation
    except Exception as exc:
        try:
            observation.update(level="ERROR", status_message=type(exc).__name__)
        except Exception:
            pass
        raise
    finally:
        try:
            manager.__exit__(None, None, None)
        except Exception as exc:
            log.warning("Langfuse observation close failed: %s", type(exc).__name__)


def flush_traces():
    tracer = get_tracer()
    if tracer is not None:
        try:
            tracer.flush()
        except Exception as exc:
            log.warning("Langfuse flush failed: %s", type(exc).__name__)
