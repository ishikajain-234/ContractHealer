import copy
import json
import logging
import os
import re
from typing import Any, Optional

from langchain_core.language_models.chat_models import BaseChatModel

from app.agent.schema_analyzer import (
    analyze_schema_drift,
    build_actionable_plan,
    format_perceptions_text,
    synthesize_code_from_plan,
)

logger = logging.getLogger("contract_healer.llm")


def get_configured_llm() -> Optional[BaseChatModel]:
    """Retrieve an initialized ChatModel based on available environment variables.

    Supports OpenAI or Google Gemini. Returns None if no API keys are found.
    """
    openai_key = os.getenv("OPENAI_API_KEY")
    gemini_key = os.getenv("GEMINI_API_KEY")

    if openai_key:
        try:
            from langchain_openai import ChatOpenAI

            logger.info("Using OpenAI LLM (gpt-4o-mini) for schema healing agent.")
            return ChatOpenAI(model="gpt-4o-mini", temperature=0)
        except Exception as e:
            logger.warning("Failed to initialize ChatOpenAI: %s", e)

    if gemini_key:
        try:
            from langchain_google_genai import ChatGoogleGenerativeAI

            logger.info("Using Google Gemini LLM (gemini-2.5-flash) for schema healing agent.")
            return ChatGoogleGenerativeAI(model="gemini-2.5-flash", temperature=0)
        except Exception as e:
            logger.warning("Failed to initialize ChatGoogleGenerativeAI: %s", e)

    return None


def extract_code_block(text: str) -> str:
    """Extract Python code enclosed in markdown code blocks, or clean raw string."""
    pattern = r"```(?:python)?\s*([\s\S]*?)```"
    match = re.search(pattern, text)
    if match:
        return match.group(1).strip()
    return text.strip()


def heuristic_perceive(
    source_name: str,
    raw_payload: dict[str, Any],
    pydantic_error: str,
    target_schema: dict[str, Any],
) -> tuple[dict[str, Any], str]:
    """Generate structured schema drift analysis using intelligent schema diffing."""
    structured = analyze_schema_drift(raw_payload, target_schema, pydantic_error)
    formatted_text = format_perceptions_text(structured)
    return structured, formatted_text


def heuristic_plan(
    structured_perceptions: dict[str, Any],
    target_schema: dict[str, Any],
    previous_error: Optional[str] = None,
    retry_attempt: int = 1,
) -> tuple[list[dict[str, Any]], str]:
    """Generate structured, actionable transformation steps."""
    return build_actionable_plan(
        structured_perceptions=structured_perceptions,
        target_schema=target_schema,
        previous_error=previous_error,
        retry_attempt=retry_attempt,
    )


def heuristic_generate_adapter(
    source_name: str,
    raw_payload: dict[str, Any],
    target_schema: dict[str, Any],
    structured_plan: list[dict[str, Any]],
    previous_error: Optional[str] = None,
) -> str:
    """Synthesize clean, robust, defensive Python adapter code dynamically from plan.

    Format:
        def adapt_payload(data: dict) -> dict:
            ...
            return adapted
    """
    return synthesize_code_from_plan(
        source_name=source_name,
        raw_payload=raw_payload,
        target_schema=target_schema,
        structured_plan=structured_plan,
        previous_error=previous_error,
    )
