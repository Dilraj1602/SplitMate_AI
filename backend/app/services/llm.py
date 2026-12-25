"""Shared entry points for SplitMate's Ollama model calls."""

from langchain_ollama import ChatOllama

from backend.app.config import settings


def get_model():
    if settings.ai_provider.lower() != "ollama":
        raise RuntimeError("The configured AI provider is not supported.")
    return ChatOllama(base_url=settings.ollama_base_url, model=settings.ollama_model,
                      temperature=settings.ai_temperature, timeout=settings.ai_timeout_seconds,
                      num_predict=512, validate_model_on_init=False)


def generate(messages):
    """Invoke the configured model and return its LangChain message."""
    return get_model().invoke(messages)


def generate_structured(messages, schema):
    """Return a schema-validated response using the existing retry policy."""
    model = get_model().with_structured_output(schema).with_retry(
        stop_after_attempt=max(1, settings.ai_max_retries + 1)
    )
    return model.invoke(messages)
