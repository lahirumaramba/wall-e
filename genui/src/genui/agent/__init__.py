"""Agentic UI synthesis: Gemini structured output with deterministic fallback."""

from genui.agent.fallback import compose_fallback, resolve_auto_mode
from genui.agent.synthesizer import AudioInputError, SynthesisResult, synthesize_ui

__all__ = [
    "AudioInputError",
    "SynthesisResult",
    "compose_fallback",
    "resolve_auto_mode",
    "synthesize_ui",
]
