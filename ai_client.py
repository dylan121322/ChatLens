"""
AI API 客户端 — 统一的 AI 调用抽象层

支持的提供商：
- OpenAI / Claude / DeepSeek / Ollama / 自定义
"""

import json
import os
import re
import ssl
from pathlib import Path

# 使用 certifi 提供的 CA 证书包，解决 macOS Python SSL 证书问题
try:
    import certifi
    _SSL_CONTEXT = ssl.create_default_context(cafile=certifi.where())
except ImportError:
    _SSL_CONTEXT = ssl.create_default_context()


class AIClient:
    """统一的 AI API 客户端"""

    PROVIDERS = {
        "openai": {
            "name": "OpenAI",
            "default_base": "https://api.openai.com/v1",
            "default_model": "gpt-4o",
        },
        "claude": {
            "name": "Claude",
            "default_base": "https://api.anthropic.com/v1",
            "default_model": "claude-sonnet-4-6-20250514",
        },
        "deepseek": {
            "name": "DeepSeek",
            "default_base": "https://api.deepseek.com/v1",
            "default_model": "deepseek-chat",
        },
        "ollama": {
            "name": "Ollama (本地)",
            "default_base": "http://localhost:11434/v1",
            "default_model": "qwen2.5:7b",
        },
        "custom": {
            "name": "自定义",
            "default_base": "",
            "default_model": "",
        },
    }

    def __init__(
        self,
        provider: str = "openai",
        api_key: str = None,
        base_url: str = None,
        model: str = None,
    ):
        """
        Args:
            provider: 提供商 (openai / claude / deepseek / ollama / custom)
            api_key: API Key。如不提供，按以下顺序查找：
                     1. 环境变量 (OPENAI_API_KEY / ANTHROPIC_API_KEY / DEEPSEEK_API_KEY)
                     2. 本地 config.json
            base_url: API Base URL，默认根据 provider 自动设置
            model: 模型名称，默认根据 provider 自动设置
        """
        if provider not in self.PROVIDERS:
            raise ValueError(f"不支持的提供商: {provider}。可用: {list(self.PROVIDERS.keys())}")

        self.provider = provider
        provider_info = self.PROVIDERS[provider]

        # 自动检测 API Key
        if api_key is None:
            api_key = self._auto_detect_key(provider)

        self.api_key = api_key
        self.base_url = base_url or provider_info["default_base"]
        self.model = model or provider_info["default_model"]

    def _auto_detect_key(self, provider: str) -> str:
        """自动检测 API Key"""
        # 1. 环境变量
        env_map = {
            "openai": "OPENAI_API_KEY",
            "claude": "ANTHROPIC_API_KEY",
            "deepseek": "DEEPSEEK_API_KEY",
        }
        env_var = env_map.get(provider)
        if env_var:
            key = os.environ.get(env_var, "")
            if key:
                return key

        # 2. 本地 config.json
        config_path = Path(__file__).parent / "config.json"
        if config_path.exists():
            try:
                with open(config_path) as f:
                    cfg = json.load(f)
                key = cfg.get(f"{provider}_api_key", "")
                if key:
                    return key
            except Exception:
                pass

        return ""

    def chat(
        self,
        messages: list[dict],
        temperature: float = 0.1,
        max_tokens: int = 4096,
        stream: bool = False,
    ) -> dict:
        """
        发送聊天请求。

        Args:
            messages: [{"role": "system"|"user"|"assistant", "content": "..."}]
            temperature: 温度参数 (0-2)
            max_tokens: 最大输出 token
            stream: 是否流式输出（暂不支持，预留）

        Returns:
            {"content": "AI 回复文本", "usage": {"input": 123, "output": 456}}
        """
        if self.provider == "claude":
            return self._chat_claude(messages, temperature, max_tokens)
        else:
            return self._chat_openai_compatible(messages, temperature, max_tokens)

    def _chat_openai_compatible(
        self, messages: list[dict], temperature: float, max_tokens: int
    ) -> dict:
        """OpenAI 兼容接口（OpenAI / DeepSeek / Ollama / 自定义）"""
        import urllib.request
        import urllib.error

        url = f"{self.base_url.rstrip('/')}/chat/completions"

        body = {
            "model": self.model,
            "messages": messages,
            "temperature": temperature,
            "max_tokens": max_tokens,
        }

        req = urllib.request.Request(
            url,
            data=json.dumps(body).encode("utf-8"),
            headers={
                "Content-Type": "application/json",
                "Authorization": f"Bearer {self.api_key}",
            },
            method="POST",
        )

        try:
            with urllib.request.urlopen(req, timeout=120, context=_SSL_CONTEXT) as resp:
                result = json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            error_body = e.read().decode("utf-8", errors="replace")
            raise RuntimeError(f"AI API 错误 ({e.code}): {error_body[:500]}")
        except urllib.error.URLError as e:
            raise RuntimeError(f"无法连接到 AI API: {e.reason}")

        content = result["choices"][0]["message"]["content"]
        usage = result.get("usage", {})

        return {
            "content": content,
            "usage": {
                "input": usage.get("prompt_tokens", 0),
                "output": usage.get("completion_tokens", 0),
            },
        }

    def _chat_claude(
        self, messages: list[dict], temperature: float, max_tokens: int
    ) -> dict:
        """Anthropic Claude Messages API"""
        import urllib.request
        import urllib.error

        url = f"{self.base_url.rstrip('/')}/messages"

        # 提取 system prompt
        system = ""
        user_messages = []
        for m in messages:
            if m["role"] == "system":
                system = m["content"]
            else:
                user_messages.append(m)

        body = {
            "model": self.model,
            "max_tokens": max_tokens,
            "temperature": temperature,
            "messages": user_messages,
        }
        if system:
            body["system"] = system

        req = urllib.request.Request(
            url,
            data=json.dumps(body).encode("utf-8"),
            headers={
                "Content-Type": "application/json",
                "x-api-key": self.api_key,
                "anthropic-version": "2023-06-01",
            },
            method="POST",
        )

        try:
            with urllib.request.urlopen(req, timeout=120, context=_SSL_CONTEXT) as resp:
                result = json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            error_body = e.read().decode("utf-8", errors="replace")
            raise RuntimeError(f"Claude API 错误 ({e.code}): {error_body[:500]}")
        except urllib.error.URLError as e:
            raise RuntimeError(f"无法连接到 Claude API: {e.reason}")

        content = result["content"][0]["text"]
        usage = result.get("usage", {})

        return {
            "content": content,
            "usage": {
                "input": usage.get("input_tokens", 0),
                "output": usage.get("output_tokens", 0),
            },
        }

    @staticmethod
    def extract_json(text: str) -> dict:
        """
        从 AI 回复中提取 JSON 对象。
        处理 AI 可能包裹在 ```json ... ``` 中的情况。
        """
        # 尝试直接解析
        try:
            return json.loads(text)
        except json.JSONDecodeError:
            pass

        # 尝试从 markdown 代码块中提取
        match = re.search(r"```(?:json)?\s*\n?(.*?)\n?```", text, re.DOTALL)
        if match:
            try:
                return json.loads(match.group(1))
            except json.JSONDecodeError:
                pass

        # 尝试找到第一个 { ... } 块
        match = re.search(r"\{.*\}", text, re.DOTALL)
        if match:
            try:
                return json.loads(match.group(0))
            except json.JSONDecodeError:
                pass

        raise ValueError(f"无法从 AI 回复中提取 JSON:\n{text[:500]}")


if __name__ == "__main__":
    # 快速测试：列出可用提供商
    print("可用 AI 提供商:")
    for pid, pinfo in AIClient.PROVIDERS.items():
        print(f"  {pid}: {pinfo['name']} ({pinfo['default_model']})")
