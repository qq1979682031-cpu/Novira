"""User-triggered diary jobs, separate from the 23:30 scheduled diary key."""

import importlib.util
import json
import os
import sqlite3
import threading
import uuid
from contextlib import closing
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo


def diary_paths(db):
    """日记脚本与配置在哪：环境变量 > 安装器写的 diary_install.json > 插件数据目录。"""
    env_script = os.environ.get('NEBULA_DIARY_SCRIPT') or ''
    env_config = os.environ.get('NEBULA_DIARY_CONFIG') or ''
    _plugin_root = Path(__file__).resolve().parent.parent
    _legacy_data = (
        _plugin_root.parents[2] / "data" / "plugin_data" / _plugin_root.name / "diary"
    )
    pointer = {}
    try:
        pointer = json.loads((Path(db).parent / 'diary_install.json').read_text(encoding='utf-8-sig'))
    except (OSError, ValueError):
        pointer = {}
    script = env_script or str(pointer.get('script') or '') or str(_legacy_data / 'nightly_diary.py')
    config = env_config or str(pointer.get('config') or '') or str(_legacy_data / 'runtime_config.json')
    return Path(script), Path(config)


class ManualDiary:
    def __init__(self, db):
        self.db = str(db)
        self.lock = threading.Lock()
        self.running = None

    def status(self, request_id):
        request_id = str(uuid.UUID(request_id))
        key = 'manual:' + request_id
        with closing(sqlite3.connect(Path(self.db).as_uri() + '?mode=ro', uri=True)) as c:
            if not c.execute("SELECT 1 FROM sqlite_master WHERE name='diary_schedule_runs'").fetchone():
                return {'status': 'not_found', 'text': '尚无任务记录'}
            row = c.execute('SELECT status,diary_id,error FROM diary_schedule_runs WHERE date=?', (key,)).fetchone()
        status = row[0] if row else 'queued' if self.running == request_id else 'not_found'
        if status in ('queued', 'request_started') and self.running != request_id:
            status = 'unknown_request'
        labels = {'queued': '正在准备今日素材', 'request_started': '正在写，刷新页面会继续查看同一任务',
                  'complete': '已写好。定时任务按日记设置独立运行',
                  'failed_no_auto_retry': '本次未完成，保留记录，可能已计费，不自动重试',
                  'failed_preflight': '准备失败，没有发出模型请求，请检查日记配置',
                  'unknown_request': '上次任务结果未确认，请先检查日记，不自动重试',
                  'not_found': '没有找到该任务，请确认后再操作'}
        return {'status': status, 'diary_id': row[1] if row else None, 'text': labels.get(status, status)}

    def start(self, request_id):
        request_id = str(uuid.UUID(request_id))
        with self.lock:
            prior = self.status(request_id)
            if prior['status'] != 'not_found':
                return prior
            if self.running:
                raise ValueError('已有一篇正在写，请等待当前任务')
            with closing(sqlite3.connect(self.db, timeout=15)) as c, c:
                c.execute('''CREATE TABLE IF NOT EXISTS diary_schedule_runs(
                    date TEXT PRIMARY KEY,status TEXT NOT NULL,started_at TEXT,finished_at TEXT,
                    diary_id INTEGER,model TEXT,usage TEXT,material TEXT,error TEXT)''')
                c.execute('INSERT INTO diary_schedule_runs(date,status,started_at) VALUES(?,?,?)',
                          ('manual:' + request_id, 'queued', datetime.now(ZoneInfo('Asia/Shanghai')).isoformat()))
            self.running = request_id
            threading.Thread(target=self._run, args=(request_id,), daemon=True).start()
        return {'status': 'queued', 'text': '已提交，正在准备今日素材'}

    def _run(self, request_id):
        try:
            script, config_path = diary_paths(self.db)
            spec = importlib.util.spec_from_file_location('xiaop_manual_diary_writer', script)
            module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)
            config = json.loads(config_path.read_text(encoding='utf-8-sig'))
            if Path(config['memory_db']).resolve() != Path(self.db).resolve():
                raise ValueError('diary_database_mismatch')
            now = datetime.now(ZoneInfo('Asia/Shanghai'))
            module.run(config, now.date(), now=now, manual_id=request_id)
        except Exception as exc:
            # Only a still-queued job can be classified as not sent.
            with closing(sqlite3.connect(self.db, timeout=15)) as c, c:
                c.execute("UPDATE diary_schedule_runs SET status='failed_preflight',error=? WHERE date=? AND status='queued'",
                          (type(exc).__name__, 'manual:' + request_id))
        finally:
            with self.lock:
                self.running = None
