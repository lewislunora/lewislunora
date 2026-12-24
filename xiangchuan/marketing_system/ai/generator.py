import logging

from .. import config as cfg
from ..database import fetch_one
from .groq_retry import BUSY_MESSAGE, call_with_retry

logger = logging.getLogger(__name__)


def _groq_kwargs():
    """每次呼叫時讀設定，讓站內金庫（vault hydrate）調整後立即生效。"""
    try:
        max_tokens = int(cfg.GROQ_MAX_TOKENS)
    except (TypeError, ValueError):
        max_tokens = 1024
    max_tokens = max(128, min(max_tokens, 2048))
    return {
        "model": str(cfg.GROQ_MODEL or "openai/gpt-oss-120b"),
        "max_tokens": max_tokens,
        "timeout": 20,  # 模型卡住時不要讓請求一直掛著
    }


class AIContentGenerator:
    def __init__(self, max_retries: int = 3):
        self.max_retries = max_retries
        self.client = None
        if cfg.GROQ_API_KEY:
            try:
                from groq import Groq
                self.client = Groq(api_key=cfg.GROQ_API_KEY)
            except Exception as e:
                logger.warning("Groq init failed: %s", type(e).__name__)

    def is_available(self):
        return self.client is not None

    def generate(self, template_name, variables=None):
        if not self.is_available():
            return "⚠️ Groq API 未設定或額度已用盡。"

        variables = variables or {}
        prompt = variables.get("prompt", "")
        if not prompt:
            template = fetch_one(
                "SELECT prompt_template FROM ai_templates WHERE name=?",
                [template_name]
            )
            if not template:
                return f"❌ 找不到模板: {template_name}"
            prompt = template["prompt_template"].format(**variables)

        result = call_with_retry(
            lambda: self.client.chat.completions.create(
                messages=[{"role": "user", "content": prompt}],
                **_groq_kwargs(),
            ),
            max_retries=self.max_retries,
        )
        return result if result else BUSY_MESSAGE

    def generate_for_platforms(self, topic, platforms, language="zh-TW", style="專業"):
        if not self.is_available():
            return self._fallback_content(topic, platforms, language)

        results = {}
        for platform in platforms:
            prompt = (
                f"以{language}寫一篇關於「{topic}」的{platform}貼文。\n"
                f"語氣：{style}\n"
                f"要求：適合{platform}平台風格，開頭要吸引人，結尾加CTA。"
            )
            result = call_with_retry(
                lambda p=prompt: self.client.chat.completions.create(
                    messages=[{"role": "user", "content": p}],
                    **_groq_kwargs(),
                ),
                max_retries=self.max_retries,
            )
            results[platform] = result or self._single_fallback(topic, platform, language)
        return results

    def _fallback_content(self, topic, platforms, language):
        results = {}
        for platform in platforms:
            results[platform] = self._single_fallback(topic, platform, language)
        return results

    def _single_fallback(self, topic, platform, language):
        return (
            f"【{topic}】- {platform.upper()} 貼文\n\n"
            f"📌 {topic} 是現在最值得關注的趨勢。\n\n"
            f"無論你是剛起步還是想升級，現在就是最佳時機。\n\n"
            f"👉 了解更多：https://lewislunora.github.io/lewislunora/product/\n\n"
            f"#{topic.replace(' ', '')} #AI行銷 #自動化"
        )


# 全站共用同一個 client，避免重複初始化（API / bot / ai_tools 都用它）
ai_generator = AIContentGenerator()
