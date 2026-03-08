"""
LLMプロバイダーファクトリ

config.PROVIDER の値に応じてプロバイダーインスタンスを返す。
"""

import config
from .base import LLMProvider
from .anthropic import AnthropicProvider
from .openai import OpenAIProvider


def get_provider() -> LLMProvider:
    """設定に基づいてLLMプロバイダーを返す"""
    if config.PROVIDER == "openai":
        return OpenAIProvider()
    return AnthropicProvider()


__all__ = ["LLMProvider", "AnthropicProvider", "OpenAIProvider", "get_provider"]
