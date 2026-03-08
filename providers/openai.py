"""
OpenAI プロバイダー

必要な環境変数:
  OPENAI_API_KEY
"""

import os
from openai import OpenAI as _OpenAI

import config
from .base import LLMProvider


class OpenAIProvider(LLMProvider):
    def __init__(self) -> None:
        self._client = _OpenAI(api_key=os.environ.get("OPENAI_API_KEY"))

    def _call(self, system_prompt: str, user_message: str) -> str:
        response = self._client.chat.completions.create(
            model=config.MODEL,
            max_tokens=config.MAX_TOKENS,
            messages=[
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_message},
            ],
        )
        return response.choices[0].message.content
