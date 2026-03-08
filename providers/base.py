"""
LLMプロバイダーの抽象基底クラス

リトライロジック（Exponential backoff）が組み込まれており、
サブクラスは _call() を実装するだけでよい。

新しいプロバイダーを追加する手順:
  1. このクラスを継承した新クラスを providers/ 以下に作成
  2. _call() メソッドを実装
  3. providers/__init__.py の get_provider() に分岐を追加
"""

import logging
import time
from abc import ABC, abstractmethod

logger = logging.getLogger(__name__)


class LLMProvider(ABC):
    """LLMプロバイダーの共通インターフェース（リトライ付き）"""

    max_retries: int = 3
    retry_wait_base: float = 2.0  # seconds (exponential: 2^attempt)

    def call(self, system_prompt: str, user_message: str) -> str:
        """
        リトライ付きで LLM を呼び出す。
        一時的なエラー（429, 503 等）は自動でリトライする。
        """
        last_exc: Exception | None = None
        for attempt in range(self.max_retries):
            try:
                return self._call(system_prompt, user_message)
            except Exception as e:
                last_exc = e
                if attempt < self.max_retries - 1:
                    wait = self.retry_wait_base ** attempt
                    logger.warning(
                        "LLM呼び出し失敗 (attempt %d/%d): %s — %ds 後にリトライ",
                        attempt + 1, self.max_retries, e, wait,
                    )
                    time.sleep(wait)
                else:
                    logger.error("LLM呼び出し失敗（リトライ上限）: %s", e)
        raise last_exc  # type: ignore[misc]

    @abstractmethod
    def _call(self, system_prompt: str, user_message: str) -> str:
        """実際のAPI呼び出し。サブクラスで実装する。"""
        ...
