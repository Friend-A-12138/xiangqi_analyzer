"""日志脱敏：敏感键的值一律打码（如 ab****89）

覆盖场景：
- 配置字典/JSON 形式：{'auth_token': 'abc...', 'password': '...'}
- key=value / key: value 形式：auth_token=abc...、password: ...
- 递归的 dict/list 结构（mask_sensitive）

用法：
    from src.log_redaction import install_log_redaction
    install_log_redaction()   # 给当前所有日志 handler 安装过滤器（幂等）

过滤器作用于 handler 层，因此子 logger 通过 propagate 写出的记录也会被脱敏。
"""

import logging
import re
from typing import Any, Dict, List

# 需要脱敏的键（比较时忽略大小写，并把 - 视为 _）
SENSITIVE_KEYS = {
    'auth_token', 'authtoken', 'access_token', 'refresh_token', 'client_secret',
    'secret', 'password', 'passwd', 'api_key', 'apikey', 'token',
}

# 按长键优先匹配，避免 token 抢先匹配 auth_token 等
_KEY_PATTERN = (r'(?:auth[_-]?token|authtoken|access[_-]?token|refresh[_-]?token|'
                r'client[_-]?secret|secret|password|passwd|api[_-]?key|apikey|token)')

_QUOTED_RE = re.compile(
    r'(?i)(?P<key>\b' + _KEY_PATTERN + r'\b)(?P<sep>[\'"]?\s*[:=]\s*)'
    r'(?P<quote>[\'"])(?P<value>[^\'"]*)(?P=quote)')

_UNQUOTED_RE = re.compile(
    r'(?i)(?P<key>\b' + _KEY_PATTERN + r'\b)(?P<sep>[\'"]?\s*[:=]\s*)'
    r'(?P<value>[^\s,\'\"}\])]+)')


def _is_sensitive_key(key: Any) -> bool:
    normalized = str(key).strip().strip('\'"').lower().replace('-', '_')
    return normalized in SENSITIVE_KEYS


def mask_secret(value: Any) -> str:
    """把敏感值打码：保留首尾各 2 位，如 abcdef123456 -> ab****56"""
    if value is None:
        return ''
    text = str(value)
    if not text:
        return ''
    if len(text) <= 4:
        return '****'
    if len(text) <= 6:
        return text[0] + '****' + text[-1]
    return text[:2] + '****' + text[-2:]


def mask_sensitive_text(text: Any) -> str:
    """对一段日志文本中的敏感键值打码"""
    if text is None:
        return ''
    if not isinstance(text, str):
        text = str(text)

    def _replace_quoted(match):
        return (match.group('key') + match.group('sep') + match.group('quote')
                + mask_secret(match.group('value')) + match.group('quote'))

    def _replace_unquoted(match):
        return (match.group('key') + match.group('sep')
                + mask_secret(match.group('value')))

    text = _QUOTED_RE.sub(_replace_quoted, text)
    text = _UNQUOTED_RE.sub(_replace_unquoted, text)
    return text


def mask_sensitive(value: Any) -> Any:
    """递归给 dict/list 里的敏感键值打码；字符串按文本规则打码"""
    if isinstance(value, dict):
        result: Dict[str, Any] = {}
        for key, item in value.items():
            if _is_sensitive_key(key):
                result[key] = mask_secret(item)
            else:
                result[key] = mask_sensitive(item)
        return result
    if isinstance(value, (list, tuple)):
        return [mask_sensitive(item) for item in value]
    if isinstance(value, str):
        return mask_sensitive_text(value)
    return value


class SecretMaskingFilter(logging.Filter):
    """logging.Filter：把记录中的敏感键值替换为打码形式"""

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            message = record.getMessage()
            masked = mask_sensitive_text(message)
            if masked != message:
                record.msg = masked
                record.args = None
        except Exception:
            # 脱敏失败绝不阻断日志本身
            pass
        return True


def install_log_redaction(logger: logging.Logger = None) -> int:
    """给 logger 的所有 handler 安装脱敏过滤器（幂等）

    Args:
        logger: 目标 logger，默认 root logger

    Returns:
        int: 本次新安装过滤器的 handler 数量
    """
    target = logger or logging.getLogger()
    installed = 0
    for handler in target.handlers:
        if not any(isinstance(f, SecretMaskingFilter) for f in handler.filters):
            handler.addFilter(SecretMaskingFilter())
            installed += 1
    return installed
