"""Read-only queue classification shared by self-check and activity cards."""

ACTIVE = """(j.state='unknown_request' OR NOT EXISTS (SELECT 1 FROM source_tasks t WHERE t.task_key=j.ledger_task_key
    AND t.status IN ('done','skipped','failed','cancelled','superseded')))"""
# Legacy batch failures could be marked pending with no eligible consumer.
QUEUE_STATE = """CASE WHEN j.state='pending' AND j.kind='batch' THEN 'deferred'
    ELSE j.state END"""


def queue_state(con):
    """Only reclassify deferred jobs with a positive, typed target in a known schema."""
    required = {"memories": {"id", "status"}, "memory_eval": {"memory_id", "state"},
                "memory_retry_jobs": {"payload"}}
    for table, keys in required.items():
        if not keys.issubset({r[1] for r in con.execute(f"PRAGMA table_info({table})")}):
            return QUEUE_STATE
    return f"""CASE WHEN j.kind='memory' AND j.state='deferred' AND json_valid(j.payload)
        THEN CASE WHEN json_type(j.payload,'$.memory_id')='integer' AND json_extract(j.payload,'$.memory_id')>0
        THEN COALESCE((SELECT CASE
            WHEN m.status='archived' OR e.state='archived' THEN 'target_archived'
            WHEN m.status='active' AND e.state='active' THEN 'target_active'
            ELSE 'deferred' END FROM memories m LEFT JOIN memory_eval e ON e.memory_id=m.id
            WHERE m.id=json_extract(j.payload,'$.memory_id')), 'target_missing')
        ELSE j.state END ELSE {QUEUE_STATE} END"""


def historical_note(counts):
    parts = [f"{label} {counts[key]} 项" for key, label in (
        ("target_active", "已生效"), ("target_archived", "已归档"), ("target_missing", "原记录不存在"))
        if counts.get(key)]
    return " 旧任务按对应记忆现状另列，" + "、".join(parts) + "。" if parts else ""


def job_reason(row):
    # Never return raw model output, message text or transport exceptions.
    allowed = {
        "source_changed", "source_expired", "invalid_snapshot",
        "budget_accounting_unknown", "source_exceeds_automatic_budget", "semantic_uncertain", "repair_source_not_bound", "extract_truncated",
        "recovery_scope_mismatch", "repair_requires_one_explicit_decision", "no_explicit_decision",
        "interrupted_request_unknown", "interrupted_batch_result_unknown",
        "budget_transport_unknown", "parse_invalid_json", "unknown_request",
        "token_budget_exhausted", "call_budget_exhausted", "request_exceeds_daily_limit",
        "purpose_call_budget_exhausted", "budget_configured_zero", "budget_deferred",
    }
    for code in (row.get("budget_reason"), row.get("outcome")):
        if isinstance(code, str) and code in allowed:
            return code
    return "未记录可识别的原因"


def diagnosis(reason, unknown=False):
    if unknown or reason in ("interrupted_request_unknown", "interrupted_batch_result_unknown",
                             "budget_transport_unknown", "budget_accounting_unknown", "unknown_request"):
        return "核对用量", "按记录时间核对服务商用量。先查记忆是否已存在，避免重复调用。"
    if reason in ("no_explicit_decision", "semantic_uncertain", "repair_requires_one_explicit_decision"):
        return "等新线索", "原意还不确定，先不写入。以后聊到时可以补充说明，旧任务不会自动重发。"
    if reason in ("source_changed", "source_expired", "invalid_snapshot"):
        return "核对当前记录", "原记录已变化、到期或缺少完整快照。已跳过本次请求，请在记忆总览核对现状。"
    if reason == "recovery_scope_mismatch":
        return "核对会话", "当前账号或原会话与拆分任务不符，已停止处理。请检查账号配置，不要将其他人的记录补入当前会话。"
    if reason == "repair_source_not_bound":
        return "核对来源", "对照原对话确认说话人和原意，无法确认时保留原状。"
    if reason in ("extract_truncated", "source_exceeds_automatic_budget", "parse_invalid_json"):
        return "核对内容", "无法安全采用整批内容。先查记忆总览，只补记确实缺少的事实。"
    return "手动核对", "对照原对话和已保存的记忆核实，无需整批重发。"
