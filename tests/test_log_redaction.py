"""日志脱敏单元测试"""
import io
import logging

import pytest

from src.log_redaction import (SENSITIVE_KEYS, SecretMaskingFilter,
                               install_log_redaction, mask_secret,
                               mask_sensitive, mask_sensitive_text)


def test_mask_secret_keeps_edges():
    assert mask_secret('abcdef123456') == 'ab****56'
    assert mask_secret('ab') == '****'
    assert mask_secret('abcd') == '****'
    assert mask_secret('abcde') == 'a****e'
    assert mask_secret('') == ''
    assert mask_secret(None) == ''


def test_mask_text_dict_style():
    text = "{'auth_token': 'secret123456', 'region': 'ap', 'password': 'hunter2'}"
    masked = mask_sensitive_text(text)

    assert 'secret123456' not in masked
    assert 'hunter2' not in masked
    assert "'region': 'ap'" in masked
    assert 'se****56' in masked
    assert 'hu****r2' in masked


def test_mask_text_json_style():
    text = '{"authtoken": "ngrokTokenAbCd1234", "enable_tunnel": false}'
    masked = mask_sensitive_text(text)

    assert 'ngrokTokenAbCd1234' not in masked
    assert 'ng****34' in masked
    assert '"enable_tunnel": false' in masked


def test_mask_text_key_value_style():
    assert 'to****34' not in mask_sensitive_text('token=abcdef1234')
    masked = mask_sensitive_text('token=abcdef1234 region=ap')
    assert 'abcdef1234' not in masked
    assert 'ab****34' in masked and 'region=ap' in masked

    assert 'abcdef1234' not in mask_sensitive_text('password: abcdef1234')
    assert 'abcdef1234' not in mask_sensitive_text('client_secret=abcdef1234')


def test_mask_text_does_not_touch_non_sensitive_keys():
    text = 'max_tokens=100 tokenizer=bert tokens=5 region=ap'
    assert mask_sensitive_text(text) == text


def test_mask_sensitive_recursive():
    config = {
        'tunnel_type': 'ngrok',
        'tunnel_config': {'auth_token': 'abcdef123456', 'region': 'ap'},
        'nested': [{'password': 'p@ssw0rd!', 'name': 'admin'}],
    }
    masked = mask_sensitive(config)

    assert masked['tunnel_type'] == 'ngrok'
    assert masked['tunnel_config']['auth_token'] == 'ab****56'
    assert masked['tunnel_config']['region'] == 'ap'
    assert masked['nested'][0]['password'] == 'p@****d!'
    assert masked['nested'][0]['name'] == 'admin'
    # 原对象不被修改
    assert config['tunnel_config']['auth_token'] == 'abcdef123456'


def test_logging_filter_masks_record():
    """日志记录经过过滤器后，handler 输出不含明文"""
    stream = io.StringIO()
    handler = logging.StreamHandler(stream)
    handler.addFilter(SecretMaskingFilter())
    test_logger = logging.getLogger('test.log_redaction.filter')
    test_logger.propagate = False
    test_logger.setLevel(logging.INFO)
    test_logger.addHandler(handler)

    try:
        test_logger.info("配置已更新: %s",
                         {'auth_token': 'ngrok_secret_123456', 'region': 'ap'})
        output = stream.getvalue()
    finally:
        test_logger.removeHandler(handler)

    assert 'ngrok_secret_123456' not in output
    assert 'ng****56' in output
    assert 'region' in output


def test_install_log_redaction_is_idempotent():
    logger = logging.getLogger('test.log_redaction.install')
    logger.handlers.clear()
    handler = logging.StreamHandler(io.StringIO())
    logger.addHandler(handler)

    first = install_log_redaction(logger)
    second = install_log_redaction(logger)

    assert first == 1
    assert second == 0
    assert any(isinstance(f, SecretMaskingFilter) for f in handler.filters)


def test_web_config_update_log_is_masked(tmp_path, caplog):
    """保存配置时日志中的 auth_token 被脱敏（Web 路径）"""
    import web.app as webapp

    webapp.user_manager.users.clear()
    webapp.user_manager.active_sessions.clear()
    webapp.init_app({'engine_path': 'C:/fake/pikafish.exe'},
                    config_file_path=str(tmp_path / 'config.json'))
    client = webapp.app.test_client()
    client.post('/login', data={'username': 'admin', 'password': 'admin123'})

    with caplog.at_level(logging.INFO):
        response = client.post('/api/config', json={
            'tunnel_config': {'auth_token': 'ngrok_secret_123456'}})

    assert response.status_code == 200
    assert 'ngrok_secret_123456' not in caplog.text
    assert 'ng****56' in caplog.text
