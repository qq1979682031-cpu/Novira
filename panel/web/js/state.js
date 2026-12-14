const COLORS={"身份":"#7fb2ff","关系":"#ff9ad5","约定":"#ffd479","喜好":"#7dffb0","相处":"#7fd0ff","疼爱":"#ffb3c8","底线":"#ff7b7b","事件":"#9aa7c7","其他":"#8b93a8","梗":"#c9a7ff","里程碑":"#d8bd8c","自我":"#b3a9d9","习惯":"#f0b0a0"};
const KIND_COLORS={fact:'#7fb2ff',self:'#b3a9d9',habit:'#f0b0a0',event:'#9aa7c7',pref:'#7dffb0',manner:'#7fd0ff',affection:'#ffb3c8',promise:'#ffd479',boundary:'#ff7b7b',relation:'#ff9ad5',emotion:'#c9a7ff'};
const KIND_NAMES={fact:'事实',self:'自我',habit:'习惯',event:'事件',pref:'喜好',manner:'相处',affection:'疼爱',promise:'约定',boundary:'底线',relation:'关系',emotion:'情绪'};
function clusterKey(n){return n.kind||'fact'}
function clusterColor(k){return KIND_COLORS[k]||COLORS[k]||'#8b93a8'}
const canvas=document.getElementById('c'),ctx=canvas.getContext('2d');
let nodes=[],edges=[],selected=null,drag=null,panning=null,zoom=1,pan={x:0,y:0},query='',hover=null,frames=0,settled=false;
let overview=null;
let cameraMotion=null;
const returningStars=new Map();
// Decorative dust has depth of its own; it never changes the memory graph.
const dust=Array.from({length:900},(_,i)=>{
  const rand=k=>{const v=Math.sin((i+1)*k)*43758.5453;return v-Math.floor(v)};
  return {x:rand(12.9898)*2-1,y:rand(78.233)*2-1,z:rand(37.719),size:rand(19.19),hue:rand(51.32)};
});
let W=0,H=0,DPR=Math.min(2,devicePixelRatio||1);
function resize(){W=innerWidth;H=innerHeight;canvas.width=W*DPR;canvas.height=H*DPR;canvas.style.width=W+'px';canvas.style.height=H+'px';ctx.setTransform(DPR,0,0,DPR,0,0);if(nodes.length)layoutClusters();}
addEventListener('resize',resize);resize();
