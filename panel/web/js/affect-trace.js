async function loadTrace(){
  const box=document.getElementById('traceList');
  try{
    const r=await fetch('/api/affect/trace'); const d=await r.json();
    if(!d.items || !d.items.length){box.textContent='还没有情绪变化记录。';return;}
    box.replaceChildren();
    for(const it of d.items.slice(0,20)){
      const row=document.createElement('div');row.className='trace-item';
      const diffs=KEYS.map(k=>{
        const before=Number(it.before?.[k]??0), after=Number(it.after?.[k]??0);
        return {k,v:after-before,before,after};
      }).filter(x=>Math.abs(x.v)>=0.01).sort((a,b)=>Math.abs(b.v)-Math.abs(a.v)).slice(0,2);
      const reason=it.appraisal?.appraisal || (it.appraisal?.fallback?'规则回退':'事件判断');
      const parts=diffs.map(x=>{
        const sign=x.v>0?'+':'';
        const tail=x.v<0?'，自然回落':'';
        return `<b title="变化前 ${x.before.toFixed(2)} → 变化后 ${x.after.toFixed(2)}">${NAMES[x.k]||x.k} ${sign}${x.v.toFixed(2)}（当前 ${x.after.toFixed(2)}${tail}）</b>`;
      });
      row.innerHTML=`<small>${(it.at||'').slice(5,16).replace('T',' ')}</small> · ${parts.join(' ')}<br>${reason}`;
      box.append(row);
    }
  }catch(e){box.textContent='读取失败：'+e.message;}
}
