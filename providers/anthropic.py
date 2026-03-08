"""
Anthropic (Claude) プロバイダー

必要な環境変数:
  ANTHROPIC_API_KEY
"""

import os
import anthropic as _anthropic

import config
from .base import LLMProvider


class AnthropicProvider(LLMProvider):
    def __init__(self) -> None:
        self._client = _anthropic.Anthropic(api_key=os.environ.get("ANTHROPIC_API_KEY"))

    def _call(self, system_prompt: str, user_message: str) -> str:
        response = self._client.messages.create(
            model=config.MODEL,
            max_tokens=config.MAX_TOKENS,
            system=system_prompt,
            messages=[{"role": "user", "content": user_message}],
        )
        return response.content[0].text
