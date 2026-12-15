"""Read runtime evidence for the local dashboard without generating or sending."""

import datetime
import hashlib
import json
import time
import sqlite3
from contextlib import closing
from pathlib import Path

import httpx


def read(path):
    try:
        return json.loads(Path(path).read_text(encoding='utf-8-sig'))
    except (OSError, ValueError):
        return {}


def settings_ack(config_path, data_dir):
    acknowledgement = read(Path(data_dir) / 'settings_runtime.json')
    try:
        digest = hashlib.sha256(Path(config_path).read_bytes()).hexdigest()
    except OSError:
        digest = None
    return {'matched': bool(digest and acknowledgement.get('sha256') == digest and time.time() - acknowledgement.get('seen_at', 0) < 45),
            'at': datetime.datetime.fromtimestamp(acknowledgement['applied_at']).isoformat(timespec='seconds')
            if acknowledgement.get('applied_at') else None}


def runtime_status(db, config_path, data_dir):
    from budget_status import read_budget_status
    import energy
    from reply import prompt_profile

    config = read(config_path)
    profile = prompt_profile.config()
    retrieval = {'state': '配置关闭', 'path_match': None, 'count': None}
    if config.get('semantic_enabled', True):
        try:
            # 用 urllib 探本地健康：httpx 每次新建 SSL 上下文要 0.9 秒，
            # 打开一次状态页就卡一秒多，纯属白等。本地 http 不需要 TLS。
            import json as _json
            import urllib.request as _urllib

            _url = str(config.get('semantic_url') or 'http://127.0.0.1:6193').rstrip('/') + '/health'
            with _urllib.urlopen(_url, timeout=2.5) as _resp:
                health = _json.loads(_resp.read().decode('utf-8'))
            same = bool(health.get('db') and Path(health['db']).resolve() == Path(db).resolve())
            retrieval = {'state': '可访问' if health.get('ok') and same else '路径或健康状态异常',
                         'path_match': same, 'count': health.get('index_count', health.get('count')),
                         'note': '此项为本地健康检查，不代表每次查询都命中'}
        except (httpx.HTTPError, OSError, ValueError, TypeError):
            retrieval = {'state': '不可访问，查询可回退关键词', 'path_match': None, 'count': None}
    return {'settings': settings_ack(config_path, data_dir), 'retrieval': retrieval,
            'budget': read_budget_status(db, config),
            'effects': {'affect': config.get('enabled', True) and config.get('affect_mode') == 'assist' and profile['affect'] != 'off',
                        'energy': config.get('enabled', True) and energy.config()['enabled'] and profile['energy'] != 'off'},
            'energy': {**energy.read(), 'value':round(energy.read()['value'],1), 'ok': True,
                       'label': energy.MODE_LABEL.get(energy.read()['mode'], '未知')}}


def message_counts(db, owner, assistant):
    """Count only the explicitly scoped private archive, without returning content."""
    start = datetime.datetime.now().replace(hour=0, minute=0, second=0, microsecond=0).timestamp()
    with closing(sqlite3.connect(Path(db).as_uri() + '?mode=ro', uri=True, timeout=1)) as con:
        row = con.execute('''
            SELECT COUNT(*), SUM(CASE WHEN timestamp>=? THEN 1 ELSE 0 END), MAX(timestamp),
              COALESCE(SUM(CASE WHEN timestamp>=? THEN
                (SELECT COALESCE(SUM(length(json_extract(j.value,'$.data.text'))),0)
                 FROM json_each(messages.data,'$.message') j WHERE json_extract(j.value,'$.type')='text')
                ELSE 0 END),0)
            FROM messages WHERE is_group=0 AND session_id=? AND json_valid(data)
              AND CAST(json_extract(data,'$.sender.user_id') AS TEXT) IN (?,?)
        ''', (start, start, int(owner), str(owner), str(assistant))).fetchone()
    return {'total': row[0], 'today': row[1] or 0, 'last': row[2] or 0, 'chars': row[3]}
