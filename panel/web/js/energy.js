/* The landscape follows the selected hour. Live energy always comes from the panel. */
(() => {
  'use strict';
function sky(canvas,hour,glow){
  const w=canvas.clientWidth,h=canvas.clientHeight,scale=Math.min(1.65,1850/Math.max(1,w));
  const key=[w,h,hour,glow].join('/');
  if(!w||canvas.dataset.scene===key)return;
  canvas.dataset.scene=key;canvas.width=Math.round(w*scale);canvas.height=Math.round(h*scale);
  const c=canvas.getContext('2d',{willReadFrequently:true});if(!c)return;
  c.scale(scale,scale);
  const mix=(a,b,t)=>a.map((v,i)=>Math.round(v+(b[i]-v)*t));
  const col=(a,t=1)=>'rgba('+a.join(',')+','+t+')';
  const clamp=n=>Math.max(0,Math.min(n,1));
  const day=clamp((6-Math.abs(hour-12))/2.8),dusk=clamp(1-Math.abs(6-Math.abs(hour-12))/3.7);
  const tint=(a,b,d)=>mix(mix(a,b,day),d,dusk);
  const zenith=tint([4,10,30],[12,46,92],[24,23,65]),mid=tint([20,46,83],[53,133,173],[100,78,127]);
  const rim=tint([131,159,179],[183,220,230],[255,179,122]),light=tint([157,251,243],[240,252,255],[255,206,148]);
  let seed=343081;
  const rand=()=>{seed=(Math.imul(seed,1664525)+1013904223)>>>0;return seed/4294967296;};
  const water=h*.76,ratio=hour>=6&&hour<18?(hour-6)/12:((hour+6)%24)/12;
  const sun=hour>=6&&hour<18;
  const x0=w*((w<500?.72:.58)+ratio*(w<500?.12:.25)),y0=h*(.602-(w<500?.29:.34)*Math.sin(Math.PI*ratio));
  function halo(x,y,rx,ry,fill,opacity){
    c.save();c.translate(x,y);c.scale(rx,ry);
    const g=c.createRadialGradient(0,0,0,0,0,1);g.addColorStop(0,col(fill,opacity));g.addColorStop(1,col(fill,0));
    c.fillStyle=g;c.fillRect(-1,-1,2,2);c.restore();
  }
  const sky=c.createLinearGradient(0,0,0,water);
  sky.addColorStop(0,col(zenith));sky.addColorStop(.55,col(mid));sky.addColorStop(.94,col(rim));sky.addColorStop(1,col(light));
  c.fillStyle=sky;c.fillRect(0,0,w,h);
  c.globalCompositeOperation='lighter';
  halo(x0,water*.9,w*.58,water*.64,light,.26);
  for(let k=0;k<80;k++){
    const t=rand();
    halo(w*t,h*(.7-.88*t)+rand()*50,rand()*77+20,rand()*43+10,k%2?[105,79,144]:[65,153,183],(.022+.044*rand())*(1-day));
  }
  for(let k=0;k<w*4;k++){
    const x=rand()*w,y=k%2?rand()*water:h*(.76-.88*x/w)+(rand()+rand()+rand()-1.5)*86;
    const v=rand()**6,a=(.12+rand()*.55)*(1-day)*(1-dusk*.65)*(.4+glow)*clamp(1-y/water);
    c.fillStyle=col(k%5?[209,236,255]:[255,224,181],a);
    const r=.4+1.25*v;c.fillRect(x,y,r,r);
    if(v>.91)halo(x,y,5,5,[171,209,255],a*.36);
  }
  for(let band=0;band<3;band++){
    for(let i=0;i<w*1.3;i++){
      const t=i/(w*1.3),x=t*w,fold=Math.sin(t*14+band*1.3+.9*Math.sin(18*t));
      const y=h*(.54-.30*t+fold*.086+.06*Math.sin(t*8+1)+band*.071);
      const ht=h*(.32+rand()*.22+.062*Math.cos(34*t));
      const alpha=(1-day)*(1-.92*dusk)*(.34+glow)*(.52+.48*fold*fold)*(.6+rand()*.45);
      const g=c.createLinearGradient(x,y-ht,x+ht*.24,y);
      g.addColorStop(0,'rgba(109,99,245,0)');g.addColorStop(.55,col([94,116,222],.046*alpha));
      g.addColorStop(.92,col(band===1?[139,112,255]:[55,249,195],.19*alpha));g.addColorStop(1,col([91,251,218],0));
      c.strokeStyle=g;c.lineWidth=1;c.beginPath();c.moveTo(x-ht*.24,y-ht);c.lineTo(x,y);c.stroke();
    }
  }
  for(let i=0;i<48;i++){
    const y=rand()*h*.36+.31*h;
    halo(rand()*w,y,rand()*w*.18+26,1+rand()*5,light,.035+.07*day);
  }
  const r=w<500?21:29;
  halo(x0,y0,r*4.2,r*4.2,light,.2+day*.18);
  halo(x0,y0,r*1.52,r*1.52,light,.26+.23*day);
  c.globalCompositeOperation='source-over';
  c.fillStyle=sun?'#fff8de':'#f1fbff';
  c.beginPath();c.arc(x0,y0,r,0,Math.PI*2);c.fill();
  if(!sun){
    c.save();c.clip();
    const shade=c.createLinearGradient(x0-r,y0-r,x0+r,y0+r);
    shade.addColorStop(0,col(mid));shade.addColorStop(1,col(mix(mid,light,.36)));
    c.fillStyle=shade;c.beginPath();c.arc(x0-r*.37,y0-r*.29,r*.99,0,Math.PI*2);c.fill();
    for(let i=0;i<560;i++){c.fillStyle=col(mid,rand()*.08);c.fillRect(x0-r+rand()*2*r,y0-r+rand()*2*r,rand()*2,rand()*2);}
    c.restore();
  }
  function ridge(points,rough){
    const heights=new Float32Array(Math.ceil(w)+1);
    function step(a,b,ya,yb,amp){
      heights[a]=ya;heights[b]=yb;if(b-a<2)return;
      const m=(a+b)>>1,v=(ya+yb)*.5+(rand()-.5)*amp;
      step(a,m,ya,v,amp*.61);step(m,b,v,yb,amp*.61);
    }
    for(let j=1;j<points.length;j++)step(Math.round(points[j-1][0]*w),Math.round(points[j][0]*w),points[j-1][1]*h,points[j][1]*h,rough);
    return heights;
  }
  const layers=[
    [[0,.5],[.13,.59],[.23,.48],[.35,.56],[.445,.39],[.48,.46],[.51,.44],[.65,.66],[.75,.55],[.84,.59],[.94,.41],[1,.51]],
    [[0,.43],[.23,.65],[.31,.54],[.42,.62],[.48,.52],[.54,.61],[.64,.68],[.73,.66],[.875,.47],[.9,.5],[.97,.35],[1,.4]],
    [[0,.51],[.18,.63],[.25,.61],[.43,.69],[.52,.65],[.62,.71],[.73,.735],[.86,.63],[1,.51]],
    [[0,.59],[.16,.66],[.2,.645],[.41,.73],[.48,.745],[.54,.77],[.75,.77],[.86,.7],[1,.625]]
  ];
  layers.forEach((points,i)=>{
    const levels=ridge(points,[27,19,13,5][i]);
    const rock=mix([4,11,25],mix(mid,rim,.27),[.87,.54,.32,.11][i]);
    const fill=c.createLinearGradient(0,h*.48,0,water);
    fill.addColorStop(0,col(rock));fill.addColorStop(1,col(mix(rock,rim,[.55,.27,.12,.015][i])));
    c.fillStyle=fill;c.beginPath();c.moveTo(0,water+6);
    levels.forEach((y,x)=>c.lineTo(x,y));c.lineTo(w,water+6);c.fill();
    if(i<2){
      for(let x=1;x<w-1;x++){
        const y=levels[x], facing=(levels[x+1]-levels[x-1])*Math.sign(x0-x);
        if(facing<.03||y>h*.6)continue;
        const len=rand()*rand()*(h*.6-y)*.85;
        c.fillStyle=col(mix(light,rim,.28),(.08+rand()*.31)*(1-i*.55));
        c.beginPath();c.moveTo(x,y);c.lineTo(x+1.5,levels[x+1]);c.lineTo(x+Math.sign(x0-x)*len*.51,y+len);c.fill();
      }
    }
    if(i===3){
      c.fillStyle='#07101f';
      for(let x=0;x<w;x+=rand()*2+.3){
        const y=levels[Math.floor(x)],size=(rand()*.9+.1)*Math.max(1,water-y)*.39;
        c.beginPath();c.moveTo(x-size*.19,y+2);c.lineTo(x,y-size);c.lineTo(x+size*.19,y+2);c.fill();
      }
    }
  });
  const lake=c.createLinearGradient(0,water,0,h);
  lake.addColorStop(0,col(mix(mid,rim,.36)));lake.addColorStop(1,'#0a111d');c.fillStyle=lake;c.fillRect(0,water,w,h-water);
  for(let j=0;j<h-water;j++){
    const off=(rand()-.5)*(j*.32+2);
    c.globalAlpha=.54*(1-j/(h-water));
    c.drawImage(canvas,0,Math.floor((water-j*1.9-1)*scale),canvas.width,2,off,water+j,w,1.2);
  }
  c.globalAlpha=1;c.globalCompositeOperation='lighter';
  for(let i=0;i<w*1.9;i++){
    const t=rand(),x=i%3?rand()*w:x0+(rand()+rand()-1)*(23+t*80);
    c.fillStyle=col(light,(i%3?.12:.64)*rand()*(1-t));c.fillRect(x,water+t*(h-water),rand()*(2+t*16),.8);
  }
  c.globalCompositeOperation='source-over';
  const grain=c.getImageData(0,0,canvas.width,canvas.height);
  for(let i=0;i<grain.data.length;i+=4){const n=(rand()-.5)*9;for(let k=0;k<3;k++)grain.data[i+k]+=n;}
  c.putImageData(grain,0,0);
}

  const $ = id => document.getElementById(id);
  const clock = h => String(h).padStart(2, '0') + ':00';
  const bound = n => Math.max(0, Math.min(100, Math.round(n * 10) / 10));
  const valid = n => Number.isFinite(n) && n >= 0 && n <= 100;
  const columns = $('columns');
  let data, presets, schedule, points, hour = new Date().getHours(), following = true;
  let preview = false, drag = null, revision = 0, busy = false, reading = false, pending = null;
  let timer, retry, paint = 0;
  const keys = ['wake','sleep','nap_start','nap_len'];
  for (const field of ['hour','wake','sleep','napStart']) {
    for (let h = 0; h < 24; h++) $(field).add(new Option(clock(h), h));
  }
  for (let i = 1; i <= 4; i++) $('napLength').add(new Option(i + ' 小时', i));

  function notice(message, action, kind = 'saved') {
    clearTimeout(timer);
    retry = action;
    $('feedback').hidden = !message;
    $('feedback').dataset.kind = action ? 'error' : kind;
    $('message').textContent = message;
    $('retry').hidden = !action;
    $('discard').hidden = !pending;
    if (!action && kind === 'saved') timer = setTimeout(() => $('feedback').hidden = true, 2700);
  }
  $('retry').onclick = () => retry?.();
  $('discard').onclick = () => {
    pending = null;
    $('controls').disabled = true;
    load(true);
  };

  function draw() {
    if (!data) return;
    const s = schedule, asleep = (hour - s.sleep + 24) % 24 < (s.wake - s.sleep + 24) % 24;
    const nap = (hour - s.nap_start + 24) % 24 < s.nap_len;
    $('phase').textContent = asleep ? '睡眠时段' : nap ? '午休时段' :
      hour < 5 ? '深夜' : hour < 8 ? '清晨' : hour < 12 ? '上午' :
      hour < 14 ? '正午' : hour < 17 ? '午后' : hour < 20 ? '黄昏' : '夜晚';
    $('clock').textContent = clock(hour);
    $('targetLabel').textContent = preview ? '作息预览' : asleep ? '曲线设定' : '目标精力';
    $('level').textContent = points[hour].toFixed(1);
    $('hour').value = hour;
    $('point').disabled = preview;
    if (document.activeElement !== $('point')) $('point').value = points[hour].toFixed(1);
    $('now').disabled = following;
    $('reset').disabled = preview;
    $('guide').textContent = preview ? '作息预览 · 尚未应用' : '左右看时刻，上下调精力';
    cancelAnimationFrame(paint);
    paint = requestAnimationFrame(() => {
      const canvas = $('landscape');
      sky(canvas, hour, .65);
      canvas.style.filter = 'brightness(' + (.7 + .0055 * points[hour]) + ')';
    });
    const w = columns.clientWidth, h = columns.clientHeight;
    if (!w || !h) return;
    const tick = w / 24, top = 16, base = h - 33, width = Math.min(tick * .44, 14);
    const stride = w < 390 ? 4 : w < 620 ? 3 : w < 810 ? 2 : 1;
    columns.setAttribute('viewBox','0 0 '+w+' '+h);
    columns.setAttribute('aria-label',clock(hour)+' 曲线设定 '+points[hour].toFixed(1)+'，可用下方控件选择时刻和数值');
    let svg = '<defs><linearGradient id="light" x1="0" x2="0" y1="0" y2="1"><stop stop-color="#98eadf"/><stop offset="1" stop-color="#5678bc" stop-opacity=".3"/></linearGradient></defs>';
    points.forEach((v, i) => {
      const selected = hour === i, x = (i + .5) * tick, y = base - v / 100 * (base - top);
      const rest = (i - s.sleep + 24) % 24 < (s.wake - s.sleep + 24) % 24;
      if (selected) svg += '<rect x="'+(x-tick*.46)+'" y="5" width="'+(tick*.92)+'" height="'+(h-8)+'" rx="'+Math.min(8,tick*.42)+'" fill="#98eadf" opacity=".085"/>';
      svg += '<rect x="'+(x-width/2)+'" y="'+top+'" width="'+width+'" height="'+(base-top)+'" fill="'+(rest?'#19253b':'#23344b')+'" rx="'+width*.29+'"/>';
      svg += '<rect x="'+(x-width/2)+'" y="'+y+'" width="'+width+'" height="'+(base-y)+'" rx="'+width*.25+'" fill="url(#light)" opacity="'+(selected?1:.74)+'"/>';
      svg += '<rect x="'+(x-width/2)+'" y="'+(y-1.5)+'" width="'+width+'" height="3" rx="1.5" fill="'+(selected?'#ecffff':rest?'#8999bb':'#98eadf')+'"/>';
      if (selected) svg += '<circle cx="'+x+'" cy="'+y+'" r="'+Math.min(tick*.34,4.5)+'" fill="#ecffff" style="filter:drop-shadow(0 0 5px #98eadf)"/>';
      if (i%stride===0) svg += '<text x="'+x+'" text-anchor="middle" y="'+(h-10)+'" class="'+(selected?'selected':'')+'">'+String(i).padStart(2,'0')+'</text>';
      svg += '<rect x="'+tick*i+'" y="0" width="'+tick+'" height="'+h+'" fill="transparent" data-hour="'+i+'"/>';
    });
    columns.innerHTML = svg;
  }

  function showSchedule() {
    const s = schedule;
    for (const button of $('modes').children) button.setAttribute('aria-pressed', String(button.dataset.mode === s.mode));
    $('wake').value = s.wake;
    $('sleep').value = s.sleep;
    $('nap').checked = s.nap_len > 0;
    $('napStart').value = s.nap_start;
    if (s.nap_len) $('napLength').value = s.nap_len;
    $('napStart').disabled = $('napLength').disabled = !s.nap_len;
    $('duration').textContent = '睡眠 ' + ((s.wake - s.sleep + 24) % 24) + ' 小时';
    $('cancel').hidden = !preview;
    $('scheduleNote').textContent = preview ? '预览中，应用后将替换全天目标' : '应用作息会重新生成全天节律';
  }

  function showValue(v) {
    const draft = v !== data.value;
    $('range').value = v;
    $('range').style.setProperty('--fill', v+'%');
    if (document.activeElement !== $('exact')) $('exact').value = v.toFixed(1);
    $('value').textContent = v.toFixed(1);
    $('state').textContent = draft ? '预览' : data.label;
    const diff = Math.round((v-data.target)*10)/10;
    $('diff').textContent = (diff > 0 ? '+' : '') + diff.toFixed(1);
    $('hintBox').hidden = draft || !data.hint;
    $('adjustLabel').textContent = data.mode === 'asleep' ? '睡眠中，当前精力固定为 0' :
      draft ? '尚未应用 · 当前 ' + data.value.toFixed(1) : '调整当前精力';
  }

  function accept(next, keepDraft = false) {
    const draft = keepDraft && data && Number($('range').value) !== data.value ? Number($('range').value) : null;
    data = next;
    if (!keepDraft || !preview) {
      schedule = {...data.schedule};
      points = data.editable.slice();
      preview = false;
    }
    const now = new Date();
    if (following) hour = now.getHours();
    $('currentTime').textContent = now.toTimeString().slice(0,5);
    $('target').textContent = data.target.toFixed(1);
    $('updated').textContent = data.updated_at || '—';
    $('cost').textContent = data.talk_cost ?? '—';
    $('hint').textContent = data.hint || '';
    $('range').disabled = $('exact').disabled = $('apply').disabled = data.mode === 'asleep';
    showValue(data.mode === 'asleep' ? data.value : draft ?? data.value);
    showSchedule();
    draw();
  }

  async function request(path, body) {
    const controller = new AbortController();
    const limit = setTimeout(() => controller.abort(), 15000);
    try {
      const options = {cache:'no-store',signal:controller.signal,nebulaFeedbackHandled:true};
      if (body) Object.assign(options,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)});
      const response = await fetch('/api/energy' + path, options);
      if (!response.ok) throw Error('Energy request failed');
      const d = await response.json();
      if (d?.ok !== true) throw Error('Energy request rejected');
      if (!body && path === '/schedule') {
        if (!d.presets || !Object.keys(d.presets).length) throw Error('No presets');
      } else if (!valid(d.value) || !valid(d.target) || !d.schedule || !keys.every(k => Number.isInteger(d.schedule[k])) ||
        !Array.isArray(d.editable) || d.editable.length !== 24 || !d.editable.every(valid) ||
        !Array.isArray(d.curve) || d.curve.length !== 24 || !d.curve.every(p => valid(p.target))) {
        throw Error('Invalid energy state');
      }
      return d;
    } finally { clearTimeout(limit); }
  }

  async function load(force = false) {
    if (busy || pending || reading || drag) return;
    if (!force && (document.hidden || ['point','exact'].includes(document.activeElement?.id))) return;
    const start = revision;
    reading = true;
    try {
      if (!presets) {
        const d = await request('/schedule');
        presets = d.presets;
        for (const [key, p] of Object.entries({...presets,custom:{label:'自定义'}})) {
          const button = document.createElement('button');
          button.textContent = p.label;
          button.dataset.mode = key;
          $('modes').append(button);
        }
      }
      const next = await request('');
      if (start !== revision || busy || drag) return;
      accept(next, !force);
      $('controls').disabled = false;
      if (retry || force) notice('');
    } catch {
      if (start !== revision) return;
      notice(data ? '刷新失败，当前显示上次读取的数值' : '暂时无法读取精力', () => load(!data || $('controls').disabled));
    } finally { reading = false; }
  }

  async function save(path, body, success) {
    if (busy) return;
    busy = true;
    revision++;
    pending = null;
    $('controls').disabled = true;
    notice('保存中…', null, 'working');
    try {
      const fresh = await request(path, body);
      if (path === '/curve' && fresh.editable.some((v,i) => Math.abs(v-body.points[i]) > .051)) throw Error('Curve mismatch');
      if (path === '/schedule' && !keys.every(k => fresh.schedule[k] === body[k])) throw Error('Schedule mismatch');
      if (path === '/set' && fresh.mode !== 'asleep' && fresh.value !== body.value) throw Error('Energy mismatch');
      if (path === '/schedule') preview = false;
      accept(fresh, path !== '/set');
      $('controls').disabled = false;
      notice(path === '/set' && fresh.mode === 'asleep' ? '已进入睡眠时段，当前精力为 0' : success);
    } catch {
      pending = {path,body};
      notice('未确认保存结果，可重试或重新读取', () => save(path, body, success));
    } finally { busy = false; }
  }

  function select(h, live = false) {
    hour = h;
    following = live;
    draw();
  }
  $('hour').onchange = e => select(Number(e.target.value));
  $('now').onclick = () => select(new Date().getHours(), true);
  $('point').onchange = e => {
    const input = e.target;
    if (!input.value || !input.validity.valid) {
      input.value = points[hour].toFixed(1);
      notice('请输入 0 到 100 的数值，最多一位小数');
      return;
    }
    if (preview || points[hour] === input.valueAsNumber) return;
    points[hour] = input.valueAsNumber;
    draw();
    save('/curve',{points:points.slice()},'已保存 '+clock(hour)+' 的目标精力');
  };
  $('point').onkeydown = e => { if (e.key === 'Enter') e.target.blur(); };
  const pick = x => Math.max(0,Math.min(23,Math.floor(24*(x-columns.getBoundingClientRect().left)/columns.clientWidth)));
  columns.onpointerdown = e => {
    if (drag || $('controls').disabled || e.button !== 0 || !e.isPrimary) return;
    if (document.activeElement === $('point')) $('point').blur();
    if ($('controls').disabled) return;
    revision++;
    const h = pick(e.clientX);
    drag = {id:e.pointerId,x:e.clientX,y:e.clientY,h,base:points[h]};
    columns.setPointerCapture(e.pointerId);
    e.preventDefault();
    select(h);
  };
  columns.onpointermove = e => {
    if (drag?.id !== e.pointerId) return;
    const dx = e.clientX-drag.x, dy = e.clientY-drag.y;
    if (!drag.axis && Math.max(Math.abs(dx),Math.abs(dy)) < 6) return;
    drag.axis ||= preview || Math.abs(dx) >= Math.abs(dy) ? 'time' : 'value';
    if (drag.axis === 'time') {
      const h = pick(e.clientX);
      if (h !== hour) select(h);
    } else {
      points[hour] = bound(drag.base-dy*100/(columns.clientHeight-49));
      draw();
    }
  };
  columns.onpointerup = e => {
    if (drag?.id !== e.pointerId) return;
    const changed = drag.axis === 'value' && points[drag.h] !== drag.base;
    drag = null;
    if (changed) save('/curve',{points:points.slice()},'已保存 '+clock(hour)+' 的目标精力');
  };
  columns.onlostpointercapture = columns.onpointercancel = e => {
    if (drag?.id !== e.pointerId) return;
    points[drag.h] = drag.base;
    drag = null;
    draw();
  };
  $('range').oninput = $('exact').oninput = e => {
    revision++;
    if (e.target.validity.valid && valid(e.target.valueAsNumber)) showValue(e.target.valueAsNumber);
  };
  $('exact').onchange = e => {
    if (!e.target.value || !e.target.validity.valid) {
      showValue(data.value);
      e.target.value = data.value.toFixed(1);
      notice('请输入 0 到 100 的数值，最多一位小数');
    }
  };
  $('apply').onclick = () => {
    if (data.mode === 'asleep') return;
    const value = Number($('range').value);
    save('/set',{value},'当前精力已设为 '+value.toFixed(1));
  };
  let resetUntil = 0, resetTimer;
  $('reset').onclick = () => {
    if (Date.now() > resetUntil) {
      resetUntil = Date.now()+4000;
      $('reset').textContent = '再次点击确认恢复';
      resetTimer = setTimeout(() => $('reset').textContent='恢复默认曲线',4000);
      return;
    }
    clearTimeout(resetTimer);
    resetUntil = 0;
    $('reset').textContent = '恢复默认曲线';
    save('/curve',{points:data.curve.map(p => p.target)},'已恢复默认曲线，作息不变');
  };

  // Mirror energy.model.build_curve only for an unsaved schedule preview.
  function previewSchedule(s) {
    revision++;
    preview = true;
    schedule = s;
    const awake = (s.sleep-s.wake+24)%24 || 16;
    points = Array.from({length:24},(_,i) => {
      const elapsed = (i-s.wake+24)%24;
      const base = elapsed >= awake ? 0 : elapsed <= 3 ? 45+43*(elapsed/3) : 88-68*((elapsed-3)/Math.max(1,awake-3));
      const nap = (i-s.nap_start+24)%24 < s.nap_len;
      const v = base-(nap?12:0);
      // Python rounds exact half-decimal ties to the even tenth.
      return v % .5 === .25 ? Math.floor(v * 10) / 10 : Math.max(0, Number(v.toFixed(1)));
    });
    showSchedule();
    draw();
  }
  $('modes').onclick = e => {
    const mode = e.target.dataset.mode;
    if (!mode) return;
    if (mode === 'custom') {
      schedule = {...schedule,mode};
      showSchedule();
    } else {
      const {wake,sleep,nap_start,nap_len} = presets[mode];
      previewSchedule({mode,wake,sleep,nap_start,nap_len});
    }
  };
  for (const id of ['wake','sleep','nap','napStart','napLength']) {
    $(id).onchange = () => previewSchedule({
      mode:'custom',wake:Number($('wake').value),sleep:Number($('sleep').value),
      nap_start:Number($('napStart').value),nap_len:$('nap').checked ? Number($('napLength').value) : 0
    });
  }
  $('cancel').onclick = () => { preview = false; accept(data,true); };
  $('applySchedule').onclick = () => {
    if (!preview) { previewSchedule(schedule); notice('已预览全天节律，再次点击应用作息'); return; }
    save('/schedule',{...schedule},'作息已应用，全天节律已更新');
  };
  new ResizeObserver(draw).observe(columns);
  load(true);
  setInterval(() => load(), 30000);
  document.addEventListener('visibilitychange', () => { if (!document.hidden) load(); });
})();
