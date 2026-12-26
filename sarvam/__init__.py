"""Sarvam AI API connectors: Extract, Prism, Translate, Dictate, 105B Chat, and Bulbul TTS."""

from .chat import chat_completion, chat_completion_stream, identify_language
from .client import SarvamAPIError, close_shared_http_client
from .dictate import transcribe_audio
from .extract import (
    DEFAULT_BILL_SCHEMA,
    STATEMENT_SCHEMA,
    extract_document,
    get_extract_results,
    get_extract_status,
    submit_extract_job,
)
from .prism import evaluate_prism
from .translate import translate_text
from .tts import text_to_speech

__all__ = [
    "SarvamAPIError",
    "DEFAULT_BILL_SCHEMA",
    "STATEMENT_SCHEMA",
    "submit_extract_job",
    "get_extract_status",
    "get_extract_results",
    "extract_document",
    "evaluate_prism",
    "translate_text",
    "transcribe_audio",
    "chat_completion",
    "identify_language",
    "text_to_speech",
]
