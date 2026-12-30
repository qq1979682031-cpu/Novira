(() => {
  'use strict';
  const $ = q => document.querySelector(q);
  const page = location.pathname.split('-')[1] || 'home';
  const intro = {
    home:['理解概览','从这句话，到她的回应'],
    state:['当前状态','看她现在的作息，以及此刻是否适合主动联系。'],
    actions:['行为记录','最近 120 条 · 相同原因的反复等待会合并显示。'],
    history:['理解记录','按时间回看最近 80 轮，群聊仅显示调度概况。'],
    tools:['能力调度','按本轮实际请求区分备选、调用和回执。'],
    settings:['理解偏好','更改从下一轮开始生效，只影响当前角色。']
  };
  const names = {
    settled:'随口接话', open:'提问与求助', repair:'纠正误解', sharing:'分享与倾诉', task:'处理事情',
    person:'常驻资料',memory:'记忆', archive:'聊天原话', profile:'人物印象', daynote:'日记', self:'自身经历',
    scene:'场合',affect:'情绪',commitment:'约定',voice:'语音',expression:'表达方式',pact:'表达要求',
    energy:'精力',time:'时间',nudge:'情境提醒',behavior:'相处要求',rule:'规则', core:'核心记忆',
    web:'联网',history:'翻找原话',draw:'绘图',meme:'表情',save:'收藏图片',later:'跨会话发消息',cross_chat:'跨会话发消息',busy:'忙碌状态',persona:'编辑人设原文',
    look_up:'联网查询', search_chat_archive:'查询私聊原话', xiaop_draw_image:'绘图',draw_image:'绘图',
    xiaop_list_references:'参考图',speak_aloud:'发送语音',mark_busy:'标记忙碌',schedule_followup:'安排跨会话发言',
    send_meme:'发送表情',save_meme:'收藏表情',meme_check:'检查表情',save_image:'保存图片',persona_change:'调整人设',
    image:'图片', send_existing:'发送原图', check:'检查图片', preference:'收藏偏好',
    selected:'按需选择', standard:'常规工具',fallback:'沿用常规流程',auto:'自由选择', text:'文字',quiet:'安静收尾',
    superseded:'已合入后续消息', sent:'已发送',unconfirmed:'未确认送达', interrupted:'回复中断', card:'判定卡', full:'完整人设', none:'未提供',
    file:'保存',idle:'未执行', failed:'未成功',unknown:'结果未知',accepted:'发送接口已接受',saved:'已保存',
    unspecified:'本轮原话',new:'独立表达',follow:'承接前文',correct:'纠正',ready:'已采用',declined:'无需规划',timeout:'超时',long:'保留完整原话，由正文处理',
    skipped:'跳过',searched:'未选入片段',included:'带入片段'
  };
  const label = s => names[s] || s || '—';
  const describe = (xs, empty='无') => xs?.length ? xs.map(label).join('、') : empty;
  const root=$('#mi-content'),info=$('#mi-info'),motion=$('#mi-motion');
  const [title,subtitle]=intro[page];
  $('#mi-name').textContent=title; $('#mi-sub').textContent=subtitle;
  document.title=title+' · 星芽 · Novira';
  const when = r => new Date(r.at*1000).toLocaleString('zh-CN',{month:'2-digit',day:'2-digit',hour:'2-digit',minute:'2-digit',second:'2-digit',hour12:false});
  function el(tag,cls,text) {
    const n=document.createElement(tag); if(cls)n.className=cls;
    if(text!=null)n.textContent=text; return n;
  }
  function link(name,href) {const a=el('a','mi-link',name);a.href=href;return a;}
  function item(k,v) {
    const n=el('div','mi-line'); n.append(el('span','',k),el('strong','',v));return n;
  }
  function box(title) {
    const n=el('section','mi-box');if(title)n.append(el('h2','',title));return n;
  }
  let data, seq=0, selected=new URLSearchParams(location.search).get('turn'), filter='';
  // AstrBot's sandbox can deny both storage and history updates. Neither is needed to read records.
  let paused=false;
  try{paused=localStorage.getItem('novira.mind.still')==='1';}catch{}
  function selectTurn(id){
    selected=id;
    try{
      const url=new URL(location.href);
      if(id==null)url.searchParams.delete('turn');
      else url.searchParams.set('turn',id);
      history.replaceState(history.state,'',url);
    }catch{} // Selection remains usable in memory.
  }
  function animate(){
    motion.hidden=page!=='home';
    document.body.classList.toggle('mi-still',paused);
    motion.textContent=paused?'开启动效':'暂停动效';
    motion.setAttribute('aria-pressed',String(paused));
  }
  motion.onclick=()=>{
    paused=!paused;
    animate();
    try{localStorage.setItem('novira.mind.still',paused?'1':'0');}catch{}
  };
  animate();
  function summary(r){
    return r?.private ? r.text || '未记录原话' : (r.room==='private'?'其他私聊':'群聊')+' · 仅保留调用概况';
  }
  function transport(r) {
    return Object.entries(r.delivery_states||{}).map(([k,v])=>label(k)+' · '+label(v)).join('，');
  }
  function details(r) {
    const card=box('');
    card.classList.add('mi-reading');
    if(!r){
      card.append(el('div','mi-eyebrow','星芽  /  理解'),el('h2','',data.preferences.record?'还没有新的对话':'已暂停记录'),
        el('p','',data.preferences.record?'下一次聊天后，这里会显示她接住了哪句话，以及这轮用到了什么。':'旧记录已保留，重新开启后可查看并继续记录。'),
        link('查看理解偏好','/mind-settings'));return card;
    }
    card.append(el('div','mi-eyebrow',when(r)+'   ·   '+label(r.status)),el('h2','',summary(r)));
    if(r.burst>1)card.append(el('p','mi-mini','合并理解 '+r.burst+' 条消息'+(r.revised_from?' · 已纳入回复前的补充':'')));
    if(r.evidence?.answer_actor)card.append(item('回答中说的是',({user:'对方',assistant:'角色自己',other:'第三方'})[r.evidence.answer_actor]||'未确定'));
    if(r.meaning)card.append(el('p','mi-meaning',r.meaning));
    else card.append(el('p','',r.private?'这轮没有可用的理解摘要。':'这段会话只保留调度概况。'));
    if(r.unverified){
      const reasons = new Map([
        ['answer_conflict','回答的主体或承接关系有冲突'], ['turn_ref_mismatch','返回的消息编号和本轮不符'], ['missing_binding','没有返回本轮编号或原话'],
        ['invalid_json','判断结果格式不完整'], ['unavailable','本轮没有取得有效判断'], ['deadline','理解超时'],
        ['anchor_mismatch','没能核对这句话的原文'], ['invalid_relation','没能确认这句话和前文的关系'],
        ['prior_index_invalid','引用的编号不在本轮对话里'], ['prior_mismatch','引用和前文对不上'],
        ['missing_prior','判断为接话，但没有指出接的是哪一句'], ['missing_understanding','这次没有返回理解摘要']
      ]);
      const checked=r.bound_current?'已确认本轮消息，但':'';
      card.append(el('p','mi-mini',checked+(reasons.get(r.grounding_error)||'引用未能核实')+'，本轮未采用这份判断。'));
    }
    if(page==='home'){
      if(r.timed_out && !r.unverified)card.append(el('p','mi-mini','这次没赶上完整判断，沿用了常规回复。'));
      if(r.exchange)card.append(item('当时的情境',label(r.exchange)));
      if(r.delivery)card.append(item('回应方式',label(r.delivery)));
      if(transport(r))card.append(item('实际结果',transport(r)));
      card.append(link('查看这一轮的判断依据  ↗','/mind-history?turn='+encodeURIComponent(r.id)));
      return card;
    }
    if(r.private && r.evidence?.anchor){
      const e=r.evidence, basis=el('div','mi-basis');
      basis.append(el('b','',label(e.relation)),el('span','','「'+e.anchor+'」'));
      if(e.prior)basis.append(el('small','',(e.role==='action'?'操作记录':e.role==='assistant'?'角色前文':'对方前文')+' · '+e.prior));
      card.append(basis);
    }
    if(r.plan?.chosen){
      const plan=el('details','mi-plan');
      const head=el('summary');
      const title=el('span','mi-plan-title',r.plan.chosen);
      title.title=r.plan.chosen;
      head.append(el('span','mi-plan-label','本轮规划'),title,el('span','mi-plan-caret','⌄'));
      head.lastChild.setAttribute('aria-hidden','true');
      const body=el('div','mi-plan-body');
      body.append(el('p','mi-mini','只用于想清楚，不是台词'));
      if(r.plan.goal)body.append(item('目标',r.plan.goal));
      if(r.plan.constraints?.length)body.append(item('条件',r.plan.constraints.join('；')));
      if(r.plan.options?.length)body.append(item('候选',r.plan.options.map(o=>o.choice+(o.fits?' ✓':' ✗')).join('；')));
      for(const o of r.plan.options||[])if(o.check)body.append(item(o.choice,o.check));
      body.append(item('结论',r.plan.chosen));
      if(r.plan.caveat)body.append(item('取舍',r.plan.caveat));
      plan.append(head,body);
      card.append(plan);
    }
    if(r.timed_out && !r.unverified)card.append(el('p','','本轮未及时取得完整判断，已沿用常规流程。'));
    card.append(item('判断依据',label(r.identity)+' · 近期 '+r.recent+' 条'));
    if(r.facts?.length)card.append(item('现场记录',r.facts.map(k=>({sleep:'作息记录',busy:'忙碌安排',energy:'当前精力'})[k]).join('、')));
    if(r.exchange)card.append(item('交流情境',label(r.exchange)));
    if(r.query)card.append(item('回忆线索',r.query));
    if(r.retrieved!=null)card.append(item('记忆检索',r.retrieved?'候选 '+r.hits+' 条':'本轮未检索'));
    if(r.delivery)card.append(item('表达选择',[label(r.delivery),r.delivery_focus].filter(Boolean).join(' · ')));
    if(transport(r))card.append(item('执行结果',transport(r)));
    if(r.plan_status && !r.plan?.chosen)card.append(item('决策规划',label(r.plan_status)));
    card.append(item('工具', (r.available||[]).length+' 项备选 · '+(r.calls||[]).length+' 次调用'));
    card.append(link('查看本轮调度  ↗','/mind-tools?turn='+r.id));
    return card;
  }
  function cosmos(r) {
    const sky=el('section','mi-sky');
    sky.setAttribute('aria-label','本轮参与情况');
    const board=el('div','mi-board'), hint=el('div','mi-hint','点亮的星表示本轮有记录，点击可看详情');
    const m=r?.materials||{}, ch=r?.receipts||[], calls=r?.calls||[], outcomes=r?.results||[];
    const metrics=[
      ['判断',!!r?.identity,'理解依据 · '+label(r?.identity)],
      ['记忆',!!(r?.retrieved||m.memory||r?.archive==='included'),'普通记忆选入 '+(m.memory||0)+' 条 · 旧对话 '+label(r?.archive)],
      ['情绪',!!m.affect,'情绪材料 '+(m.affect||0)+' 项'],
      ['经历',!!(m.daynote||m.self||m.commitment),'日记 '+(m.daynote||0)+' · 自身经历 '+(m.self||0)+' · 约定 '+(m.commitment||0)],
      ['工具',!!calls.length,'实际调用 · '+describe(calls,'没有工具调用记录')],
      ['语音',r?.delivery==='voice'||ch.includes('voice')||calls.includes('speak_aloud'),r?.delivery_states?.voice?'语音 · '+label(r.delivery_states.voice):ch.includes('voice')?'语音接口已接受':'没有语音回执'],
      ['图像',!!(outcomes.length||calls.some(v=>/image|meme|draw/.test(v))||ch.some(v=>v==='draw'||v==='image')), '图像操作 · '+describe(outcomes.map(x=>x[0]).concat(calls.filter(v=>/image|meme|draw/.test(v))))],
      ['精力',!!m.energy,m.energy?'已带入当前精力':'没有带入精力材料']
    ];
    const svg=document.createElementNS('http://www.w3.org/2000/svg','svg');
    svg.setAttribute('viewBox','0 0 800 540');svg.setAttribute('aria-hidden','true');
    let shapes='<ellipse cx="400" cy="270" rx="306" ry="201"/><ellipse cx="400" cy="270" rx="238" ry="155" stroke-dasharray="2 10"/>';
    for(let i=0;i<138;i++){
      const a=i*2.39996,d=60+((i*113)%340);
      shapes+='<circle class="mi-dust" cx="'+(400+Math.cos(a)*d)+'" cy="'+(270+Math.sin(a)*d*.68)+'" r="'+(.48+(i%6)*.18)+'"/>';
    }
    metrics.forEach(([title,on,msg],i)=>{
      const a=i*Math.PI/4-Math.PI/2,x=400+306*Math.cos(a),y=270+201*Math.sin(a);
      const path='M400 270 Q'+(400+144*Math.cos(a+.43))+' '+(270+98*Math.sin(a+.43))+' '+x+' '+y;
      shapes+='<path d="'+path+'" class="'+(on?'mi-lit':'')+'"/>';
      if(on)shapes+='<path class="mi-pulse" style="animation-delay:-'+i*.74+'s" d="'+path+'"/>';
      const b=el('button','mi-point'+(on?' on':''),title);
      b.style.left=x/8+'%';b.style.top=y/5.4+'%';
      b.setAttribute('aria-label',title+'，'+(r?msg:'等待对话'));
      b.onclick=()=>{hint.textContent=r?msg:'还没有可展示的对话';};
      board.append(b);
    });
    svg.innerHTML=shapes;
    board.prepend(svg);
    const star=el('div','mi-core');star.append(el('i'),el('i'),el('i'),el('b','','✦'));board.append(star);
    hint.setAttribute('aria-live','polite');
    sky.append(board,hint);return sky;
  }
  function tools(r){
    if(!r)return details(null);
    const outer=el('div','mi-grid mi-tools'), material=box('送入回复的材料'), actions=box('能力与回执');
    const m=Object.entries(r.materials||{});
    material.append(el('p','mi-mini',when(r)+'  ·  '+summary(r)));
    if(r.history_retired>0)material.append(item('话题时效','本轮略过 '+r.history_retired+' 条较早对话，原记录保留'));
    if(r.material_status==='incomplete')material.append(item('选材核对','字段不全，保留常规检索'));
    if(r.material_status==='explicit')material.append(item('选材核对','明确要求回忆，保留检索'));
    if(r.checked_count)material.append(item('记忆原文核对',r.used_count==null?'核对未完成':
      '已送达的回复中可核实 '+r.used_count+' / '+r.checked_count+' 条，仅计独有原文，意译不计'));
    material.append(item('理解选材',describe(r.focus,'未指定')),item('普通记忆',r.retrieved==null?'—':r.retrieved?r.hits+' 条候选':'跳过'),item('旧对话',label(r.archive)));
    if(m.length){
      const counts=el('div','mi-counts');
      for(const [k,n] of m)counts.append(item(label(k),n+' 项'));
      material.append(counts);
    }
    material.append(el('p','mi-mini','选入材料只表示已提供给回复模型。'));
    if(r.tool_issue)actions.append(item('工具选择',r.tool_issue==='missing'?'本轮未返回工具列表，沿用常规配置':'工具列表格式有误，沿用常规配置'));
    actions.append(item('调度',label(r.mode)),item('理解建议',r.selected?describe(r.selected):'未指定'),
      item('备选工具',describe(r.available)),item('调用记录',describe(r.calls)));
    if(r.delivery)actions.append(item('表达选择',[label(r.delivery),r.delivery_focus].filter(Boolean).join(' · ')));
    if(transport(r))actions.append(item('执行结果',transport(r)));
    if(r.precaution)actions.append(item('本轮参考的纠错提醒',r.precaution));
    if(r.calibration?.length)actions.append(item('本轮拦截或重写',r.calibration.join(' · ')));
    if(Array.isArray(r.practice))actions.append(item('纠错经验 · '+r.practice[0],r.practice[1]));
    if(r.choice)actions.append(item('本轮取舍',r.choice.need+' · '+r.choice.move));
    for(const [id,phase] of r.inner_events||[]){
      const detail=el('details','mi-plan'),head=el('summary'),body=el('div','mi-plan-body');
      const scope=data.scope;
      head.append(el('span','mi-plan-label','私聊核对'),el('span','mi-plan-title',phase+' · '+id.slice(0,6)),el('span','mi-plan-caret','⌄'));
      detail.append(head,body);actions.append(detail);
      detail.ontoggle=async()=>{
        body.replaceChildren();
        if(!detail.open)return;
        body.append(el('p','mi-mini','正在核对…'));
        try{
          const res=await fetch('/api/mind/inner?'+new URLSearchParams({scope,ident:id}),{cache:'no-store'});
          if(!res.ok)throw Error();
          const {item:x}=await res.json();
          if(!detail.open||!detail.isConnected||scope!==data.scope)return;
          body.replaceChildren();
          if(!x){body.append(el('p','mi-mini','记录已清除、淡忘或角色已切换。'));return;}
          body.append(item('记录时间',when(x)),item('当前状态',x.status),item('原话片段',x.source));
          if(x.original_at)body.append(item('原对话时间',when({at:x.original_at})));
          if(x.prior)body.append(item(x.original_at?'回复摘录':'关联前文',x.prior));
          if(x.later)body.append(item('核对依据 · '+when({at:x.later_at}),x.later));
          body.append(item('当时回应',x.sent||'未回复'),item('意愿或新看法',x.wish));
          body.append(el('p','mi-mini','待核内容尚未确认。已参考仅代表提供了材料，不能证明说过或做过。'));
        }catch{body.textContent='核对失败，重新展开可重试。';}
      };
    }
    if(r.plan_status)actions.append(item('决策规划',label(r.plan_status)));
    if(r.plan?.chosen)actions.append(item('规划结论',r.plan.chosen));
    for(const [op,ok] of r.results||[])actions.append(item('图像操作 · '+label(op),ok?'成功':'未完成'));
    if(r.fallback)actions.append(item('工具流程','异常后已尝试文字回复'));
    actions.append(item('发送记录',describe([...(r.sent?[r.sent+' 条文字']:[]),...(r.receipts||[])],label(r.status))));
    if(r.schema)actions.append(item('工具说明','约 '+Math.round(r.schema*.59)+' tokens'));
    for(const [k,v] of [['理解',r.judge_tokens],['规划',r.plan_tokens],['记忆筛选',r.rerank_tokens],['正文',r.tokens]])if(v)actions.append(item(k+'回执','输入 '+v.prompt_tokens+' · 输出 '+v.completion_tokens));
    if(Number.isInteger(r.history_used))material.append(item('近期对话',r.history_used+' / '+r.history_total+' 条'+(r.window_reason==='recovery'?' · 近期对话兜底':r.window_reason==='dialogue'?' · 当前对话':r.compact?' · 独立闲聊':' · 常规范围')));
    if(Number.isFinite(r.recall_ms))material.append(item('检索耗时',r.recall_ms+' 毫秒'+(r.recall_partial?' · 部分来源异常':'')));
    const selection={cached:'复用近期筛选结果',picked:'已选出相关记忆',empty:'没有相关记忆',fallback:'筛选异常，沿用已核准候选'};
    if(selection[r.rerank])material.append(item('记忆筛选',selection[r.rerank]));
    const receipts=[r.judge_tokens,r.plan_tokens,r.rerank_tokens,r.tokens].filter(x=>Number.isFinite(x?.total_tokens));
    if(receipts.length)actions.append(item('已知用量合计',receipts.reduce((n,x)=>n+x.total_tokens,0)+' tokens'+(r.partial_usage?' · 部分回执缺失':'')));
    else if(r.partial_usage)actions.append(item('已知用量合计','暂无服务商回执'));
    const timings=[['理解',r.judge_ms],['规划',r.plan_ms],['记忆筛选',r.rerank_ms],['正文',r.reply_ms]].filter(([,ms])=>Number.isFinite(ms));
    if(timings.length)actions.append(item('模型等待',timings.map(([k,v])=>k+' '+(v/1000).toFixed(1)+' 秒').join(' · ')));
    const stages=[['联系判断',r.busy_ms],['语音',r.voice_ms],['分段与发送',r.send_ms]].filter(([,ms])=>Number.isFinite(ms));
    if(stages.length)actions.append(item('其他阶段',stages.map(([k,v])=>k+' '+(v/1000).toFixed(1)+' 秒').join(' · ')));
    if(Number.isFinite(r.total_ms))actions.append(item('处理至发送结束',(r.total_ms/1000).toFixed(1)+' 秒 · 不含排队和设备接收'));
    else if(Number.isFinite(r.elapsed_ms))actions.append(item('本轮耗时',(r.elapsed_ms/1000).toFixed(1)+' 秒 · 从理解开始到记录结果'));
    if(r.reply_requests>1)actions.append(item('正文请求',r.reply_requests+' 次 · 已汇总返回的用量'));
    if(r.plan_estimate!=null)actions.append(item('规划估算','约 '+r.plan_estimate+' tokens · 无服务计数'));
    actions.append(el('p','mi-mini','发送接口成功不代表对方已读。估算与服务计数分开，其他辅助请求、工具往返可能另计。'),link('查看后台用量','/budget'));
    outer.append(material,actions);return outer;
  }
  function list(rows){
    const n=el('div','mi-list');
    rows.forEach(r=>{
      const b=el('button','mi-entry'+(selected===r.id?' selected':''));
      b.append(el('span','',when(r)),el('b','',summary(r)),el('small','',label(r.exchange||r.status)));
      b.onclick=()=>{selectTurn(r.id);render();};
      n.append(b);
    });if(!rows.length)n.append(el('p','','没有匹配的记录'));return n;
  }
  function prefs(){
    const panel=box('本轮判断与材料');
    panel.classList.add('mi-prefs');
    for(const [key,name,tip] of [
      ['card','优先使用判定卡','理解时参考精简人设。卡片缺失或与人设不符时，自动读完整人设。'],
      ['recall','按需取回记忆','本人私聊中，现场足够时跳过普通记忆检索。已确认的要求、常驻资料和到期约定保留。'],
      ['tools','按需提供工具','根据这轮需要挑选已启用的工具。关闭后沿用原工具名单，仍遵守让位和权限设置。'],
      ['inner','内在世界','本人私聊中结合彼此意愿决定如何回应。开启记录后，可保留少量心事，供后续理解、主动联系和日记参考。暂停后不再使用这些内容，已有记录按原期限保留。'],
      ['reflection','空闲时反思','需开启内在世界、记录和学习。仅回看本人私聊，每天最多一次，使用后台模型及学习预算。暂停后不再回顾，也不采用已有反思。'],
      ['practice','长期纠错经验','需开启内在世界、记录和学习。本人私聊中，60 天内同类反馈相隔至少 24 小时，且至少一次由你明确纠正，才供相似场景参考。最多留 48 条依据，不额外调用模型。暂停后不再积累或参考纠错经验。'],
      ['record','保存理解记录','本机保存最近 80 轮理解、120 条行为和最多 32 条心事与回看，另存最多 48 条私聊回顾片段或拦截原因。关闭后停止记录，隐藏历史并暂停心事、反思和纠错经验的读写。']
    ]){
      const row=el('label','mi-setting'),text=el('div'),check=el('input');
      check.type='checkbox';check.checked=data.preferences[key];check.setAttribute('role','switch');check.setAttribute('aria-label',name);
      check.onchange=()=>{
        update({changes:{[key]:check.checked}});
      };
      text.append(el('b','',name),el('p','',tip));row.append(text,check);panel.append(row);
    }
    const clear=el('button','','清空理解记录');
    const confirmBox=el('div','mi-note');
    const cancel=el('button','','取消'),remove=el('button','','确认永久清空');
    confirmBox.append(el('p','','清空当前角色的理解、行为、心事、回顾片段和纠错依据，无法撤销。聊天、日记、长期记忆和开关设置保留。'),cancel,remove);
    confirmBox.hidden=true;
    clear.onclick=()=>{clear.hidden=true;confirmBox.hidden=false;cancel.focus();};
    cancel.onclick=()=>{confirmBox.hidden=true;clear.hidden=false;clear.focus();};
    remove.onclick=()=>update({clear:true});
    panel.append(clear,confirmBox);return panel;
  }
  const activity=page==='state'||page==='actions';
  const tasks={wake:'起床问候',sleep:'睡前问候',poke:'久未联系',ordinary:'主动找话',follow:'等待后跟进',
    miss:'忙碌时联系',reminder:'约好提醒',transfer:'跨会话转达',signature:'QQ 签名',post:'空间说说',
    like:'空间点赞',comment:'空间评论',feed:'浏览空间',study:'自主学习',reflection:'空闲反思',diary:'自动日记',reply:'私聊回复',
    rest:'入睡',rise:'醒来',revisit:'回看往事'};
  const outcomes={done:'已完成',pending:'待确认',scheduled:'已安排',accepted:'接口已接受',sent:'已发出',
    quiet:'安静收尾',unconfirmed:'未确认',skipped:'跳过',deferred:'暂缓',failed:'失败',interrupted:'中断'};
  const reasons={no_change:'没有需要改口的地方',unverified:'未核实原话',unknown:'暂无可核对的状态',no_wake:'还没有实际醒来记录',waiting:'等待问候时机',ready:'仍在问候时段',
    greeted:'已经问候过',opened:'已主动联系过',talked:'醒后已有私聊',expired:'已过问候时段',declined:'她这次没打算开口',unverified_time:'告别里有未经确认的时间约定，已跳过',
    asleep:'处于睡眠时段',quiet:'对方希望安静',sleep:'对方说要休息',away:'对方暂时离开',cooldown:'前一次联系仍在间隔内',
    disabled:'未启用或已让位',dialogue:'正在处理私聊',incoming:'期间收到新的私聊',reserved:'优先等起床问候的决定',
    voice:'语音已发送',conditions:'本轮没有可发布的内容',unchanged:'保留原签名',empty:'没有生成可用内容',
    changed:'角色或设置已变更',transport:'发送接口异常'};
  function showActivity(){
    const d=data, short=page==='state', stamp=at=>at?when({at}):'暂无记录';
    if(short){
      const grid=el('div','mi-grid'),body=box(''),pause=box('私聊与主动联系');
      const modes={asleep:'睡着',clear:'精神',normal:'还好',tired:'有点累',sleepy:'困了',disabled:'作息未接管',unknown:'等待同步'};
      body.classList.add('mi-phase');
      body.append(el('div','mi-eyebrow','此刻  /  '+stamp(d.at)),el('h2','',modes[d.mode]||'清醒'));
      const minutes=Math.max(0,Math.floor((d.at-d.since)/60));
      body.append(el('p','',d.since?(d.mode==='asleep'?'已入睡 ':'已醒来 ')+Math.floor(minutes/60)+' 小时 '+minutes%60+' 分钟':'尚无可核对的起止时间'),
        item('起床问候',reasons[d.wake]||'—'));
      pause.append(item('私聊状态',d.active?'正在处理':reasons[d.pause]||'暂无暂停要求'),
        item('最近收到',stamp(d.last_in)),item('上次主动',d.last_out?(tasks[d.kind]||'联系')+' · '+stamp(d.last_out):'暂无记录'),
        item('联系条件',reasons[d.block]||'可以考虑联系'),
        el('p','mi-note','满足条件后，她仍会自行决定是否开口。约好的提醒单独处理。'));
      grid.append(body,pause);root.append(grid);
    }
    const timeline=box(short?'最近行为':'行为时间线');
    if(!d.recording||!d.actions.length)timeline.append(el('p','mi-note',d.recording?'暂时没有行为记录。':'已暂停记录。可以在理解偏好中重新开启。'));
    const events=el('div','mi-events');
    function draw(rows){
      const fragment=document.createDocumentFragment();
      let lastDay='';
      for(const r of rows){
        const day=new Date(r.at*1000).toLocaleDateString('zh-CN');
        if(!short && lastDay!==day) fragment.append(el('h3','mi-date',day));
        lastDay=day;
        const line=el('div','mi-event'),label=el('span','mi-result',outcomes[r.outcome]||'待核对');
        label.dataset.status=r.outcome;
        line.append(el('time','',stamp(r.at)),el('b','',tasks[r.action]||'其他行为'),label,el('span','mi-reason',reasons[r.cause]||''));
        fragment.append(line);
      }
      return fragment;
    }
    if(short)events.append(draw(d.actions.slice(0,5)));
    else NvPages.show(events,d.actions,12,draw,'行为记录');
    timeline.append(events);
    if(short)timeline.append(link('全部行为记录  ↗','/mind-actions'));
    else timeline.append(el('p','mi-note','“接口已接受”表示发送请求获得肯定回执，无法据此判断对方是否已读。'));
    root.append(timeline);
  }

  function render(){
    root.replaceChildren();root.setAttribute('aria-busy','false');
    if(activity){showActivity();return;}
    if(page==='settings'){root.append(prefs());return;}
    const rows=data.turns,r=rows.find(x=>x.id===selected)||rows[0];
    if(page==='home'){
      const grid=el('div','mi-grid mi-home');grid.append(cosmos(r),details(r));root.append(grid);
      if(rows.length){const tail=box('最近对话');tail.append(list(rows.slice(0,4)),link('全部理解记录  ↗','/mind-history'));root.append(tail);}
    }else if(page==='tools'){
      if(rows.length){
        const pick=el('select','mi-select');pick.setAttribute('aria-label','选择对话');
        rows.forEach(o=>pick.add(new Option(when(o)+'　'+summary(o).slice(0,34),o.id,false,o===r)));
        pick.onchange=()=>{selectTurn(pick.value);render();};root.append(pick);
      }
      const privateRows=rows.filter(o=>o.private);
      const counts=privateRows.filter(o=>Number.isFinite(o.used_count));
      const correction=privateRows.filter(o=>o.correction_review).length;
      const events=privateRows.flatMap(o=>o.inner_events||[]);
      if(counts.length||correction||events.length||privateRows.some(o=>o.practice)){
        root.append(el('p','mi-mini','近期私聊 · '+counts.length+' 轮核对记忆，'+counts.filter(o=>o.used_count>0).length+
          ' 轮有原文依据 · 纠正线索 '+correction+' 轮 · 参考调整 '+privateRows.filter(o=>o.practice?.[0]==='本轮参考').length+
          ' 轮 · 留下心事 '+events.filter(x=>['待核','惦记'].includes(x[1])).length+' 条'));
      }
      const timed=privateRows.filter(o=>Number.isFinite(o.elapsed_ms));
      if(timed.length){
        const times=timed.map(o=>o.elapsed_ms).sort((a,b)=>a-b);
        const pct=p=>(times[Math.ceil(times.length*p)-1]/1000).toFixed(1);
        const planned=timed.filter(o=>Number.isFinite(o.plan_ms)).length;
        const extra=timed.filter(o=>o.reply_requests>1).length;
        root.append(el('p','mi-mini','从理解到记录结果 · '+times.length+' 轮私聊 · 中位 '+pct(.5)+' 秒 · 90% 在 '+pct(.9)+' 秒内 · 额外规划 '+planned+' 轮 · 多次请求正文 '+extra+' 轮'));
      }
      root.append(tools(r));
    }else{
      const grid=el('div','mi-grid mi-history'),nav=box(''),search=el('input','mi-search');
      search.type='search';search.placeholder='搜索对话或理解摘要';search.value=filter;
      search.setAttribute('aria-label',search.placeholder);
      const subset=()=>rows.filter(o=>(summary(o)+(o.meaning||'')).includes(filter));
      search.oninput=()=>{filter=search.value;nav.lastChild.replaceWith(list(subset()));};
      nav.append(search,list(subset()));grid.append(nav,details(r));root.append(grid);
    }
  }
  let pending;
  async function read(auto=false){
    if(auto&&pending)return;
    pending?.abort();
    const request=pending=new AbortController(),ticket=++seq;
    const timeout=setTimeout(()=>request.abort(),12000);
    try{
      const response=await fetch(activity?'/api/mind/activity':'/api/mind',{cache:'no-store',signal:request.signal});
      if(!response.ok)throw Error();
      const body=await response.json();if(ticket!==seq)return;
      // Keep a past page stable, but honor changes of scope, recording or cleared history.
      if(auto&&page==='actions'&&data?.scope===body.scope&&data.recording===body.recording
         && (JSON.stringify(data.actions)===JSON.stringify(body.actions)
           || (body.actions.length && Number(root.querySelector('.mi-events')?.dataset.page)>0)))return;
      if(auto&&!info.textContent&&!activity&&data?.scope===body.scope&&data?.turns[0]?.id===body.turns[0]?.id&&JSON.stringify(data.preferences)===JSON.stringify(body.preferences))return;
      data=body;render();info.textContent='';
      return true;
    }catch{
      if(ticket!==seq)return;
      const message=request.signal.aborted?'读取超时，请刷新重试。':'读取失败，请刷新重试。';
      if(root.getAttribute('aria-busy')==='true'||!root.childElementCount){
        root.replaceChildren(box(message));
        root.setAttribute('aria-busy','false');
      }else info.textContent=message;
      return false;
    }finally{
      clearTimeout(timeout);
      if(ticket===seq)pending=null;
    }
  }
  async function update(change){
    const controls=document.querySelectorAll('#mi-content input,#mi-content button,#mi-sync');
    controls.forEach(x=>x.disabled=true);
    try{
      const resp=await fetch('/api/mind',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({scope:data.scope,...change})});
      if(!resp.ok)throw Error();
      if(await read())info.textContent=change.clear?'已清空':'偏好已保存';
    }catch{await read();info.textContent='未能保存，请刷新后重试。';}
    finally{controls.forEach(x=>x.disabled=false);}
  }
  $('#mi-sync').onclick=()=>{
    if(page==='home')selectTurn(null);
    read();
  };
  read();
  if(page==='home'||activity)setInterval(()=>{if(!document.hidden&&!selected)read(true);},9000);
})();
