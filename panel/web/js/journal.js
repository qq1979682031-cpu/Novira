// 星屿手记 — reading preferences stay in this browser. Writing uses the existing diary job.
(() => {
 'use strict';
 const shadow=document.getElementById('journal-host').attachShadow({mode:'open'});
 shadow.append(document.getElementById('journal-template').content.cloneNode(true));
 const root=shadow.getElementById('nv-journal');
 const themes=['dust','galaxy','nebula','constellation'];
 const TAU=2*Math.PI,{sin,cos,min,max,sqrt,abs,pow,round,floor}=Math;
 const clamp=(x,a=0,b=1)=>min(b,max(a,x));
 const P=[
 ['#f7edd8','#3b3026','#816443','#b38447','#28232a','#f1d394','#523824'],
 ['#e8edf0','#192d48','#486480','#5f7796','#132849','#c9e1ff','#283f64'],
 ['#faf0ef','#50394b','#93607c','#ab6f91','#664c71','#ffe0e9','#89628b'],
 ['#eef0de','#223b37','#4e6c59','#56796b','#123c3a','#c9dfbc','#335f50']
 ];
 const serif='"Songti SC",SimSun,"Noto Serif CJK SC",serif';
 const kai='KaiTi,STKaiti,"Kaiti SC","Songti SC","Noto Serif CJK SC",serif';
 const rom='Georgia,"Times New Roman",serif';
 const sans='"Segoe UI","Microsoft YaHei",sans-serif';
 function random(seed){return ()=>((seed=seed*16807%2147483647)/2147483647)}
 function canvas(w,h,z=2){let c=document.createElement('canvas');c.width=round(w*z);c.height=round(h*z);const g=c.getContext('2d');g.scale(c.width/w,c.height/h);return g}
 function fill(g,x,y,w,h,c){g.fillStyle=c;g.fillRect(x,y,w,h)}
 function dot(g,x,y,r,c){g.beginPath();g.arc(x,y,r,0,TAU);g.fillStyle=c;g.fill()}
 function circ(g,x,y,r,c,l=.6){g.beginPath();g.arc(x,y,r,0,TAU);g.strokeStyle=c;g.lineWidth=l;g.stroke()}
 function line(g,x,y,X,Y,c,l=.7){g.beginPath();g.moveTo(x,y);g.lineTo(X,Y);g.strokeStyle=c;g.lineWidth=l;g.stroke()}
 function grad(g,x,y,X,Y,...cs){let f=g.createLinearGradient(x,y,X,Y);cs.forEach((a,i)=>f.addColorStop(i/(cs.length-1),a));return f}
 function box(g,x,y,w,h,r,c){g.beginPath();g.roundRect(x,y,w,h,r);g.fillStyle=c;g.fill()}
 function txt(g,text,x,y,size,c,face=serif,align='left',sp=0){
  g.save();g.fillStyle=c;g.font=size+'px '+face;g.textAlign=align;g.textBaseline='middle';g.letterSpacing=sp+'px';g.fillText(text,x,y);g.restore()
 }
 function star(g,x,y,r,c){
   g.fillStyle=c;g.beginPath();g.moveTo(x,y-r);g.quadraticCurveTo(x+r*.09,y-r*.09,x+r*.71,y);g.quadraticCurveTo(x+r*.09,y+r*.09,x,y+r);g.quadraticCurveTo(x-r*.1,y+r*.1,x-r*.72,y);g.quadraticCurveTo(x-r*.09,y-r*.09,x,y-r);g.fill()
 }
 function image(g,im,x,y,w,h,focus=.68){
  if(!im.naturalWidth){
    fill(g,x,y,w,h,grad(g,x,y,x,y+h,P[k][4],P[k][6],P[k][4]));
    let rng=random(91);for(let i=0;i<120;i++)dot(g,x+rng()*w,y+rng()*h,rng(),P[k][5]);return
  }
  let iw=im.naturalWidth,ih=im.naturalHeight,s=max(w/iw,h/ih);
  g.save();g.beginPath();g.rect(x,y,w,h);g.clip();g.drawImage(im,x+(w-s*iw)*focus,y+(h-s*ih)*.47,s*iw,s*ih);g.restore()
 }
 const grain=canvas(193,193,1),noise=random(134);
 const mat=grain.createImageData(193,193);
 for(let j=0;j<mat.data.length;j+=4){const t=noise();mat.data[j]=mat.data[j+1]=mat.data[j+2]=t>.53?255:19;mat.data[j+3]=floor(noise()*22)}
 grain.putImageData(mat,0,0);
 function texture(g,w,h,opacity=1){
  g.save();g.globalAlpha=opacity;fill(g,0,0,w,h,g.createPattern(grain.canvas,'repeat'));
  let R=random(914);
  for(let n=0;n<1200;n++){const x=R()*w,y=R()*h;line(g,x,y,x+R()*3,y+R()*1.2,R()>.5?'#4c321616':'#fff8e742',.34)}
  g.restore()
 }
 function pine(g,x,y,h,c,R){
   line(g,x,y,x,y-h,c,h*.017);g.fillStyle=c;
   for(let j=0;j<2;j++){
    const d=j===0?1:-1;
    g.beginPath();g.moveTo(x,y-h);
    for(let k=2;k<24;k++){
     const f=k/26;g.lineTo(x+d*h*f*(.08+R()*.15),y-h+h*f);g.lineTo(x+d*h*f*.06,y-h+h*(f-.052))
    }
    g.lineTo(x,y-h*.14);g.fill()
   }
 }
 function mountains(g,w,h,palette,near,trees=true,seed=29){
   let R=random(seed),p=palette.length;
   for(let k=0;k<p;k++){
    let pts=[];
    for(let x=0;x<=w;x+=1){
     const t=x/w, d=abs(t-.52),u=16.6*t+1.7*k;
     let height=h*(.61+k*.064+d*(-.22+.14*sin(u*.47))+(.042*cos(u)+.032*sin(u*2.2)+.009*cos(u*6)+.004*sin(u*23))*(1-k/p)+R()*.011);
     pts.push([x,height]);
    }
    g.beginPath();g.moveTo(0,h);for(let [x,y] of pts)g.lineTo(x,y);g.lineTo(w,h);g.closePath();g.fillStyle=grad(g,0,h*(.46+k*.064),0,h*(.73+k*.064),palette[k],palette[k],near);g.fill();
    if(k>=p-2&&trees)for(let j=0;j<w*1.3;j++){
     let [x,y]=pts[floor(R()*pts.length)];pine(g,x,y+h*.012,h*(.013+.06*R()*abs(x/w-.5)),palette[k],R)
    }
   }
 }
 function lake(g,w,h,R,cols,light){
   let y=h*.80;fill(g,0,y,w,h-y,grad(g,0,y,0,h,...cols));
   for(let n=0;n<1000;n++){
     const t=R(),x=w*R(),sz=w*(.003+.055*t)*R();
     fill(g,x,y+h*t*.20,sz,.25+R()*.64,abs(x/w-.47)<.01+t*.2*R()?light:n%3?'#ffedd329':'#06133327');
   }
 }
 function chart(g,x,y,s,c,kind,seed){
   const R=random(680+seed);g.save();g.translate(x,y);
   [1,.97,.79,.6].forEach((r,i)=>circ(g,0,0,r*s,c,i===2?.85:.36));
   for(let j=0;j<120;j++){
     let a=j*TAU/120,t=j%10===0?.87:j%5===0?.915:.945;
     line(g,s*t*cos(a),s*t*sin(a),s*.97*cos(a),s*.97*sin(a),c,j%10===0?1:.38);
   }
   for(let n=0;n<85;n++){let a=R()*TAU,d=R()*.88*s;dot(g,d*sin(a),d*cos(a),R()*.85,c)}
   for(let a of [0,Math.PI*.5,Math.PI,Math.PI*1.5])star(g,cos(a)*s,sin(a)*s,6,c);
   if(kind===0){
    g.rotate(-.37);g.beginPath();g.ellipse(0,0,s*.81,s*.144,0,0,TAU);g.strokeStyle=c;g.lineWidth=.95;g.stroke();
    const metal=grad(g,-s*.3,-s*.25,s*.3,s*.3,'#ffefbb','#c89545','#e5c17b','#af7741');
    dot(g,0,0,.347*s,metal);circ(g,0,0,.386*s,c,.75);
    g.beginPath();g.ellipse(0,0,s*.81,s*.144,0,0,Math.PI);g.strokeStyle='#fcf0d9';g.lineWidth=3;g.stroke();g.lineWidth=1;g.strokeStyle=c;g.stroke();
    dot(g,-s*.53,-s*.32,s*.052,c);dot(g,s*.4,s*.37,s*.025,c);
   }else{
     star(g,0,0,s*.53,c);g.rotate(.785);star(g,0,0,s*.29,c)
   }g.restore()
 }
 function flowers(g,x,y,s,color,seed){
  let R=random(seed);g.save();g.translate(x,y);g.scale(s,s);
  for(let l=0;l<3;l++){
   let endX=[-45,26,8][l],endY=[-81,-101,-130][l];
   for(let j=0;j<9;j++){
    const t=(j+1)/10,xx=endX*t+9*sin(t*3),yy=endY*t;
    line(g,xx,yy,endX*(t-.1)+9*sin((t-.1)*3),endY*(t-.1),'#78764a',.95);
    let a=(j%2?1:-1)*(1.3-t*.54);
    g.save();g.translate(xx,yy);g.rotate(a);
    g.beginPath();g.moveTo(0,0);g.quadraticCurveTo(-6,-6,0,-16);g.quadraticCurveTo(5,-8,0,0);g.fillStyle=j%2?'#7e884f':'#939365';g.fill();g.restore()
   }
   line(g,endX*.9+9*sin(2.7),endY*.9,endX,endY,'#78764a');
   for(let k=0;k<6;k++){
    let t=k/6*TAU,xx=endX+(R()-.5)*29,yy=endY+R()*29;
    line(g,endX,endY+16,xx,yy,'#899056');
    g.save();g.translate(xx,yy);g.rotate(t);const sz=R()*3.4+3;
    for(let m=0;m<5;m++){g.rotate(TAU/5);g.beginPath();g.ellipse(0,sz,sz*.59,sz*1.12,R()*.4,0,TAU);g.fillStyle=grad(g,0,0,0,sz*2,color,'#dfacc7da');g.fill()}
    dot(g,0,0,sz*.51,'#d9a456');dot(g,1,0,sz*.23,'#fff2b5');g.restore()
   }
  }g.restore()
 }
 function keepsake(g,x,y,r,idx,color){
   g.save();g.translate(x,y);g.scale(r,r);g.strokeStyle=color;g.lineWidth=.021;g.lineCap='round';
   let R=random(idx+493);
   if(idx===0){
    g.rotate(.38);
    for(let j=-32;j<=32;j++){
     let a=j/31,rr=abs(j)<=1?.8:1.2+R()*.067;
     line(g,0,.33,sin(a)*rr,.33-rr*cos(a),color,.023);
    }
    line(g,0,.33,0,.98,color,.045);
   }else if(idx===1){
    for(let v of [1,-1]){
     g.save();g.translate(0,.37);g.scale(v,v);g.rotate(v*.15);
     g.beginPath();g.moveTo(0,0);g.bezierCurveTo(.81,.08,.75,-.63,.97,-1.03);g.bezierCurveTo(.35,-1,.02,-.87,0,0);g.stroke();
     line(g,.01,0,.97,-1.03,color,.03);
     for(let j=.2;j<.8;j+=.13){line(g,j*.94,-j,j-.04,-j-.23,color,.02);line(g,j*.94,-j,j+.17,-j+.01,color,.02)}
     g.restore()
    }
    line(g,0,.37,-.11,.98,color,.045);
   }else if(idx===2){
    g.beginPath();g.moveTo(-1.02,.15);g.bezierCurveTo(-.93,-.98,.93,-.98,1.02,.15);
    for(let j=0;j<4;j++)g.quadraticCurveTo(.76-j*.51,-.11,.51-j*.51,.15);
    g.stroke();line(g,0,-.81,0,.67,color,.031);
    g.beginPath();g.arc(-.16,.67,.16,0,Math.PI);g.stroke();
    for(let n=0;n<14;n++){let xx=R()*2.1-1.05;line(g,xx,-.96,xx-.064,-.81,color,.019)}
   }else if(idx===3){
    g.shadowBlur=r*.91;g.shadowColor='#fff9b0';dot(g,-.39,-.12,.414,'#fff5d4');dot(g,.68,.14,.489,'#ffedac');
   }else{
    dot(g,0,.15,.77,'#f9b363');line(g,0,-.63,.08,-.94,color,.065);
    g.beginPath();g.ellipse(.42,-.77,.38,.13,-.39,0,TAU);g.fillStyle='#adc288';g.fill()
   }
   g.restore()
 }
 function frontArt(g,w,h,k,entry,mini){
  const idx=entry.seed;
  let R=random(idx*72+39);let [paper,ink,dim,bronze,leather,gold]=P[k];let cx=w*.5,s=min(w*.35,h*.26);
  g.save();g.beginPath();g.rect(0,0,w,h);g.clip();fill(g,0,0,w,h,paper);
  if(k===0){
   fill(g,0,0,w,h,grad(g,0,0,0,h,'#f9efd7','#f5e9cf','#e8d9b5'));
   for(let j=0;j<560;j++){dot(g,w*R(),R()*h,(R()**6*1.6+.22),'#99673566')}
   mountains(g,w,h,['#c1b49a','#988d74','#62675d','#394746'],'#efdfbf',true,idx+22);
   lake(g,w,h,R,['#eee3c4','#c7b898','#857860'],'#ffefb6bf');
   if(entry.order===entries.length-1||idx%5===3)chart(g,cx,h*(mini?.37:.342),s,bronze,0,idx);
   else{
    chart(g,cx,h*(mini?.37:.342),s,bronze,1,idx);
    dot(g,cx,h*(mini?.37:.342),s*.58,'#f6ebd2');keepsake(g,cx,h*(mini?.37:.342),s*.415,idx%5,'#b1854b')
   }
   for(let n=0;n<170;n++){let x=n%2?w*R()*.375:w*(1-R()*.36),y=h*(.94+.07*R());pine(g,x,y+h*.06,h*(.05+R()*.26)*(abs(x/w-.5)*2),n%3?'#253332':'#354443',R)}
   for(let n=0;n<220;n++){let x=w*R(),y=h*(.76+R()*.24);dot(g,x,y,R()*1.18,'#ffcd78aa')}
   for(let i=0;i<12;i++)star(g,R()*w,R()*h*.4,1+R()*5,bronze);
   if(!mini){txt(g,'N O V I R A',cx,h*.047,10.6,dim,rom,'center',1.3);g.shadowBlur=8;g.shadowColor='#18140d';txt(g,'星  屿  手  记',cx,h*.673,12,'#fff9e7',serif,'center',2)}
  }else if(k===1){
   image(g,skies[k],0,0,w,h,.733);
   fill(g,0,0,w,h,grad(g,0,0,0,h,'#04132688','#0c234011','#2d679188','#08162d'));
   const pts=Array.from({length:8},(_,j)=>[w*(.13+.11*j),h*(.245+.093*sin(j*2+idx))]);
   pts.forEach(([x,y],i)=>{if(i)line(g,...pts[i-1],x,y,'#e1f7ff94',.7);circ(g,x,y,4,'#b6d9ff9e');star(g,x,y,6,'#f3ffff')});
   mountains(g,w,h,['#5375a3','#385484','#182e50'],'#213f6a',false,idx*34+2);
   lake(g,w,h,R,['#6183a6','#16294c','#0a1830'],'#d9eaff9e');
   g.beginPath();g.moveTo(0,h*.72);g.lineTo(.32*w,h*.745);g.lineTo(.5*w,h*.81);g.lineTo(.79*w,h*.9);g.lineTo(w,h);g.lineTo(0,h);g.fillStyle='#07152b';g.fill();
   for(let j=0;j<42;j++)pine(g,w*R()*.22,h*.78,h*(.04+.12*R()),'#07152b',R);
   let x=w*.295,y=h*.61;fill(g,x-4,y,8,.16*h,'#e3dbc6');fill(g,x-4,y,3,.16*h,'#92a1b2');fill(g,x-6,y,12,4,'#182033');
   g.save();g.translate(x,y-4);g.fillStyle=grad(g,0,0,w*.7,0,'#fff4d68f','#fff4d600');g.beginPath();g.moveTo(0,0);g.lineTo(w*.7,-h*.12);g.lineTo(w*.7,h*.034);g.fill();star(g,0,0,11,'#fff5d0');dot(g,0,0,3,'#fff');g.restore();
   if(!mini){
    txt(g,'星 海 来 信',cx,h*.097,15,'#d8eaff',serif,'center',4);
    txt(g,'N O V I R A    /    '+entry.date.slice(0,4).split('').join(' '),cx,h*.936,10,'#d6ddeb',rom,'center',1.6)
   }
  }else if(k===2){
   fill(g,0,0,w,h,grad(g,0,0,w,h,'#f5e5ed','#efe1db','#edd6e9'));
   for(let i=0;i<w;i+=15)for(let j=0;j<h;j+=15)dot(g,i,j,.67,'#88577742');
   if(mini){image(g,skies[2],0,0,w,h);flowers(g,w*.78,h*1.3,.77,'#a25889',155)}
   else{
    g.save();g.translate(cx,h*.42);g.rotate(-.094);
    const a=w*.65,b=h*.48;
    g.shadowColor='#341b3644';g.shadowBlur=18;g.shadowOffsetY=7;
    fill(g,-a*.5,-b*.5,a,b,'#fffaf3');g.shadowColor='transparent';
    image(g,skies[2],-a/2+9,-b/2+10,a-18,b*.76,.57+(idx%5)*.022);
    keepsake(g,0,-b*.14,a*.143,idx%5,'#fff2db');
    txt(g,entry.date.replaceAll('-',' . '),-a*.035,b*.395,clamp(a*.055,12,17),ink,kai,'center',.9);
    g.rotate(.055);fill(g,-a*.21,-b*.5-9,a*.42,24,'#dcc49bb8');
    for(let i=0;i<10;i++)line(g,a*(R()-.5)*.42,-b*.5-8,a*(R()-.5)*.42,-b*.5+13,'#fff6de5b',.41);
    g.restore();
    g.save();g.translate(w*.73,h*.88);g.rotate(.41);flowers(g,0,0,w/300,'#95588c',idx*33+44);fill(g,-26,-28,55,18,'#d6b99bbc');g.restore();
    g.save();g.translate(w*.25,h*.115);g.rotate(-.24);circ(g,0,0,w*.079,'#ae607c',1);circ(g,0,0,w*.066,'#ae607c',.54);txt(g,['JAN','FEB','MAR','APR','MAY','JUN','JUL','AUG','SEP','OCT','NOV','DEC'][Number(entry.date.slice(5,7))-1]||'NOVIRA',0,0,12,dim,rom,'center',2);g.restore();
    g.save();g.translate(w*.293,h*.816);g.rotate(-.12);txt(g,'星屿手记',0,0,19,dim,kai,'center',1);g.restore();
    for(let j=0;j<13;j++)star(g,R()*w*.92,h*(j%2?.84:.14)+R()*h*.09,2+R()*5,'#b78759');
   }
  }else{
   image(g,skies[3],0,0,w,h,.74);
   fill(g,0,0,w,h,grad(g,0,0,0,h,'#06213810','#b8fcef06','#17434811','#002c3b80'));
   let x=w*.35,y=h*.71;
   fill(g,0,y,w*.72,h*.14,grad(g,0,y,0,y+h*.14,'#477582','#183947','#092531'));
   for(let i=0;i<100;i++)pine(g,R()*w*.66,y+R()*19,h*(.06+.19*R()),'#132e3a',R);
   fill(g,x,y,w*.18,h*.064,'#754b34');
   for(let j=0;j<3;j++){g.save();g.shadowColor='#ff9627';g.shadowBlur=17;fill(g,x+5+j*w*.055,y+h*.013,w*.023,h*.03,'#ffdb83');g.restore()}
   g.beginPath();g.moveTo(x-6,y);g.lineTo(x+5,y-h*.053);g.lineTo(x+w*.155,y-h*.053);g.lineTo(x+w*.18+4,y);g.fillStyle='#b3c8c6';g.fill();
   for(let j=0;j<165;j++){
     const u=R(),clearance=clamp((abs(u-.44)-.1)*4);
     pine(g,w*u,h*(1.06+R()*.12),h*(.24+R()*(.052+clearance*.24)),'#09232c',R)
   }
   if(!mini){txt(g,'湖 畔 手 记',cx,h*.897,17,'#e2fdef',serif,'center',4);txt(g,'N O V I R A    ·    N O R T H',cx,h*.944,10,'#a7d2cf',rom,'center',1)}
  }
  g.restore()
 }


 // Offsets always refer to the unmodified entry. Keep the same passage after reflow.
 const measure=canvas(2,2,1);
 const segmenter=globalThis.Intl?.Segmenter?new Intl.Segmenter('zh',{granularity:'grapheme'}):null;
 function paginate(entry,w,h,mob){
   const paperTop=mob?round(h*.213):0;
   const span=h-paperTop,pad=round(w*(mob?.084:.103)),width=w-2*pad;
   const size=clamp(w*.045,mob?16:16.8,mob?19:22);
   const base=paperTop+clamp(span*.23,76,124);
   const bottom=h-clamp(span*.128,42,73);
   const count=max(3,floor((bottom-base)/(size*1.66)));
   const step=(bottom-base)/count;
   let lines=[];
   const ctx=measure;
   ctx.font=size+'px '+kai;ctx.letterSpacing='0px';
   const raw=entry.text;
   let start=0;
   // The date is already printed on the page. Suppress only an exact,
   // standalone duplicate of it, never a title or part of the narrative.
   const dateLine=raw.match(/^\s*(?:日记日期[：:]\s*)?(\d{4})[年./-](\d{1,2})[月./-](\d{1,2})日?[ \t]*(?:日记)?[ \t]*\r?\n\s*/);
   if(dateLine&&[dateLine[1],dateLine[2].padStart(2,'0'),dateLine[3].padStart(2,'0')].join('-')===entry.date&&dateLine[0].length<raw.length)start=dateLine[0].length;
   for(const part of raw.slice(start).split('\n')){
     const clean=part.replace(/\r$/,'');
     const chars=segmenter?Array.from(segmenter.segment(clean),v=>v.segment):Array.from(clean);
     let index=0,offset=start;
     if(!chars.length)lines.push({text:'',offset});
     while(index<chars.length){
       let end=Math.min(chars.length,index+floor(width/size));
       const fits=n=>ctx.measureText(chars.slice(index,n).join('')).width<=width-.5;
       while(end>index+1&&!fits(end))end--;
       while(end<chars.length&&fits(end+1))end++;
       if(chars.length-end===1&&end-index>5)end-=2;
       while(end>index+1&&('，。？！：、；）】》」”’…'.includes(chars[end])||'（【《「“‘'.includes(chars[end-1])))end--;
       const text=chars.slice(index,end).join('');
       lines.push({text,offset});offset+=text.length;index=end;
     }
     start+=part.length+1;
   }
   const pages=[];
   // Empty lines separate paragraphs but must not become a blank leaf.
   const compact=lines.filter((line,i)=>line.text.trim()||(i>0&&i<lines.length-1&&lines[i-1].text.trim()));
   lines=compact.length?compact:[{text:'',offset:0}];
   for(let i=0;i<lines.length;){
     if(i>0&&!lines[i].text.trim()){i++;continue}
     const remaining=lines.length-i;
     const take=remaining===count+1&&count>3?count-2:count;
     pages.push(lines.slice(i,i+take));i+=take;
   }
   const spreads=[];
   for(let i=0;i<pages.length;){
     const pair=!mob&&i>0&&i+1<pages.length;
     const offset=pages[i][0].offset;
     spreads.push({left:pair?i++:null,right:i++,offset})
   }
   return {w,h,mob,paperTop,pad,width,size,base,count,step,pages,spreads}
 }
 function writePage(g,entry,layout,k,number){
   const {w,h,mob,paperTop:top,pad,size,base,step,pages,count}=layout;
   const [paper,ink,dim,foil]=P[k], [year,m,d]=entry.date.split('-');
   const weekday='星期'+'日一二三四五六'[new Date(+year,+m-1,+d).getDay()];
   const span=h-top, last=number===pages.length-1;
   fill(g,0,0,w,h,grad(g,0,0,w*.5,h,paper,'#fffaf2',paper));
   if(k===1||k===3)fill(g,0,0,w,h,paper+'ac');
   if(mob)frontArt(g,w,top,k,entry,true);
   const hd=top+(base-top)*.35, title=m+' 月 '+d+' 日',r=clamp(w/365,.78,1.28);
   const tm=entry.time.slice(0,5);
   if(k===1){
     txt(g,d,pad,top+(base-top)*.5,44*r,ink,rom);
     const x=pad+64*r;
     line(g,x,hd-3,x,hd+29,foil);
     txt(g,year+'  /  '+m,x+13,hd+3,12,dim,rom,'left',.8);
     txt(g,weekday+'  '+tm,x+13,hd+23,12,ink,serif);
     for(let i=pad;i<w-pad+1;i+=13)for(let j=base;j<h-33;j+=13)dot(g,i,j,.6,'#62779041');
   }else if(k===2){
     g.save();g.translate(pad,hd+3);g.rotate(-.046);
     txt(g,title,0,0,min(29*r,30),ink,kai,'left',.4);
     line(g,0,17,min(w*.42,156),15,'#cc76955c',3.6);g.restore();
     txt(g,year+'     '+weekday+'    '+tm,pad,base-15,13,dim,kai,'left',.38);
     g.save();g.globalAlpha=.52;flowers(g,w*.12,h+17,min(w*.00132,span*.00097),'#885272',entry.seed+74);g.restore()
   }else{
     txt(g,year+' 年   ·   '+weekday,pad,hd-4,13,dim,serif,'left',.65);
     txt(g,title,pad,base-25,min(clamp(26*r,20,31),(base-top)*.282),ink,kai,'left',.9);
     const y=base-5;
     line(g,pad,y,w-pad-19,y,foil+'9d',.78);
     star(g,w-pad-6,y,6,foil);dot(g,w-pad-15,y,1,foil);
     if(k===3){
       g.save();g.translate(0,h-span*.147);g.globalAlpha=.34;
       mountains(g,w,span*.15,['#a1b497','#85a298','#597a76','#3d6c65'],'#90ad94',true,entry.seed);
       let R=random(entry.seed);
       for(let z=0;z<27;z++)pine(g,w*.075*R(),span*.16,span*.13*R(),'#194b43',R);
       g.restore()
     }
   }
   if(k===0||k===2)for(let i=1;i<=count;i++)line(g,pad,base+i*step,w-pad,base+i*step,foil+(k===2?'42':'4c'),.65);
   pages[number].forEach(({text},n)=>{
     g.save();g.font=size+'px '+kai;g.fillStyle=ink;g.textBaseline='middle';
     g.fillText(text,pad,base+(n+.51)*step,w-pad*2);g.restore()
   });
   const foot=(h+base+step*count)*.5;
   if(k===0||k===3)txt(g,tm,pad,foot,13,dim,rom,'left',1.2);
   if(k===1)txt(g,'NO.  '+String(entry.order+1).padStart(2,'0'),pad,foot,12,dim,rom,'left',1);
   if(pages.length>1)txt(g,(number+1)+'  /  '+pages.length,w*.5,foot,13,dim,rom,'center',.7);
   const author=String(window.BRAND_NAME||'').trim();
   if(last&&author){
     g.save();g.translate(w-pad-25,foot);g.rotate(-.08);
     g.font=min(25*r,27)+'px '+kai;g.textAlign='right';g.textBaseline='middle';g.fillStyle=ink;
     g.fillText(author,0,0,w*.22);g.restore();
     if(!k){
       g.save();g.translate(w-pad-6,foot+1);g.rotate(.041);box(g,-8,-9,16,18,2,'#ac4933');txt(g,'記',0,1,13,paper,kai,'center');g.restore()
     }else{star(g,w-pad-10,foot,5,foil);star(g,w-pad-4,foot-6,3,foil)}
   }else{star(g,w-pad-8,foot,5,foil);star(g,w-pad-2,foot-6,3,foil)}
 }
 function page(entry,layout,k,number,left){
   const {w,h,mob}=layout,g=canvas(w,h);
   if(number===null)frontArt(g,w,h,k,entry,false);else writePage(g,entry,layout,k,number);

   texture(g,w,h,.64);
   if(left){g.translate(w,0);g.scale(-1,1)}
   const bw=w*(mob?.057:.125);
   fill(g,0,0,bw,h,grad(g,0,0,bw,0,'#190f0be0','#3b221952','#331c112d','#2f160915','#f7e6c00d','#fff6de00'));
   fill(g,bw*.69,0,bw*1.55,h,grad(g,bw*.69,0,bw*2.24,0,'#fffded00','#fffded21','#fffded00'));
   fill(g,w-9,0,9,h,grad(g,w-9,0,w,0,'#2b1d1000','#3d280c0a','#32170c25'));
   line(g,w-1,2,w-1,h-2,'#fff9e1b6');
   return g.canvas
 }
 function cover(w,h,k,year){
   const g=canvas(w,h),[paper,ink,dim,foil,leather,gold,edge]=P[k],cx=w*.522;
   fill(g,0,0,w,h,grad(g,0,0,w,h,edge,leather,leather,'#121520'));
   g.save();g.globalAlpha=k===1?.53:k===3?.44:.15;image(g,skies[k],0,0,w,h,.7);g.restore();
   texture(g,w,h,1.1);
   fill(g,0,0,.078*w,h,grad(g,0,0,.078*w,0,'#0005','#fff3','#0000','#0007','#f9eda833','#0000'));
   let gap=.062*w;
   g.save();g.strokeStyle=gold+'91';g.lineWidth=1;g.setLineDash([2,3]);g.beginPath();g.roundRect(gap*.4,gap*.4,w-gap*.8,h-gap*.8,5);g.stroke();g.restore();
   for(let d of [0,4]){
    let a=gap+d;
    g.strokeStyle=gold+(d?'65':'cf');g.lineWidth=d?.55:.98;g.strokeRect(a+gap*.56,a,w-a*2-gap*.56,h-a*2);
    if(!d)for(let x of [a+gap*.56,w-a])for(let y of [a,h-a])star(g,x,y,8,gold)
   }
   const R=random(137);
   for(let j=0;j<85;j++)star(g,w*(.13+R()*.75),h*(.16+.39*R()),.5+R()*2,gold+'9b');
   txt(g,'N O V I R A',cx,h*.139,13,gold,rom,'center',3.25);
   let s=min(h*.182,w*.269);
   chart(g,cx,h*.383,s,gold,k,3);
   if(k===2)flowers(g,cx,h*.518,s/79,'#efc4de',214);
   if(k===3){g.save();g.beginPath();g.arc(cx,h*.383,s*.795,0,TAU);g.clip();g.translate(cx-s,h*.383-s);mountains(g,2*s,2*s,['#6a9390','#517871','#214438'],leather,true);g.restore()}
   txt(g,'星屿手记',cx,h*.669,min(31,w*.085),gold,serif,'center',6);
   line(g,cx-s*.56,h*.752,cx+s*.56,h*.752,gold+'9a');star(g,cx,h*.752,6,gold);
   txt(g,'手  记  ·  '+year,cx,h*.836,14,gold,serif,'center',3);
   return g.canvas
 }
 function binding(g,x,w,h,k,closed){
    const [paper,ink,dim,foil,skin,gold,edge]=P[k];
    g.save();g.translate(x,0);
    g.shadowColor='#000a';g.shadowBlur=12;g.shadowOffsetY=9;
    box(g,-8,-7,w+16,h+20,8,skin);g.shadowColor='transparent';
    box(g,-7,-6,w+14,h+17,7,grad(g,0,0,w,0,edge,skin,edge,skin,edge));
    g.strokeStyle=gold+'60';g.lineWidth=.9;g.stroke();
    for(let i=7;i>0;i--){
     let side=i*.65;
     box(g,-side,i*.79-1,w+side*2,h+2,3,i%2?paper:dim);
     g.strokeStyle=i%2?'#26120669':'#ede2d9a8';g.lineWidth=.62;g.stroke()
    }
    if(!closed)fill(g,w/2-3,-5,6,h+15,'#140b0b9e');
    g.restore()
 }

 function rustle(){
   if(!sound||!window.AudioContext)return;
   try{
    ac??=new AudioContext();if(ac.state==='suspended')ac.resume().catch(()=>{});
    let clip=ac.createBuffer(1,round(.4*ac.sampleRate),ac.sampleRate),a=clip.getChannelData(0),x=0;
    for(let i=0;i<a.length;i++){let u=i/a.length;x=.75*x+(Math.random()-.5)*.25;a[i]=x*(.13+.27*sin(u*9)**2)*sin(u*Math.PI)}
    const src=ac.createBufferSource();src.buffer=clip;src.connect(ac.destination);src.start()
   }catch{}
 }
   function clear(){g.clearRect(-W*.04,-H*.06,W*1.09,H*1.14)}
   function stamp(im,x){g.drawImage(im,x,0,w,H)}
   function paint(){
    if(!W||!desk.clientWidth)return;
    clear();
    if(closed){
     let x=(W-w)/2;
     binding(g,x,w,H,k,true);stamp(pages(null)[0],x);return
    }
    binding(g,0,W,H,k,mob);
    const [l,r]=pages(here());if(l)stamp(l,0);stamp(r,mob?0:w)
   }
   function curl(to,t,dir){
    if(!W||!desk.clientWidth)return;
    const old=pages(here()),dest=pages(to);
    clear();binding(g,0,W,H,k,mob);
    if(mob){
      const edge=w*(1-t),x=dir===1?edge:w-edge;
      stamp(dest[1],0);
      g.save();g.beginPath();g.rect(dir===1?0:x,0,edge,H);g.clip();stamp(old[1],-dir*t*w*.34);
      fill(g,x-dir*40,0,dir*40,H,grad(g,x-dir*40,0,x,0,'#452b1800','#52382244','#fffbef55'));g.restore();
      fill(g,x,0,dir*32,H,grad(g,x,0,x+dir*32,0,'#160a0755','#140b0600'));
      return
    }
    stamp((dir===1?old:dest)[0],0);stamp((dir===1?dest:old)[1],w);
    const s=sin(t*Math.PI);
    fill(g,w-w*.75,0,w*1.5,H,grad(g,w-w*.75,0,w+w*.75,0,'#1f120500','rgba(33,23,16,'+s*.37+')','#25170700'));
    const n=round(w/1.1);
    let x=w,z=0;
    for(let j=0;j<n;j++){
      const u=(j+.5)/n,a=Math.PI*t+(u-.42)*s*.93,dx=cos(a)*w/n,front=dx>=0;
      const xx=x+dir*dx;
      const src=front?old[dir===1?1:0]:dest[dir===1?0:1];
      const stride=src.width/n,sx=((front===(dir>0))?j:n-1-j)*stride;
      const y=-z*.048,ww=abs(dx)+.64;
      const X=min(x,xx);
      g.drawImage(src,sx,0,stride,src.height,X,y,ww,H-2*y);
      const light=sin(a)*s;
      if(light>.001)fill(g,X,y,ww,H-2*y,'rgba(36,23,13,'+light*.16+')');
      if(!front)fill(g,X,y,ww,H-2*y,'rgba(255,247,220,'+s*.12+')');
      z+=sin(a)*w/n;x=xx
    }
   }

 const el=s=>root.querySelector(s),desk=el('.nv-desk'),book=el('.codex'),c=el('canvas'),g=c.getContext('2d');
 const silk=el('.silk'),toc=el('.nv-toc-btn'),close=el('.nv-close'),open=el('.open-book'),prev=el('.prev'),next=el('.next'),audio=el('.nv-sound');
 const drawer=el('.drawer'),original=el('.original'),readAll=el('.readAll'),list=el('.list'),blank=el('#blank');
 const reduced=matchMedia('(prefers-reduced-motion: reduce)');
 const key='novira.journal.v1';
 let closed=false,sound=false,ac=null,locked=false,loading=false,drag=null;
 let W=0,H=0,w=0,mob=false,cache=new Map(),layouts=new Map(),entries=[],current=0,k=0,offset=0,marks=new Map();
 let epoch=0,deferred=null,readError=false;
 const lookNames=['深空 · 烫金星历','银河 · 蓝晒星图','幻境 · 花笺剪贴','极光 · 湖畔旅行簿'];
 const skies=themes.map(()=>new Image());
 function appearance(){
   const i=max(0,themes.indexOf(document.documentElement.dataset.appearance));
   k=i;desk.dataset.s=String(k);
   const image=skies[i];
   if(!image.src&&(i!==0)){
      image.onload=()=>{if(i===k)redraw()};
      image.src='/web/assets/nv-'+themes[i]+'.webp'
   }
   redraw()
 }
 function redraw(){
   cache.clear();if(!locked&&!drag)update()
 }
 function restore(){
   try{
     const s=JSON.parse(localStorage.getItem(key));
     if(!s||typeof s!=='object')return {};
     sound=s.sound===true;
     marks=new Map(Array.isArray(s.marks)?s.marks.filter(p=>Array.isArray(p)&&typeof p[0]==='string'&&Number.isSafeInteger(p[1])):[]);
     return s
   }catch{return {}}
 }
 const saved=restore();
 function remember(){
   const item=entries[current];if(!item)return;
   // No diary text, names or mood in browser storage.
   try{localStorage.setItem(key,JSON.stringify({id:item.key,offset,newest:entries.at(-1).key,marks:[...marks],sound}))}catch{}
 }
 function layout(i){
   if(!layouts.has(i)){
     layouts.set(i,paginate(entries[i],w,H,mob));
     if(layouts.size>6)layouts.delete(layouts.keys().next().value);
   }
   return layouts.get(i)
 }
 function position(i,at){
   const a=layout(i).spreads;
   let s=a.length-1;while(s>0&&a[s].offset>at)s--;
   return {i,s,offset:a[s].offset}
 }
 function here(){return position(current,offset)}
 function adjacent(dir){
   const {s}=here(),dest=layout(current).spreads[s+dir];
   if(dest)return {i:current,s:s+dir,offset:dest.offset};
   return entries[current+dir]?position(current+dir,dir>0?0:Infinity):null
 }
 function pages(pos){
   const id=pos?pos.i+'-'+pos.s:'cover';
   if(!cache.has(id)){
     if(!pos)cache.set(id,[cover(w,H,k,entries[current].date.slice(0,4))]);
     else{
       const {i,s}=pos,plan=layout(i),{left,right}=plan.spreads[s];
       cache.set(id,[mob?null:page(entries[i],plan,k,left,true),page(entries[i],plan,k,right,false)])
     }
     if(cache.size>3)cache.delete(cache.keys().next().value)
   }
   return cache.get(id)
 }
 function notice(text){el('#readState').textContent=text}
 function update(){
   const item=entries[current],has=!!item;
   book.hidden=!has;blank.hidden=has||loading;
   el('#blank h2').textContent=readError?'暂时无法打开日记':'还没有日记';
   el('#blank p').textContent=readError?'请检查连接后重新读取。':'写下第一篇后，就能在这里翻阅。';
   el('.retry').hidden=!readError;
   prev.hidden=next.hidden=silk.hidden=closed||!has;
   toc.disabled=close.disabled=audio.disabled=!has;
   audio.setAttribute('aria-pressed',String(sound));
   readAll.hidden=!has||closed;
   open.hidden=!closed;
   book.classList.toggle('closed',closed);
   close.setAttribute('aria-label',closed?'打开手记':'合上手记');
   el('.nv-close span').textContent=closed?'打开':'合上';
   el('.edition').textContent=lookNames[k];
   const paging=el('.nv-paging');
   if(!has){paging.textContent='';return}
   if(!W){resize();return}
   const {s}=here(),plan=layout(current),sp=plan.spreads[s];
   const marked=marks.has(item.key)&&position(current,marks.get(item.key)).s===s;
   silk.setAttribute('aria-pressed',String(marked));
   silk.title=marked?'取下书签':'在这一页夹入书签';silk.setAttribute('aria-label',silk.title);
   prev.disabled=!current&&!s;next.disabled=current===entries.length-1&&s===plan.spreads.length-1;
   const label=sp.left===null?String(sp.right+1):(sp.left+1)+'–'+(sp.right+1);
   paging.textContent=closed?'轻触封面打开':(marked?'★  ':'')+(current+1)+' / '+entries.length+' 篇'+(plan.pages.length>1?'  ·  '+label+'/'+plan.pages.length+' 页':'');
   if(!mob&&!closed)el('.edition').textContent=[item.time,item.mood.length>10?item.mood.slice(0,10)+'…':item.mood,item.text.length+' 字'].filter(Boolean).join('  ·  ');
   readAll.textContent=mob?'原文':'查看原文';
   c.setAttribute('aria-label',closed?'星屿手记封面':[item.date,item.time,item.mood,...[sp.left,sp.right].filter(n=>n!==null).flatMap(n=>plan.pages[n].map(l=>l.text))].join(' '));
   paint()
 }
 function resize(){
   if(book.hidden||!book.clientWidth)return;
   const sm=root.clientWidth<650;
   if(W===book.clientWidth&&H===book.clientHeight&&sm===mob)return;
   cancelMotion();
   W=book.clientWidth;H=book.clientHeight;mob=sm;w=W/(mob?1:2);
   c.width=round(W*2.12);c.height=round(H*2.2);
   g.setTransform(2,0,0,2,W*.06,H*.1);
   layouts.clear();cache.clear();update()
 }
 function cancelMotion(){
   epoch++;locked=false;drag=null;
   if(book.classList.contains('folding'))finishFold()
 }
 function animate(ms,fn,done){
   const id=++epoch,t0=performance.now();locked=true;silk.hidden=true;
   function frame(now){
     if(id!==epoch)return;
     const u=reduced.matches?1:clamp((now-t0)/ms);
     fn(u*u*(3-2*u),u);
     if(u<1)requestAnimationFrame(frame);
     else{locked=false;done();update();remember()}
   }
   requestAnimationFrame(frame)
 }
 function turn(dest,from=0,revert=false){
   if(!dest||locked||closed||!entries.length)return;
   if(!revert)rustle();
   const toRight=dest.i>current||(dest.i===current&&dest.s>here().s);
   animate(max(130,540*(revert?from:1-from)),p=>curl(dest,from+(Number(!revert)-from)*p,toRight?1:-1),()=>{
     if(!revert){current=dest.i;offset=dest.offset}
   })
 }
 function finishFold(){
   book.querySelectorAll('.board,.cast').forEach(n=>n.remove());
   book.classList.remove('folding','single');
   book.style.removeProperty('--shadow-start');
   book.style.removeProperty('--shadow-end');
   silk.style.removeProperty('opacity');
 }
 function toggle(){
   if(locked||drag||!entries.length||!W)return;
   const opening=closed;
   rustle();cache.delete('cover');
   if(reduced.matches){closed=!opening;update();remember();return}
   const [left,right]=pages(here()),front=pages(null)[0];
   const board=document.createElement('div'),cast=document.createElement('div');
   board.className='board';cast.className='cast';
   board.setAttribute('aria-hidden','true');
   book.classList.add('folding');
   book.classList.toggle('single',mob);
   book.append(cast,board);
   const smooth=x=>x*x*(3-2*x);
   const hinge=mob?0:w;
   const duration=mob?510:890;
   const swing=mob?1:.73;
   let fixed=false;
   function drawFold(t){
     // Keep the back board flat and the spine still. Only a fully shut
     // book can slide between the reading position and the centre.
     const fold=smooth(clamp(t/swing));
     const shift=mob?0:smooth(clamp((t-swing)/(1-swing)));
     const x=hinge-shift*w/2;
     const angle=(mob?90:0)+(mob?90:180)*fold;
     const lift=sin(angle*Math.PI/180);
     const inside=angle<90;
     const leftExtent=inside?w*cos(angle*Math.PI/180):0;
     book.style.setProperty('--shadow-start',(x-leftExtent+W*.01)+'px');
     book.style.setProperty('--shadow-end',(W-x-w+W*.01)+'px');
     board.hidden=cast.hidden=fold===1;
     silk.hidden=fold===1;
     silk.style.opacity=String(1-smooth(clamp((fold-.63)/.25)));
     if(fold===1){
       clear();binding(g,x,w,H,k,true);stamp(front,x);
       fixed=false;return
     }
     if(!fixed){
       clear();binding(g,hinge,w,H,k,true);stamp(right,hinge);
       fixed=true
     }
     // Both faces pivot around the same vertical edge. The reverse face
     // becomes visible only once the board passes the upright position.
     const face=inside?left:front;
     if(board.firstChild!==face){
       board.replaceChildren(face);
       board.classList.toggle('inside',inside)
     }
     board.style.transform='perspective('+round(w*14)+'px) rotateY('+(inside?angle:angle-180)+'deg)';
     board.style.setProperty('--shade',String(lift*.72));
     board.style.setProperty('--lip',6*lift+'px');
     cast.style.transform='scaleX('+(1.26-.95*lift)+')';
     const shade=inside?lift*.56:.56+.38*(1-lift);
     cast.style.opacity=String(mob?shade*smooth(clamp(fold*6)):shade)
   }
   drawFold(opening?1:0);
   animate(duration,(_,t)=>drawFold(opening?1-t:t),()=>{
     closed=!opening;finishFold()
   })
 }
 function showList(){
   if(locked||drag||!entries.length)return;
   const total=entries.reduce((n,e)=>n+e.text.length,0);
   el('#stats').textContent=entries.length+' 篇  ·  '+total.toLocaleString()+' 字  ·  最近 '+entries.at(-1).date;
   const fragment=document.createDocumentFragment();
   let group='';
   for(let i=entries.length-1;i>=0;i--){
     const e=entries[i],month=e.date.slice(0,7);
     if(group!==month){
       group=month;const h=document.createElement('div');h.className='month';h.textContent=month.replace('-',' 年 ')+' 月';fragment.append(h)
     }
     const b=document.createElement('button'),time=document.createElement('time'),count=document.createElement('small');
     time.textContent=e.date.slice(8)+' 日   '+e.time;count.textContent=e.text.length+' 字';
     b.className='entry';b.dataset.i=i;b.setAttribute('aria-current',String(i===current));
     b.append(time);
     if(marks.has(e.key)){const m=document.createElement('b');m.textContent='★';m.setAttribute('aria-label','已夹书签');b.append(m)}
     b.append(count);fragment.append(b)
   }
   list.replaceChildren(fragment);drawer.showModal();
   list.querySelector('[aria-current=true]')?.scrollIntoView({block:'center'})
 }
 list.onclick=e=>{
   const btn=e.target.closest('button[data-i]');if(!btn)return;
   drawer.close();const i=Number(btn.dataset.i),at=marks.get(entries[i].key)||0;
   if(closed){current=i;offset=at;toggle();return}
   const dest=position(i,at);
   if(i!==current||dest.s!==here().s)turn(dest)
 };
 readAll.onclick=()=>{
   const entry=entries[current];if(!entry)return;
   el('.original header span').textContent=entry.date+'  '+entry.time;
   el('.original .meta').textContent=[entry.mood,entry.text.length+' 字'].filter(Boolean).join(' · ');
   el('.original article').textContent=entry.text;original.showModal();original.scrollTop=0
 };
 root.querySelectorAll('dialog').forEach(d=>{
   d.querySelector('.dismiss').onclick=()=>d.close();
   d.addEventListener('click',e=>{if(e.target===d){
     const r=d.getBoundingClientRect();if(e.clientX<r.left||e.clientX>r.right||e.clientY<r.top||e.clientY>r.bottom)d.close()
   }})
 });
 book.onpointerdown=e=>{
   if(closed||locked||!entries.length||e.target!==book||!e.isPrimary||e.button!==0)return;
   const left=book.getBoundingClientRect().left;
   drag={x:e.clientX,side:e.clientX-left<W/2?-1:1,id:e.pointerId,p:0,to:null};
   book.setPointerCapture(e.pointerId)
 };
 book.onpointermove=e=>{
   if(!drag||e.pointerId!==drag.id||locked)return;
   const delta=drag.x-e.clientX;if(abs(delta)<5&&!drag.p)return;
   const dir=Math.sign(delta),to=dir&&adjacent(dir);
   if(!to){drag.p=0;drag.to=null;paint();silk.hidden=false;return}
   drag.to=to;drag.p=clamp(abs(delta)/(W*.74));silk.hidden=true;curl(to,drag.p,dir)
 };
 book.onpointerup=e=>{
   if(!drag||e.pointerId!==drag.id)return;
   const z=drag;drag=null;
   if(z.p>0)turn(z.to,z.p,z.p<.075);
   else if(abs(z.x-e.clientX)<5)turn(adjacent(z.side));
   else update()
 };
 book.onpointercancel=book.onlostpointercapture=()=>{if(drag){drag=null;update()}};
 open.onclick=close.onclick=toggle;
 prev.onclick=()=>turn(adjacent(-1));next.onclick=()=>turn(adjacent(1));toc.onclick=showList;
 audio.onclick=()=>{sound=!sound;rustle();audio.setAttribute('aria-pressed',String(sound));remember()};
 silk.onclick=()=>{
   if(locked||drag)return;
   const id=entries[current].key;
   if(silk.getAttribute('aria-pressed')==='true')marks.delete(id);else marks.set(id,here().offset);
   update();remember()
 };
 document.addEventListener('keydown',e=>{
   if(e.defaultPrevented||closed||locked||drag||!entries.length||e.ctrlKey||e.metaKey||e.altKey||root.querySelector('dialog[open]')||document.querySelector('dialog[open]')||e.target.closest('input,textarea,select,[contenteditable=true]'))return;
   if(e.key==='ArrowRight'||e.key==='ArrowLeft'){e.preventDefault();turn(adjacent(e.key==='ArrowRight'?1:-1))}
 });
 new ResizeObserver(resize).observe(book);
 window.addEventListener('nebula:appearance-change',appearance);
 window.BRAND_READY?.then(redraw);
 appearance();


 const byId=id=>root.querySelector('#'+id);
 async function readJSON(url){
   const controller=new AbortController(),timer=setTimeout(()=>controller.abort(),15000);
   try{
     const r=await fetch(url,{cache:'no-store',signal:controller.signal});
     if(!r.ok)throw Error('日记读取失败');
     return await r.json()
   }finally{clearTimeout(timer)}
 }
 async function load(newest=false){
   if(loading){deferred=true;return}
   loading=true;readError=false;
   byId('reloadDiary').disabled=true;blank.hidden=true;notice('正在读取日记…');
   try{
     const index=await readJSON('/api/diary');
     if(!Array.isArray(index.dates))throw Error();
     const days=new Map(),missing=[];
     for(const e of index.entries||[]){
       if(!days.has(e.date))days.set(e.date,[]);
       days.get(e.date).push(e)
     }
     // Recent entries already include full text. Only fetch incomplete dates.
     const dates=new Set();
     for(const row of index.dates){
       const date=typeof row==='string'?row:row.date;
       if(!date||dates.has(date))continue;
       dates.add(date);
       if(!days.has(date)||days.get(date).length!==Number(row.n))missing.push(date)
     }
     let failed=0;
     async function fillDays(){
       while(missing.length){
         const date=missing.pop();
         try{
           const day=await readJSON('/api/diary/'+encodeURIComponent(date));
           const values=day.entries||day.items||(day.text?[day]:null);
           if(!Array.isArray(values)||!values.length)throw Error();
           days.set(date,values)
         }catch{failed++}
       }
     }
     await Promise.all(Array.from({length:min(4,missing.length)},fillDays));
     const all=[];
     for(const date of [...dates].sort()){
       const rows=(days.get(date)||[]).sort((a,b)=>String(a.time||'').localeCompare(String(b.time||''))||(a.id||0)-(b.id||0));
       rows.forEach((row,j)=>{
         const time=String(row.time||''),key=[date,time,row.id??j].join('/');
         const seed=1+(Number(date.replaceAll('-',''))+(Number(row.id)||j))%10007;
         all.push({date,key,seed,time,mood:String(row.mood||''),text:String(row.text??''),order:all.length})
       })
     }
     if(failed&&(!all.length||all.length<entries.length))throw Error();
     const prior=entries[current]?{id:entries[current].key,offset,newest:entries.at(-1).key}:saved;
     cancelMotion();cache.clear();layouts.clear();entries=all;
     const resume=!newest&&prior.newest===entries.at(-1)?.key?entries.findIndex(e=>e.key===prior.id):-1;
     current=resume<0?max(0,all.length-1):resume;
     offset=resume<0||!Number.isSafeInteger(prior.offset)?0:max(0,prior.offset);
     if(resume<0)closed=false;
     if(drawer.open)drawer.close();
     notice(failed?'部分日期暂时无法读取，请重新读取。':'')
   }catch(error){
     readError=true;
     notice(entries.length?'读取失败，已保留上次打开的内容。':'')
   }finally{
     loading=false;byId('reloadDiary').disabled=false;
     update();
     if(deferred){deferred=null;load(true)}
   }
 }
 byId('reloadDiary').onclick=el('.retry').onclick=()=>load();
 load();

  const storageKey = 'xiaop-diary-job';
  const jobPattern = /^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/i;
  function rememberJob(id) {
    // 地址片段随页面刷新保留，嵌入页面禁用 localStorage 时仍能恢复任务。
    const fragment = new URLSearchParams(location.hash.slice(1));
    if (id) fragment.set(storageKey, id);
    else fragment.delete(storageKey);
    location.hash = fragment.toString();
    if (id && new URLSearchParams(location.hash.slice(1)).get(storageKey) !== id) {
      throw new Error('无法保存任务编号');
    }
    try {
      if (id) localStorage.setItem(storageKey, id);
      else localStorage.removeItem(storageKey);
    } catch (err) { /* 地址片段已保留任务编号。 */ }
  }
  let job = new URLSearchParams(location.hash.slice(1)).get(storageKey);
  if (!job) {
    try { job = localStorage.getItem(storageKey); } catch (err) { /* 使用地址片段。 */ }
  }
  if (!jobPattern.test(job || '')) job = null;
  let writing = Boolean(job);
  let polling = false;
  byId('writeNow').disabled = writing;
  async function watchJob(id) {
    if (polling) return;
    polling = true;
    try {
      const r = await fetch('/api/diary-now/' + encodeURIComponent(id), {cache:'no-store'});
      if (!r.ok) throw new Error('状态读取失败');
      const d = await r.json();
      byId('writeState').textContent = d.text || NebulaLabels.text(d.status, 'state');
      const terminal = ['complete', 'failed_preflight', 'failed_no_auto_retry'].includes(d.status);
      writing = !terminal;
      byId('writeNow').disabled = writing;
      if (terminal) {
        if(d.status==='complete'){
          const message=d.text;
          setTimeout(()=>{if(!writing&&byId('writeState').textContent===message)byId('writeState').textContent=''},5000);
        }
        rememberJob(null);
        job = null;
        if (d.status === 'complete') await load(true);
      }
    } finally { polling = false; }
  }
  const compose=el('.compose');
  byId('writeNow').onclick=()=>{if(!writing)compose.showModal()};
  el('.cancel').onclick=()=>compose.close();
  el('.confirm').onclick = async () => {
    compose.close();
    if (writing) return;
    writing = true;
    byId('writeNow').disabled = true;
    let id;
    try {
      id = crypto.randomUUID();
      rememberJob(id);
      job = id;
    } catch (err) {
      writing = false;
      byId('writeNow').disabled = false;
      byId('writeState').textContent = '无法保存任务编号，尚未提交写作请求。';
      return;
    }
    try {
      const r = await fetch('/api/diary-now', {method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({request_id:id})});
      const d = await r.json();
      if (!r.ok) throw new Error(d.detail || '请求失败');
      byId('writeState').textContent = d.text || NebulaLabels.text(d.status, 'state');
      await watchJob(id);
    } catch(e) {
      byId('writeState').textContent = '提交未确认，正在查看同一任务，请勿重复提交。' + e.message;
    }
  };
  async function pollJob() {
    if (document.hidden || !job) return;
    try { await watchJob(job); }
    catch (err) { byId('writeState').textContent = '状态暂不可读，已保留任务编号，将继续查询'; }
  }
  setInterval(pollJob, 3000);
  pollJob();
})();
