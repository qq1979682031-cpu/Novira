function ensurePos(list){
  list.forEach((n,i)=>{
    if(n.x===undefined){const a=i*2.4;n.x=W/2+Math.cos(a)*180;n.y=H/2+Math.sin(a)*180;n.vx=0;n.vy=0;}
  });
}
async function load(){
  const params=new URLSearchParams();
  const fk=document.getElementById('graphKind')?.value, fl=document.getElementById('graphLevel')?.value;
  if(fk)params.set('kind',fk); if(fl)params.set('level',fl);
  const r=await sharedFetch(API+'/api/graph'+(params.toString()?'?'+params.toString():''));const g=await r.json();
  const old=new Map(nodes.map(n=>[n.id,n]));
  nodes=g.nodes.map(n=>Object.assign({},old.get(n.id)||{},n));
  ensurePos(nodes);layoutClusters();
  const ids=new Set(nodes.map(n=>n.id));
  edges=g.edges.filter(e=>ids.has(e.a_id)&&ids.has(e.b_id));
  drawLegend();updateStats();
  const st=await (await sharedFetch(API+'/api/stats')).json();
  updatePendingIndicator(st);
  try{overview=await (await sharedFetch(API+'/api/overview')).json();updateStats();}catch{}
}
function updateStats(){
  const counts={Current:nodes.length,Core:nodes.filter(n=>n.core_retention).length,Slow:nodes.filter(n=>n.slow_retention).length,Always:nodes.filter(n=>n.always_inject).length,Edges:edges.length};
  const core=overview?.levels?.core ?? counts.Core;
  const fast=(overview?.levels?.fast||0)+(overview?.levels?.short||0);
  document.getElementById('stats').textContent=`${overview?.active ?? counts.Current} 条可用 · core ${core} · 快忘 ${fast} · 重复 ${overview?.duplicates||0}`;
  for(const [key,value] of Object.entries(counts))document.getElementById('count'+key).textContent=value.toLocaleString()+' 条';
}
function updatePendingIndicator(st){
  const pending=Number(st.pending)||0,review=Number(st.review)||0,total=pending+review;
  const button=document.getElementById('pendingBtn');
  button.textContent=total?'待处理 '+total:'处理记录';button.classList.toggle('has-items',total>0);
  button.title=`待整理 ${pending} 条 · 待复核 ${review} 条`;
  button.setAttribute('aria-label',`查看处理记录，待整理 ${pending} 条，待复核 ${review} 条`);
}
function drawLegend(){
  document.getElementById('legend').innerHTML=Object.entries(KIND_NAMES).map(([k,label])=>`<span><i style="background:${clusterColor(k)}"></i>${label}</span>`).join('')+'<span>◯ 长期保留</span><span>✦ 每轮带上</span><span>大小=等级</span>';
}
let clusterCenters=[];
function layoutClusters(shuffle=false){
  returningStars.clear();
  const cats=[...new Set(nodes.map(clusterKey))];
  const R=Math.min(W,H)*0.38;
  clusterCenters=[];
  cats.forEach((cat,i)=>{
    const height=1-2*(i+.5)/cats.length,ring=Math.sqrt(Math.max(0,1-height*height)),ang=i*2.399+0.65;
    const cx=W/2+Math.cos(ang)*ring*R,cy=H/2+height*R,cz=Math.sin(ang)*ring*R/2;
    const items=nodes.filter(n=>clusterKey(n)===cat);
    const cr=28+Math.sqrt(items.length)*14;
    items.forEach((n,j)=>{
      const a=j*2.399+(shuffle?Math.random()*1.4:0);
      const height=1-2*(j+.5)/items.length,ring=Math.sqrt(Math.max(0,1-height*height));
      const rr=cr*Math.cbrt((j+.8)/(items.length+1));
      n.x=cx+Math.cos(a)*ring*rr;n.y=cy+height*rr;n.z=cz+Math.sin(a)*ring*rr/2;n.vx=n.vy=0;
    });
    clusterCenters.push({cat,cx,cy,cz,cr,count:items.length});
  });
}
function tick(){}
function radius(n){
  const level={core:1.45,slow:1.15,fast:.92,short:.74,unknown:.82}[n.mem_level]||.9;
  return (3.2+Math.max(0,Math.min(1,n.importance??0.6))*3.2)*level;
}
// A perspective camera moves and turns through actual three-dimensional coordinates.
let camera={x:0,y:0,z:-1650,yaw:0,pitch:0}, cameraTarget=null;
let orbitCenter={x:0,y:0,z:0,category:null};
const spaceDust=Array.from({length:450},(_,i)=>{
  const rnd=k=>{let v=Math.sin((i+1)*k)*43758.5453;return v-Math.floor(v)};
  return {x:(rnd(12.99)-.5)*3000,y:(rnd(78.23)-.5)*1900,z:(rnd(37.72)-.5)*2600,size:rnd(19.19),color:rnd(51.32)};
});
const clusterDust=Array.from({length:8},(_,j)=>Array.from({length:120},(_,i)=>{const rand=k=>{const v=Math.sin((i+1)*(k+j*.713))*43758.5453;return v-Math.floor(v)};const a=rand(12.98)*Math.PI*2,spread=Math.sqrt(-2*Math.log(Math.max(.001,rand(71.8))));return {x:Math.cos(a)*spread*.56,y:Math.sin(a)*spread*.46,z:(rand(22.14)-.5)*100,size:rand(17.2),alpha:rand(9.33)};}));
function worldProject(x,y,z=0){
  let dx=x-camera.x,dy=y-camera.y,dz=z-camera.z;
  const cy=Math.cos(camera.yaw),sy=Math.sin(camera.yaw),cp=Math.cos(camera.pitch),sp=Math.sin(camera.pitch);
  const rx=cy*dx-sy*dz,rz=sy*dx+cy*dz,ry=cp*dy-sp*rz,depth=sp*dy+cp*rz;
  if(depth<22)return null;
  const scale=900/depth;
  return {x:W/2+rx*scale,y:H/2+ry*scale,depth,scale};
}
function project(x,y,z=0){return worldProject(x-W/2,y-H/2,z*2);}
function flyTo(x,y,targetZoom,z=0){
  const tx=x-W/2,ty=y-H/2,tz=z*2,dx=tx-camera.x,dy=ty-camera.y,dz=tz-camera.z;
  const dist=Math.max(1,Math.hypot(dx,dy,dz)),offset=Math.min(420,dist);
  let yaw=Math.atan2(dx,dz);while(yaw-camera.yaw>Math.PI)yaw-=Math.PI*2;while(yaw-camera.yaw< -Math.PI)yaw+=Math.PI*2;
  const pitch=Math.atan2(dy,Math.hypot(dx,dz));
  cameraTarget={x:tx-dx/dist*offset,y:ty-dy/dist*offset,z:tz-dz/dist*offset,yaw,pitch};
}
function screenToPlane(sx,sy,z){
  const a=(sx-W/2)/900,b=(sy-H/2)/900,cy=Math.cos(camera.yaw),syaw=Math.sin(camera.yaw),cp=Math.cos(camera.pitch),sp=Math.sin(camera.pitch);
  const dx=cy*a+syaw*(cp-sp*b),dy=cp*b+sp,dz=-syaw*a+cy*(cp-sp*b);
  if(Math.abs(dz)<.001)return null;const t=(z-camera.z)/dz;
  return t>0?{x:camera.x+dx*t+W/2,y:camera.y+dy*t+H/2}:null;
}
// WebGL point sprites: XYZ star positions are rendered on the GPU in perspective.
const glCanvas=document.createElement('canvas');
glCanvas.style.cssText='position:fixed;inset:0;width:100%;height:100%;pointer-events:none';
document.body.insertBefore(glCanvas,canvas);
canvas.style.position='relative';
const renderer=new THREE.WebGLRenderer({canvas:glCanvas,antialias:true,alpha:false,powerPreference:'high-performance'});
renderer.setPixelRatio(Math.min(2,devicePixelRatio||1));renderer.setClearColor(0x040818,1);
const scene3d=new THREE.Scene(),dummyCamera=new THREE.Camera();
const uniforms={cam:{value:new THREE.Vector3()},angles:{value:new THREE.Vector2()},viewport:{value:new THREE.Vector2()},pixelRatio:{value:renderer.getPixelRatio()}};
const material3d=new THREE.ShaderMaterial({uniforms,transparent:true,depthWrite:false,blending:THREE.AdditiveBlending,vertexColors:true,
 vertexShader:`attribute float starSize; varying vec3 vColor; varying float vFade; uniform vec3 cam; uniform vec2 angles,viewport; uniform float pixelRatio;
 void main(){vec3 d=position-cam;float cy=cos(angles.x),sy=sin(angles.x),cp=cos(angles.y),sp=sin(angles.y);float x=cy*d.x-sy*d.z;float rz=sy*d.x+cy*d.z;float y=cp*d.y-sp*rz;float z=sp*d.y+cp*rz;float near=22.0,far=5000.0;gl_Position=vec4(x*1800.0/viewport.x,-y*1800.0/viewport.y,z*(far+near)/(far-near)-2.0*far*near/(far-near),z);gl_PointSize=clamp(starSize*900.0/max(z,1.0)*pixelRatio,1.0,96.0);vColor=color;vFade=smoothstep(22.0,100.0,z);}`,
 fragmentShader:`varying vec3 vColor; varying float vFade;void main(){float r=length(gl_PointCoord-vec2(.5))*2.0;if(r>1.0)discard;float halo=exp(-r*r*4.0)*.50;float core=exp(-r*r*60.0)*.8;gl_FragColor=vec4(vColor,vFade*min(1.0,halo+core)*.75);}`});
// Render the bright parts into a softer, half-resolution glow layer.
const bloomScene=new THREE.Scene(),bloomCamera=new THREE.OrthographicCamera(-1,1,1,-1,0,1);
const baseTarget=new THREE.WebGLRenderTarget(1,1),glowA=new THREE.WebGLRenderTarget(1,1),glowB=new THREE.WebGLRenderTarget(1,1);
const quad=new THREE.Mesh(new THREE.PlaneGeometry(2,2));quad.frustumCulled=false;bloomScene.add(quad);
const blurMaterial=new THREE.ShaderMaterial({uniforms:{source:{value:null},direction:{value:new THREE.Vector2()},cutoff:{value:0}},vertexShader:`varying vec2 uv0;void main(){uv0=uv;gl_Position=vec4(position.xy,0.,1.);}`,fragmentShader:`varying vec2 uv0;uniform sampler2D source;uniform vec2 direction;uniform float cutoff;vec3 sampleGlow(vec2 p){vec3 c=texture2D(source,p).rgb;return c*smoothstep(cutoff,cutoff+.12,max(max(c.r,c.g),c.b));}void main(){vec3 c=sampleGlow(uv0)*.227027;c+=(sampleGlow(uv0+direction*1.384615)+sampleGlow(uv0-direction*1.384615))*.316216;c+=(sampleGlow(uv0+direction*3.230769)+sampleGlow(uv0-direction*3.230769))*.070270;gl_FragColor=vec4(c,1.);}`});
const combineMaterial=new THREE.ShaderMaterial({uniforms:{base:{value:baseTarget.texture},glow:{value:glowB.texture}},vertexShader:`varying vec2 uv0;void main(){uv0=uv;gl_Position=vec4(position.xy,0.,1.);}`,fragmentShader:`varying vec2 uv0;uniform sampler2D base,glow;void main(){vec3 b=texture2D(base,uv0).rgb,g=texture2D(glow,uv0).rgb;gl_FragColor=vec4(b+g*1.65,1.);}`});
let bloomWidth=0,bloomHeight=0;
function renderBloom(){
 const w=Math.max(1,Math.floor(W*renderer.getPixelRatio())),h=Math.max(1,Math.floor(H*renderer.getPixelRatio()));
 if(w!==bloomWidth||h!==bloomHeight){bloomWidth=w;bloomHeight=h;baseTarget.setSize(w,h);glowA.setSize(Math.ceil(w/2),Math.ceil(h/2));glowB.setSize(Math.ceil(w/2),Math.ceil(h/2));}
 renderer.setRenderTarget(baseTarget);renderer.clear();renderer.render(scene3d,dummyCamera);
 quad.material=blurMaterial;blurMaterial.uniforms.source.value=baseTarget.texture;blurMaterial.uniforms.cutoff.value=.05;blurMaterial.uniforms.direction.value.set(4/w,0);renderer.setRenderTarget(glowA);renderer.render(bloomScene,bloomCamera);
 blurMaterial.uniforms.source.value=glowA.texture;blurMaterial.uniforms.cutoff.value=0;blurMaterial.uniforms.direction.value.set(0,4/h);renderer.setRenderTarget(glowB);renderer.render(bloomScene,bloomCamera);
 quad.material=combineMaterial;renderer.setRenderTarget(null);renderer.render(bloomScene,bloomCamera);
}
let starField=null,starSignature='';
function rebuild3d(){
 const signature=W+','+H+'|'+nodes.map(n=>[n.id,n.x,n.y,n.z,n.category,n.importance,n.core_retention,n.always_inject].join(',')).join('|');if(signature===starSignature)return;starSignature=signature;
 const positions=[],colors=[],sizes=[];function add(x,y,z,color,size){positions.push(x,y,z);const c=new THREE.Color(color);c.lerp(new THREE.Color('#e7edff'),.34);colors.push(c.r,c.g,c.b);sizes.push(size);}
 for(const d of spaceDust)add(d.x,d.y,d.z,d.color>.7?'#c3a9e6':d.color>.3?'#a9c7ff':'#e9ddc5',1.1+d.size*2);
 clusterCenters.forEach((c,j)=>{const color=clusterColor(c.cat);clusterDust[j%clusterDust.length].forEach((d,i)=>add(c.cx-W/2+d.x*c.cr,c.cy-H/2+d.y*c.cr,c.cz*2+d.z*c.cr/50,color,(i%37===0?5:1.7)+d.size*2.2));});
 for(const n of nodes)add(n.x-W/2,n.y-H/2,n.z*2,clusterColor(clusterKey(n)),15+radius(n)*2);
 add(0,0,0,'#e8f2ff',75);
 const geometry=new THREE.BufferGeometry();geometry.setAttribute('position',new THREE.Float32BufferAttribute(positions,3));geometry.setAttribute('color',new THREE.Float32BufferAttribute(colors,3));geometry.setAttribute('starSize',new THREE.Float32BufferAttribute(sizes,1));
 if(starField){scene3d.remove(starField);starField.geometry.dispose();}starField=new THREE.Points(geometry,material3d);starField.frustumCulled=false;scene3d.add(starField);
}
draw=function(){
 if(glCanvas.width!==Math.floor(W*renderer.getPixelRatio())||glCanvas.height!==Math.floor(H*renderer.getPixelRatio()))renderer.setSize(W,H,false);
 rebuild3d();uniforms.cam.value.set(camera.x,camera.y,camera.z);uniforms.angles.value.set(camera.yaw,camera.pitch);uniforms.viewport.value.set(W,H);renderBloom();
 ctx.clearRect(0,0,W,H);
 // Faint coloured nebulae sit behind the labels and preserve the category colours.
 for(const c of clusterCenters){const p=project(c.cx,c.cy,c.cz);if(!p)continue;let radius=Math.max(48,c.cr*p.scale*2.15);for(const n of nodes){if(clusterKey(n)!==c.cat)continue;const np=project(n.x,n.y,n.z);if(np)radius=Math.max(radius,Math.hypot(np.x-p.x,np.y-p.y)+20);}const g=ctx.createRadialGradient(p.x,p.y,0,p.x,p.y,radius);const color=clusterColor(c.cat);g.addColorStop(0,color+'60');g.addColorStop(.16,color+'32');g.addColorStop(.52,color+'0c');g.addColorStop(1,color+'00');ctx.fillStyle=g;ctx.beginPath();ctx.arc(p.x,p.y,radius,0,7);ctx.fill();}
 // Category guide lines are visual guides, separate from actual memory links.
 const hubPoint=worldProject(0,0,0);if(hubPoint){for(const c of clusterCenters){const cp=project(c.cx,c.cy,c.cz);if(!cp)continue;const line=ctx.createLinearGradient(hubPoint.x,hubPoint.y,cp.x,cp.y),color=clusterColor(c.cat);line.addColorStop(0,color+'12');line.addColorStop(.55,color+'44');line.addColorStop(1,color+'66');ctx.strokeStyle=line;ctx.lineWidth=.85;ctx.beginPath();ctx.moveTo(hubPoint.x,hubPoint.y);ctx.lineTo(cp.x,cp.y);ctx.stroke();}}
 const focus=selected||hover,byId=new Map(nodes.map(n=>[n.id,n]));
 for(const e of edges){const a=byId.get(e.a_id),b=byId.get(e.b_id);if(!a||!b)continue;const ap=project(a.x,a.y,a.z),bp=project(b.x,b.y,b.z);if(!ap||!bp)continue;const linked=focus&&(e.a_id===focus.id||e.b_id===focus.id);ctx.strokeStyle=linked?'rgba(200,224,255,.72)':`rgba(157,187,226,${.26*Math.min(1,Math.sqrt(150/Math.max(1,edges.length)))})`;ctx.lineWidth=linked?1.2:.8;ctx.beginPath();ctx.moveTo(ap.x,ap.y);ctx.lineTo(bp.x,bp.y);ctx.stroke();}
 const hub=worldProject(0,0,0);if(hub&&hub.x>=0&&hub.x<=W&&hub.y>=0&&hub.y<=H){
   const r=Math.max(24,Math.min(64,hub.scale*52));const g=ctx.createRadialGradient(hub.x,hub.y,0,hub.x,hub.y,r*2.4);g.addColorStop(0,'rgba(236,246,255,.55)');g.addColorStop(.12,'rgba(174,201,255,.3)');g.addColorStop(.42,'rgba(116,149,231,.09)');g.addColorStop(1,'rgba(116,149,231,0)');ctx.fillStyle=g;ctx.beginPath();ctx.arc(hub.x,hub.y,r*2.4,0,7);ctx.fill();
   ctx.strokeStyle='rgba(199,220,255,.42)';ctx.lineWidth=1;ctx.beginPath();ctx.arc(hub.x,hub.y,r*.55,0,7);ctx.stroke();ctx.strokeStyle='rgba(170,195,255,.18)';ctx.beginPath();ctx.arc(hub.x,hub.y,r*.8,0,7);ctx.stroke();
   ctx.fillStyle='#f8fbff';ctx.shadowColor='#cce4ff';ctx.shadowBlur=18;ctx.beginPath();ctx.arc(hub.x,hub.y,Math.max(4,r*.18),0,7);ctx.fill();ctx.shadowBlur=0;
   ctx.fillStyle='#eef5ff';ctx.font='600 19px Microsoft YaHei, Segoe UI, sans-serif';ctx.textAlign='center';ctx.shadowColor='#abcfff';ctx.shadowBlur=12;ctx.fillText((typeof personaName === 'string' && personaName !== '她' ? Array.from(personaName)[0] : '') || '✦',hub.x+Math.max(10,r*.28),hub.y+4);ctx.shadowBlur=0;
 }
 ctx.textAlign='center';ctx.textBaseline='middle';for(const c of clusterCenters){const p=project(c.cx,c.cy,c.cz);if(!p)continue;const color=clusterColor(c.cat),size=Math.max(11,Math.min(23,19*p.scale));ctx.font=`600 ${size}px Microsoft YaHei, Segoe UI, sans-serif`;ctx.fillStyle=color;ctx.globalAlpha=.8;ctx.shadowColor=color;ctx.shadowBlur=18;ctx.fillText(KIND_NAMES[c.cat]||c.cat,p.x,p.y);ctx.shadowBlur=6;ctx.fillStyle='#f9f3ff';ctx.globalAlpha=.9;ctx.fillText(KIND_NAMES[c.cat]||c.cat,p.x,p.y);ctx.shadowBlur=0;ctx.globalAlpha=1;}ctx.textBaseline='alphabetic';
 for(const n of nodes){const p=project(n.x,n.y,n.z);if(!p)continue;const r=Math.max(3,Math.min(12,radius(n)*p.scale));if(n.core_retention){ctx.strokeStyle='#ffe4a0aa';ctx.lineWidth=1;ctx.beginPath();ctx.arc(p.x,p.y,r+2,0,7);ctx.stroke();}if(n===selected||n===hover){ctx.strokeStyle='#eaf3ff';ctx.beginPath();ctx.arc(p.x,p.y,r+5,0,7);ctx.stroke();const label=(n.text||'').slice(0,18);ctx.font='13px Microsoft YaHei Light, Microsoft YaHei, sans-serif';ctx.textAlign='left';ctx.fillStyle='#f2f6ff';ctx.shadowColor='#5f81ba';ctx.shadowBlur=9;ctx.fillText(label,p.x+r+12,p.y+4);ctx.shadowBlur=0;}}
};
function loop(){frames++;for(const [n,spring] of returningStars){spring.vx=(spring.vx+(spring.x-n.x)*.10)*.76;spring.vy=(spring.vy+(spring.y-n.y)*.10)*.76;n.x+=spring.vx;n.y+=spring.vy;if(Math.hypot(spring.x-n.x,spring.y-n.y)<.08&&Math.hypot(spring.vx,spring.vy)<.08){n.x=spring.x;n.y=spring.y;returningStars.delete(n);}}if(cameraTarget){let done=true;for(const k of ['x','y','z','yaw','pitch']){camera[k]+=(cameraTarget[k]-camera[k])*.07;if(Math.abs(cameraTarget[k]-camera[k])>(k==='yaw'||k==='pitch'?.001:.4))done=false;}if(done)cameraTarget=null;}if(frames%2===0)draw();requestAnimationFrame(loop);}
function hit(x,y){return nodes.map(n=>({n,p:project(n.x,n.y,n.z)})).filter(v=>v.p&&Math.hypot(v.p.x-x,v.p.y-y)<Math.max(7,Math.min(24,radius(v.n)*v.p.scale))+5).sort((a,b)=>a.p.depth-b.p.depth)[0]?.n||null;}
function hitCategory(x,y){return clusterCenters.map(c=>({c,p:project(c.cx,c.cy,c.cz)})).filter(v=>{if(!v.p)return false;const size=Math.max(11,Math.min(23,19*v.p.scale));return Math.abs(v.p.x-x)<Math.max(10,size*v.c.cat.length*.58)&&Math.abs(v.p.y-y)<Math.max(8,size*.65);}).sort((a,b)=>a.p.depth-b.p.depth)[0]?.c||null;}
canvas.addEventListener('mousedown',ev=>{cameraTarget=null;const hub=worldProject(0,0,0);if(hub&&Math.hypot(hub.x-ev.clientX,hub.y-ev.clientY)<12){returnToHub();return;}const category=hitCategory(ev.clientX,ev.clientY),n=category?null:hit(ev.clientX,ev.clientY);if(n){const prior=returningStars.get(n);returningStars.delete(n);drag={node:n,originX:prior?prior.x:n.x,originY:prior?prior.y:n.y,startX:ev.clientX,startY:ev.clientY,moved:false};canvas.style.cursor='grabbing';}else {const dx=camera.x-orbitCenter.x,dy=camera.y-orbitCenter.y,dz=camera.z-orbitCenter.z,distance=Math.max(80,Math.hypot(dx,dy,dz));const centerView=worldProject(orbitCenter.x,orbitCenter.y,orbitCenter.z),centered=centerView&&Math.hypot(centerView.x-W/2,centerView.y-H/2)<1;panning={x:ev.clientX,y:ev.clientY,yaw:centered?camera.yaw:Math.atan2(-dx,-dz),pitch:centered?camera.pitch:Math.asin(Math.max(-1,Math.min(1,-dy/distance))),distance,category,moved:false};}});
canvas.addEventListener('mousemove',ev=>{if(drag){const dx=ev.clientX-drag.startX,dy=ev.clientY-drag.startY;drag.moved ||= Math.hypot(dx,dy)>4;if(drag.moved){const p=screenToPlane(ev.clientX,ev.clientY,drag.node.z*2);if(p){drag.node.x=p.x;drag.node.y=p.y;}}}else if(panning){const dx=ev.clientX-panning.x,dy=ev.clientY-panning.y;panning.moved ||= Math.hypot(dx,dy)>4;camera.yaw=panning.yaw-dx*.004;camera.pitch=panning.pitch-dy*.004;const cp=Math.cos(camera.pitch);camera.x=orbitCenter.x-Math.sin(camera.yaw)*cp*panning.distance;camera.y=orbitCenter.y-Math.sin(camera.pitch)*panning.distance;camera.z=orbitCenter.z-Math.cos(camera.yaw)*cp*panning.distance;}else{hover=hit(ev.clientX,ev.clientY);canvas.style.cursor=hover||hitCategory(ev.clientX,ev.clientY)?'pointer':'grab';}});
addEventListener('mouseup',()=>{if(drag){if(drag.moved){returningStars.set(drag.node,{x:drag.originX,y:drag.originY,vx:0,vy:0});}else select(drag.node);canvas.style.cursor='grab';}if(panning&&!panning.moved){selected=null;hidePanel();if(panning.category){const c=panning.category;orbitCenter={x:c.cx-W/2,y:c.cy-H/2,z:c.cz*2,category:c.cat};flyTo(c.cx,c.cy,2,c.cz);if(document.getElementById('fly'))document.getElementById('fly').textContent='返回全景';}}drag=null;panning=null;});
canvas.addEventListener('wheel',ev=>{ev.preventDefault();cameraTarget=null;const dx=camera.x-orbitCenter.x,dy=camera.y-orbitCenter.y,dz=camera.z-orbitCenter.z,dist=Math.max(1,Math.hypot(dx,dy,dz)),next=Math.max(100,Math.min(2400,dist+(ev.deltaY<0?-85:85))),factor=next/dist;camera.x=orbitCenter.x+dx*factor;camera.y=orbitCenter.y+dy*factor;camera.z=orbitCenter.z+dz*factor;},{passive:false});
