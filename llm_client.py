# llm_client.py
"""统一 LLM 对话调用辅助模块（兼容本地 Ollama 与云端桥接）。"""
from __future__ import annotations


def _load_default_ai_config() -> dict:
    try:
        from config import AI_CONFIG
        if isinstance(AI_CONFIG, dict):
            return AI_CONFIG
    except Exception:
        pass
    return {}


def _describe_backend(cfg: dict) -> str:
    try:
        from user_settings import describe_ai_backend
        return describe_ai_backend(cfg)
    except Exception:
        return cfg.get('model', 'LLM')


def format_ai_error(cfg: dict, exc: Exception) -> str:
    try:
        from user_settings import format_ai_error_hint
        return format_ai_error_hint(cfg, exc)
    except Exception:
        return f"AI 调用失败: {exc}"


def call_ai_chat(
    prompt: str,
    *,
    ai_config: dict | None = None,
    system_prompt: str | None = None,
    model: str | None = None,
    temperature: float | None = None,
    num_predict: int | None = None,
    max_tokens_key: str = 'num_predict',
    omit_max_tokens: bool = False,
    timeout: float | None = None,
    require_non_empty: bool = False,
) -> str:
    """发起一次聊天补全请求。在调用时动态导入 ollama 以兼容运行期桥接与单测 mock。"""
    import ollama

    cfg = ai_config if isinstance(ai_config, dict) else _load_default_ai_config()
    effective_model = model or cfg.get('model', 'qwen3.6:35b')
    effective_temp = cfg.get('temperature', 0.3) if temperature is None else temperature
    effective_max_tokens = cfg.get('max_tokens', 4000) if num_predict is None else num_predict
    base_url = cfg.get('base_url', 'http://localhost:11434')
    effective_timeout = cfg.get('timeout', 300) if timeout is None else timeout

    try:
        client = ollama.Client(host=base_url, timeout=effective_timeout)
    except TypeError:
        client = ollama.Client(host=base_url)

    messages = []
    if system_prompt:
        messages.append({"role": "system", "content": system_prompt})
    messages.append({"role": "user", "content": prompt})

    options = {"temperature": effective_temp}
    if not omit_max_tokens and effective_max_tokens is not None:
        options[max_tokens_key] = effective_max_tokens

    response = client.chat(
        model=effective_model,
        messages=messages,
        options=options,
    )
    content = (response.get('message') or {}).get('content') or ''
    if require_non_empty and not str(content).strip():
        raise RuntimeError("AI 返回内容为空")
    return content


def safe_get_ai_analysis(
    prompt: str,
    *,
    ai_config: dict | None = None,
    system_prompt: str | None = None,
    model: str | None = None,
    temperature: float | None = None,
    num_predict: int | None = None,
    max_tokens_key: str = 'num_predict',
    omit_max_tokens: bool = False,
    timeout: float | None = None,
    require_non_empty: bool = False,
    log_prefix: str = '',
    error_prefix: str = '',
) -> str:
    """带统一日志输出与友好错误提示兜底的 AI 调用入口。"""
    cfg = ai_config if isinstance(ai_config, dict) else _load_default_ai_config()
    try:
        print(f"{log_prefix}正在请求 {_describe_backend(cfg)}...")
        return call_ai_chat(
            prompt,
            ai_config=cfg,
            system_prompt=system_prompt,
            model=model,
            temperature=temperature,
            num_predict=num_predict,
            max_tokens_key=max_tokens_key,
            omit_max_tokens=omit_max_tokens,
            timeout=timeout,
            require_non_empty=require_non_empty,
        )
    except Exception as exc:
        print(f"{log_prefix}调用 {_describe_backend(cfg)} 时出错: {str(exc)}")
        return f"{error_prefix}{format_ai_error(cfg, exc)}"
