/* Present the same composition data in a summary and a readable workspace. */
(() => {
  'use strict';
  const labels={persona:'人设段',affect:'情绪',energy:'精力',memory:'记忆',history:'对话',rules:'规则',other:'其他/未分类'};
  const integer=value=>Number.isFinite(Number(value))?Math.max(0,Math.round(Number(value))):0;
  const tokens=chars=>Math.round(chars*.59);
  const signed=value=>(value>0?'+':'')+Number(value).toLocaleString('zh-CN');
  const node=(tag,className,text)=>{const element=document.createElement(tag);if(className)element.className=className;if(text!==undefined)element.textContent=text;return element;};
  let latestOverview=null;

  function workspace(container){
    const article=container.closest('.ov-card-pref');
    if(!article)return null;
    article.classList.add('prompt-materials-card');
    if(!article.querySelector('.prompt-workspace-body')){
      const title=article.querySelector('h3');if(title)title.textContent='材料构成与估算差额';
      const heading=node('header','prompt-workspace-heading');
      const copy=node('div');if(title)copy.append(title);
      copy.append(node('p','prompt-workspace-caption','对比配置预估与最近请求，查看各类材料的用量。'));
      heading.append(copy,node('span','prompt-workspace-stamp'));
      const body=node('div','prompt-workspace-body');
      const composition=node('section','prompt-composition');
      composition.append(node('h4','prompt-composition-title','上次请求构成'));
      const bar=article.querySelector('#ovStack'),list=article.querySelector('dl');
      if(bar)composition.append(bar);if(list)composition.append(list);
      body.append(composition,container);article.prepend(heading);heading.after(body);
    }
    return article;
  }

  function render(container,data){
    const overview=container.id==='ovPromptGap';
    if(overview)latestOverview=data;
    const article=overview?workspace(container):null;
    container.className='prompt-gap';container.replaceChildren();
    const recent=data.last_request||{},preview=integer(data.total),total=integer(recent.total),hasRecent=total>0&&recent.parts;
    const tokenDelta=tokens(total)-tokens(preview);
    if(overview){
      const summary=document.getElementById('ovShareTotal');
      if(summary){
        summary.className='prompt-summary-estimates';summary.replaceChildren();
        [['配置粗估',preview,true],['上次估算',total,hasRecent]].forEach(([label,count,known])=>{
          const item=node('div','prompt-estimate');item.append(node('span','prompt-estimate-label',label));
          const value=node('div','prompt-estimate-value');value.append(node('strong','',known?tokens(count).toLocaleString('zh-CN'):'—'),node('span','prompt-estimate-unit','tokens'));
          item.append(value,node('span','prompt-estimate-chars',known?count.toLocaleString('zh-CN')+' 字':'尚无聊天记录'));summary.append(item);
        });
      }
      const difference=document.getElementById('ovPromptSummaryDelta');
      if(difference){difference.textContent=hasRecent?(tokenDelta===0?'与粗估一致':'比粗估'+(tokenDelta>0?'多 ':'少 ')+Math.abs(tokenDelta).toLocaleString('zh-CN')+' tokens'):'下一次聊天后显示请求用量';difference.className='prompt-summary-delta '+(tokenDelta<0?'is-less':'');}
      if(article){
        article.querySelector('.prompt-composition-title').textContent=hasRecent?'上次请求构成':'当前配置预览';
        article.querySelector('.prompt-workspace-stamp').textContent=recent.at?'上次请求 · '+new Date(Number(recent.at)*1000).toLocaleString('zh-CN',{timeZone:'Asia/Shanghai',hour12:false}):'尚无请求记录';
      }
    }
    if(hasRecent&&integer(recent.composition_version)<4)container.append(node('p','prompt-gap-note','上次请求的材料分类记录较早，下次聊天后更新；合计仍取当时记录。'));
    if (recent.tool_count>0) container.append(node('p','prompt-gap-note',
      '上次备选工具 '+recent.tool_count+' 项，工具说明约 '+tokens(recent.tool_schema_chars)+' tokens，已计入上次估算。实际调用见「理解 · 能力调度」。'));
    const receipt=recent.reply_usage;
    if(hasRecent && receipt?.prompt_tokens>0){
      const fmt=n=>Number(n).toLocaleString('zh-CN');
      container.append(node('p','prompt-gap-note prompt-expression-summary',
        '上次正文回执 · 输入 '+fmt(receipt.prompt_tokens)+' · 输出 '+fmt(receipt.completion_tokens)+' tokens。仅此回执，辅助判断和其他工具轮次另计。'));
    }else if(hasRecent){
      container.append(node('p','prompt-gap-note','这次没有可用的正文计数，以下仅比较文本估算。'));
    }
    const expression=data.expression||{};
    if(expression.available&&integer(expression.chars)>0){
      container.append(node('p','prompt-gap-note prompt-expression-summary',
        '当前表达材料：偏好理解 '+integer(expression.meaning_chars).toLocaleString('zh-CN')+' 字 · 用词要求 '+integer(expression.wording_chars).toLocaleString('zh-CN')+' 字，已计入配置粗估。'));
    }
    if(!hasRecent){
      container.append(node('h4','prompt-gap-empty-title','材料差额'),node('p','prompt-gap-note','完成一次聊天后，这里会显示请求构成与估算差额。'));
      article?.querySelector('.prompt-addition-section')?.remove();return;
    }
    const heading=node('div','prompt-gap-heading');
    heading.append(node('h4','','估算差额'),node('span',tokenDelta>0?'is-more':tokenDelta<0?'is-less':'',signed(tokenDelta)+' tokens'));container.append(heading);
    const grid=node('div','prompt-gap-grid');grid.setAttribute('role','table');grid.setAttribute('aria-label','当前粗估与上次请求的字符差额');
    const row=(values,kind)=>{
      const element=node('div','prompt-gap-row '+(kind||''));element.setAttribute('role','row');
      values.forEach((text,index)=>{const cell=node('span','',text);cell.setAttribute('role',kind==='is-head'?'columnheader':'cell');if(index===3&&kind!=='is-head')cell.className=String(text).startsWith('+')?'is-more':String(text).startsWith('-')?'is-less':'';element.append(cell);});grid.append(element);
    };
    row(['材料','粗估','上次','增减'],'is-head');
    Object.entries(labels).forEach(([key,label])=>{const before=integer(data.parts?.[key]),after=integer(recent.parts[key]);row([label,before.toLocaleString('zh-CN'),after.toLocaleString('zh-CN'),signed(after-before)]);});
    row(['合计',preview.toLocaleString('zh-CN'),total.toLocaleString('zh-CN'),signed(total-preview)],'is-total');container.append(grid);
    container.append(node('p','prompt-gap-note','单位：字。粗估按当前配置，上次取最近一次请求。'));
    const additions=(recent.additions||[]).filter(item=>integer(item.chars)>0);
    const extras=article?(article.querySelector('.prompt-addition-section')||node('section','prompt-addition-section')):node('section','prompt-addition-section');
    extras.replaceChildren();
    const extrasHeading=node('div','prompt-addition-heading');extrasHeading.append(node('h4','','附加材料'),node('p','','已计入上次请求合计，不重复增加。'));extras.append(extrasHeading);
    if(additions.length){
      const list=node('div','prompt-addition-grid');
      additions.forEach(item=>{
        const count=integer(item.chars),tile=node('div','prompt-addition-tile');
        tile.append(node('span','prompt-addition-label',String(item.label||'附加材料')));
        const value=node('div','prompt-addition-value');value.append(node('strong','',count.toLocaleString('zh-CN')),node('span','','字'));
        tile.append(value,node('span','prompt-addition-tokens','约 '+tokens(count).toLocaleString('zh-CN')+' tokens'));list.append(tile);
      });extras.append(list);
    }else extras.append(node('p','prompt-gap-note','附加材料明细从下一轮聊天开始记录。'));
    if(article)article.append(extras);else container.append(extras);
  }
  window.NebulaPromptGap={render};
  document.addEventListener('nebula:overview-layout',()=>{const container=document.getElementById('ovPromptGap');if(container&&latestOverview)render(container,latestOverview);});
})();
