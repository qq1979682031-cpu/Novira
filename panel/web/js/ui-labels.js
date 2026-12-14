/* Translate system labels at rendering sites; stored identifiers remain unchanged. */
(() => {
  const maps = {
    emotion: {joy:'喜悦',anger:'生气',sadness:'难过',fear:'害怕',affection:'爱意',aversion:'反感',desire:'渴望',calm:'平静',neutral:'平静',worry:'担心',anxiety:'焦虑',happiness:'开心',happy:'开心',sad:'难过',angry:'生气',love:'爱意',curiosity:'好奇',surprise:'惊讶',disgust:'厌恶'},
    energy: {clear:'精神',sleepy:'困了',awake:'清醒',asleep:'睡着',sleeping:'睡眠中',sleep:'睡眠中',nap:'小睡中',napping:'小睡中',rest:'休息中',resting:'休息中',tired:'有点累',normal:'还好',active:'清醒',low:'精力偏低',exhausted:'精力耗尽',drowsy:'困倦'},
    option: {off:'关闭',shadow:'仅观察',assist:'辅助生效',mention:'被提及时回复',ask:'被询问时回复',smart:'问句或刚聊过',understand:'理解后决定'},
    state: {active:'已生效',review:'待复核',pending:'待处理',pending_eval:'待评估',split_container:'已拆分原记录',archived:'历史存档',consolidated:'已合并来源',recovered:'已恢复',withdrawn:'已撤回',rejected:'已拒绝',superseded:'已被替代',observing:'正在观察',resolved:'已处理',fulfilled:'已兑现',mentioned:'已提醒',released:'已解除',waiting:'等待中',paused:'已暂停',cancelled:'已取消',complete:'已完成',completed:'已完成',running:'进行中',queued:'已排队',failed:'失败',failed_preflight:'准备检查未通过',failed_no_auto_retry:'执行失败，不自动重试',tentative:'暂定理解',current:'当前版本'},
    retention: {permanent:'永久',slow:'长期',mid:'中期',medium:'中期',fast:'短期',short:'短期',ephemeral:'临时',temporary:'临时'},
    source: {explicit:'本人明确表达',inferred:'推测',derived:'推导',historical:'历史记录',imported:'导入记录',legacy:'旧版记录',unknown:'来源未确认',model:'模型提取',migration:'迁移记录',manual:'手动记录'}
  };
  window.NebulaLabels = Object.freeze({text(value, group, fallback) {
    if (value == null || value === '' || value === '—') return '—';
    const key=String(value);
    if (Object.prototype.hasOwnProperty.call(maps[group] || {}, key)) return maps[group][key];
    return fallback == null ? '未识别' : fallback;
  }});
})();
