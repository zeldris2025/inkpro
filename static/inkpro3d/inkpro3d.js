/* InkPro 3D homepage: showroom hero + live 3D service previews (three.js r128)

   From the inkpro3d package. Site changes, each marked "site:" below:
   - every view (and the progress bar) is optional, so the page can use the
     showroom hero alone: the services below it are the site's own cards;
   - the hero turns through every service on the rate card, read from the
     page (hero-items), with a model for each, its name and price as the
     service cards show them, and a picker that works without WebGL;
   - resolution is capped at 1.5x, and nothing is drawn or cleared once no
     view is on screen, so scrolling past the hero costs nothing;
   - a browser without WebGL keeps the page and says so in the hints. */
{
/* ---------- page motion ---------- */
const io=new IntersectionObserver(es=>es.forEach(e=>{if(e.isIntersecting){e.target.classList.add('in');io.unobserve(e.target)}}),{threshold:.15});
document.querySelectorAll('.rv').forEach((el,i)=>{el.style.transitionDelay=(el.parentElement.classList.contains('steps')?i%3*.12:0)+'s';io.observe(el)});
const bar=document.getElementById('bar');
if(bar)addEventListener('scroll',()=>{const m=document.documentElement.scrollHeight-innerHeight;bar.style.transform=`scaleX(${m>0?scrollY/m:0})`},{passive:true});

/* site: a view is built only if its stage is on the page */
const has=k=>!!document.querySelector(`[data-view="${k}"]`);
/* site: the hero's service picker. It runs with or without WebGL: the name,
   price, links, counter and dots change either way, and the 3D model follows
   when there is one. It turns every DUR seconds only while the 3D is drawing
   (tick), holds (its dot full) while the visitor hovers or focuses it, starts
   over when they drag the model,
   and never turns by itself under prefers-reduced-motion. */
const HB=(()=>{const side=document.getElementById('hb-side'),data=document.getElementById('hero-items');if(!side||!data)return null;
 const items=JSON.parse(data.textContent);if(!items.length)return null;
 const $=id=>document.getElementById(id),dots=[...$('hb-dots').children],still=matchMedia('(prefers-reduced-motion: reduce)').matches,DUR=6,subs=[];
 let cur=0,since=0,hold=0;
 const go=(i,user)=>{cur=(i+items.length)%items.length;since=0;const it=items[cur];
  $('hb-n').textContent=it.name;$('hb-p').textContent=it.price;$('hb-c').href=it.card;$('hb-q').href=it.quote;$('hb-i').textContent=String(cur+1).padStart(2,'0');
  dots.forEach((b,j)=>{b.setAttribute('aria-pressed',j===cur);b.style.removeProperty('--p')});
  if(user)$('hb-prod').setAttribute('aria-live','polite');subs.forEach(f=>f(cur))};
 dots.forEach((b,i)=>b.addEventListener('click',()=>go(i,true)));
 $('hb-prev').addEventListener('click',()=>go(cur-1,true));$('hb-next').addEventListener('click',()=>go(cur+1,true));
 $('hb-dots').addEventListener('keydown',e=>{const d={ArrowRight:1,ArrowLeft:-1}[e.key];if(!d)return;e.preventDefault();go(cur+d,true);dots[cur].focus()});
 side.addEventListener('pointerenter',()=>hold|=1);side.addEventListener('pointerleave',()=>hold&=~1);
 side.addEventListener('focusin',()=>hold|=2);side.addEventListener('focusout',e=>{if(!side.contains(e.relatedTarget))hold&=~2});
 return{items,get cur(){return cur},on:f=>subs.push(f),
  tick(dt,busy){if(still)return;if(busy)since=0;else if(!hold)since+=dt;if(since>=DUR){go(cur+1);return}dots[cur].style.setProperty('--p',hold?1:(since/DUR).toFixed(3))}}})();

let R=null;
if(window.THREE&&document.querySelector('[data-view]')){try{R=new THREE.WebGLRenderer({canvas:document.getElementById('gl'),antialias:true,alpha:true})}catch(_){R=null}}
if(!R){document.querySelectorAll('.hint').forEach(h=>h.textContent='3D preview could not load')}
else{
const reduce=matchMedia('(prefers-reduced-motion: reduce)').matches;
const F="Unbounded, 'Arial Black', sans-serif";
const C={ink:'#0b1a22',coral:'#ff5a36',sun:'#ffc93c',teal:'#18b5a8',mint:'#7fe0d6',paper:'#f3efe7',pink:'#ff8fab'};
const redraws=[];
function tex(w,h,draw){const c=document.createElement('canvas');c.width=w;c.height=h;const g=c.getContext('2d');const t=new THREE.CanvasTexture(c);t.anisotropy=8;t.encoding=THREE.sRGBEncoding;const r=()=>{g.clearRect(0,0,w,h);g.save();draw(g,w,h);g.restore();t.needsUpdate=true};t.redraw=d=>{if(d)draw=d;r()};r();redraws.push(r);return t}
const font=(g,s,wt=700)=>g.font=`${wt} ${s}px ${F}`;
function fit(g,txt,maxW,s,wt=700){font(g,s,wt);while(g.measureText(txt).width>maxW&&s>8){s-=2;font(g,s,wt)}return s}
const mid=g=>{g.textAlign='center';g.textBaseline='middle'};
function isDark(hex){const n=parseInt(hex.slice(1),16);return((n>>16)*.299+(n>>8&255)*.587+(n&255)*.114)/255<.55}
function shade(hex,a){const n=parseInt(hex.slice(1),16);const f=v=>Math.max(0,Math.min(255,Math.round(a<0?v*(1+a):v+(255-v)*a)));return`rgb(${f(n>>16)},${f(n>>8&255)},${f(n&255)})`}
const lin=h=>new THREE.Color(h).convertSRGBToLinear();
function waves(g,x0,x1,y,a,len){g.beginPath();for(let x=x0;x<=x1;x+=4){const yy=y+Math.sin((x-x0)/len*Math.PI*2)*a;x===x0?g.moveTo(x,yy):g.lineTo(x,yy)}g.stroke()}
function star(g,cx,cy,n,ro,ri,col){g.fillStyle=col;g.beginPath();for(let i=0;i<n*2;i++){const r=i%2?ri:ro,a=i*Math.PI/n-Math.PI/2;g.lineTo(cx+Math.cos(a)*r,cy+Math.sin(a)*r)}g.closePath();g.fill()}
function palm(g,x,y,s,col){g.save();g.translate(x,y);g.scale(s,s);g.strokeStyle=col;g.lineCap='round';g.lineWidth=16;g.beginPath();g.moveTo(0,0);g.quadraticCurveTo(40,-140,14,-280);g.stroke();g.lineWidth=11;for(const a of[-2.8,-2.3,-1.7,-1.1,-.5,-.1]){g.beginPath();g.moveTo(14,-280);g.quadraticCurveTo(14+Math.cos(a)*90,-300+Math.sin(a)*90,14+Math.cos(a)*170,-280+Math.sin(a)*120+70);g.stroke()}g.restore()}
function sunset(g,w,h){const s=g.createLinearGradient(0,0,0,h*.62);s.addColorStop(0,'#33172a');s.addColorStop(.55,C.coral);s.addColorStop(1,C.sun);g.fillStyle=s;g.fillRect(0,0,w,h*.62);g.fillStyle='#fff3c4';g.beginPath();g.arc(w*.62,h*.61,h*.17,Math.PI,0);g.fill();const sea=g.createLinearGradient(0,h*.6,0,h);sea.addColorStop(0,'#1b6f7a');sea.addColorStop(1,'#08202a');g.fillStyle=sea;g.fillRect(0,h*.6,w,h*.4);g.fillStyle='rgba(255,243,196,.55)';for(let i=0;i<7;i++){const ww=h*.32*(1-i/8);g.fillRect(w*.62-ww/2,h*.645+i*h*.045,ww,h*.012)}palm(g,w*.15,h*1.02,h/560,C.ink);palm(g,w*.27,h*1.06,h/800,C.ink)}
function ocean(g,w,h){const cols=['#bff3ec','#7fe0d6','#18b5a8','#11808a','#0b4f63','#08202a'];g.fillStyle=cols[0];g.fillRect(0,0,w,h);g.fillStyle='#fff8dc';g.beginPath();g.arc(w*.78,h*.18,h*.09,0,7);g.fill();cols.slice(1).forEach((c,i)=>{g.fillStyle=c;g.beginPath();g.moveTo(0,h);const y0=h*(.3+i*.13);for(let x=0;x<=w;x+=8)g.lineTo(x,y0+Math.sin(x/(70+i*25)+i*1.7)*h*.03);g.lineTo(w,h);g.fill()})}
function abstract(g,w,h){g.fillStyle=C.paper;g.fillRect(0,0,w,h);g.globalAlpha=.92;[[.3,.45,.33,C.coral],[.62,.55,.38,C.teal],[.5,.3,.2,C.sun]].forEach(([x,y,r,c])=>{g.fillStyle=c;g.beginPath();g.arc(w*x,h*y,h*r,0,7);g.fill()});g.globalAlpha=1;g.fillStyle=C.ink;g.fillRect(w*.08,h*.82,w*.84,h*.035);g.fillRect(w*.08,h*.88,w*.5,h*.035)}

/* ---------- artwork sets ---------- */
const teeArt={
 Badge(g,w,h,ink){mid(g);g.strokeStyle=ink;g.lineWidth=10;g.beginPath();g.arc(w/2,h/2,215,0,7);g.stroke();g.fillStyle=C.coral;g.beginPath();g.arc(w/2,h/2,150,0,7);g.fill();g.fillStyle='#fff';fit(g,'INKPRO',240,60);g.fillText('INKPRO',w/2,h/2);g.fillStyle=ink;font(g,22);g.fillText('THINK INK',w/2,h/2-182);g.fillText('THINK PRO',w/2,h/2+182)},
 Island(g,w,h,ink){g.save();g.beginPath();g.arc(w/2,215,150,0,7);g.clip();g.fillStyle=C.sun;g.fillRect(0,0,w,h);g.fillStyle=C.coral;for(let i=0;i<5;i++)g.fillRect(0,245+i*26,w,12);g.restore();g.strokeStyle=C.teal;g.lineWidth=13;for(let k=0;k<3;k++)waves(g,96,416,388+k*28,9,80);mid(g);g.fillStyle=ink;fit(g,'SAMOA',360,58);g.fillText('SAMOA',w/2,478)},
 Team(g,w,h,ink){mid(g);g.fillStyle=ink;fit(g,'TEAM',380,110);g.fillText('TEAM',w/2,150);g.fillStyle=C.coral;fit(g,'2026',440,170);g.fillText('2026',w/2,310);g.fillStyle=ink;font(g,28,500);g.fillText('APIA · SAMOA',w/2,440)}
};
const vanArtOld={
 Stripes(g,w,h,ink){[C.coral,C.sun,C.teal].forEach((c,i)=>{g.fillStyle=c;g.beginPath();g.moveTo(0,250+i*46);g.lineTo(w,110+i*46);g.lineTo(w,140+i*46);g.lineTo(0,280+i*46);g.fill()});g.textBaseline='alphabetic';g.fillStyle=ink;font(g,100);g.fillText('INKPRO',56,150);font(g,30,500);g.fillText('Think ink. Think pro.',60,200);g.textAlign='right';font(g,26,500);g.fillText('inkprosamoa.com',w-40,h-30)},
 'Full wrap'(g,w,h){const gr=g.createLinearGradient(0,0,w,h);gr.addColorStop(0,C.coral);gr.addColorStop(1,C.sun);g.fillStyle=gr;g.fillRect(0,0,w,h);g.strokeStyle='rgba(11,26,34,.35)';g.lineWidth=12;for(let k=0;k<4;k++)waves(g,0,w,300+k*34,12,170);mid(g);g.fillStyle='#fff';fit(g,'INKPRO',820,170);g.fillText('INKPRO',w/2,150);font(g,32,500);g.fillStyle=C.ink;g.fillText('Same-day printing available',w/2,250)},
 'Your brand'(g,w,h,ink){g.fillStyle=C.coral;g.fillRect(0,h-48,w,48);g.textBaseline='alphabetic';g.fillStyle=ink;fit(g,'YOUR BRAND',700,110);g.fillText('YOUR BRAND',56,200);font(g,30,500);g.fillText('Your logo and colours on every panel',60,260)}
};
const banArt={
 'Launch offer'(g,w,h){g.fillStyle=C.coral;g.fillRect(0,0,w,h);mid(g);g.fillStyle='#fff';font(g,28);g.fillText('LAUNCH OFFER',w/2,120);fit(g,'50%',340,150);g.fillText('50%',w/2,330);font(g,90);g.fillText('OFF',w/2,460);g.fillStyle=C.ink;font(g,24,500);g.fillText('for our first 20 sales',w/2,560);g.fillStyle=C.ink;g.fillRect(0,800,w,200);g.fillStyle='#fff';font(g,50);g.fillText('INKPRO',w/2,880);font(g,20,500);g.fillText('inkprosamoa.com',w/2,940)},
 Event(g,w,h){g.fillStyle=C.ink;g.fillRect(0,0,w,h);const s=g.createLinearGradient(0,170,0,430);s.addColorStop(0,C.sun);s.addColorStop(1,C.coral);g.fillStyle=s;g.beginPath();g.arc(w/2,300,130,0,7);g.fill();g.strokeStyle=C.mint;g.lineWidth=9;for(let k=0;k<3;k++)waves(g,40,360,470+k*26,8,70);mid(g);g.fillStyle='#fff';fit(g,'YOUR EVENT',340,46);g.fillText('YOUR EVENT',w/2,640);g.fillStyle=C.mint;font(g,24,500);g.fillText('Saturday · Apia',w/2,700);g.strokeStyle='rgba(255,255,255,.4)';g.lineWidth=2;g.strokeRect(110,840,180,90);g.fillStyle='rgba(255,255,255,.7)';font(g,18,500);g.fillText('Your logo',w/2,885)},
 'Company profile'(g,w,h){g.fillStyle=C.paper;g.fillRect(0,0,w,h);mid(g);g.fillStyle=C.ink;font(g,54);g.fillText('INKPRO',w/2,130);font(g,18,500);g.fillText('Think ink. Think pro.',w/2,185);['Vehicle decals','Pull-up banners','Stickers','Heat-press vinyl','Canvas prints'].forEach((t,i)=>{const y=320+i*92;g.fillStyle=C.coral;g.beginPath();g.arc(70,y,10,0,7);g.fill();g.fillStyle=C.ink;g.textAlign='left';font(g,24,500);g.fillText(t,100,y)});g.fillStyle=C.ink;g.fillRect(0,880,w,120);g.fillStyle='#fff';mid(g);font(g,20,500);g.fillText('inkprosamoa.com',w/2,940)}
};
const wallArt={
 Shopfront(g,w,h){g.fillStyle=C.teal;g.fillRect(0,0,w,h);g.fillStyle=C.sun;g.beginPath();g.arc(w*.82,h*.3,h*.18,0,7);g.fill();g.strokeStyle='rgba(255,255,255,.55)';g.lineWidth=12;for(let k=0;k<3;k++)waves(g,0,w,h*.78+k*30,12,160);g.fillStyle='#fff';g.textBaseline='alphabetic';fit(g,'FRESH',560,130);g.fillText('FRESH',60,h*.38);fit(g,'EVERY DAY',600,96);g.fillText('EVERY DAY',60,h*.58)},
 Mural:sunset,
 Promo(g,w,h){g.fillStyle=C.ink;g.fillRect(0,0,w,h);g.fillStyle=C.coral;for(let i=-2;i<12;i++){g.beginPath();g.moveTo(i*110,h);g.lineTo(i*110+60,h);g.lineTo(i*110+260,h*.68);g.lineTo(i*110+200,h*.68);g.fill()}mid(g);g.fillStyle=C.sun;fit(g,'BIG SALE',860,150);g.fillText('BIG SALE',w/2,h*.3);g.fillStyle='#fff';font(g,44,500);g.fillText('This weekend only',w/2,h*.5)}
};
const cvArt={Sunset:sunset,Ocean:ocean,Abstract:abstract};
const stickerArt=[
 (g,w,h)=>{g.fillStyle=C.coral;g.fillRect(0,0,w,h);mid(g);g.fillStyle='#fff';fit(g,'INK',190,96);g.fillText('INK',w/2,h/2+4)},
 (g,w,h)=>{g.fillStyle=C.sun;g.fillRect(0,0,w,h);star(g,w/2,h/2,10,112,62,C.ink);mid(g);g.fillStyle=C.sun;fit(g,'PRO',96,30);g.fillText('PRO',w/2,h/2+2)},
 (g,w,h)=>{g.fillStyle=C.teal;g.fillRect(0,0,w,h);g.strokeStyle='#fff';g.lineWidth=8;for(let i=0;i<3;i++)waves(g,30,226,150+i*24,8,60);mid(g);g.fillStyle='#fff';fit(g,'SAMOA',180,40);g.fillText('SAMOA',w/2,92)},
 (g,w,h)=>{g.fillStyle=C.ink;g.fillRect(0,0,w,h);mid(g);g.fillStyle=C.sun;fit(g,'10%',180,80);g.fillText('10%',w/2,h/2-18);g.fillStyle='#fff';font(g,34);g.fillText('OFF',w/2,h/2+48)},
 (g,w,h)=>{g.fillStyle=C.sun;g.fillRect(0,0,w,h);g.fillStyle=C.ink;for(const x of[-38,38]){g.beginPath();g.arc(w/2+x,h/2-24,14,0,7);g.fill()}g.strokeStyle=C.ink;g.lineWidth=14;g.lineCap='round';g.beginPath();g.arc(w/2,h/2,62,.2*Math.PI,.8*Math.PI);g.stroke()},
 (g,w,h)=>{g.fillStyle=C.pink;g.fillRect(0,0,w,h);g.fillStyle='#fff';for(let i=0;i<5;i++){const a=i*Math.PI*2/5-Math.PI/2;g.beginPath();g.arc(w/2+Math.cos(a)*48,h/2+Math.sin(a)*48,40,0,7);g.fill()}g.fillStyle=C.sun;g.beginPath();g.arc(w/2,h/2,30,0,7);g.fill()},
 (g,w,h)=>{g.fillStyle=C.paper;g.fillRect(0,0,w,h);mid(g);g.fillStyle=C.ink;font(g,40);g.fillText('THINK',w/2,h/2-24);g.fillStyle=C.coral;g.fillText('INK',w/2,h/2+28)},
 (g,w,h)=>{g.fillStyle='#fff';g.fillRect(0,0,w,h);g.fillStyle=C.coral;g.beginPath();g.moveTo(w/2,h*.78);g.bezierCurveTo(w*.08,h*.5,w*.25,h*.12,w/2,h*.32);g.bezierCurveTo(w*.75,h*.12,w*.92,h*.5,w/2,h*.78);g.fill()}
];



const vanArt={
 Stripes(g,w,h,ink){[C.coral,C.sun,C.teal].forEach((c,i)=>{g.fillStyle=c;g.beginPath();g.moveTo(0,200+i*34);g.lineTo(w,90+i*34);g.lineTo(w,112+i*34);g.lineTo(0,222+i*34);g.fill()});g.textBaseline='alphabetic';g.fillStyle=ink;font(g,84);g.fillText('INKPRO',50,110);font(g,26,500);g.fillText('Think ink. Think pro.',54,152);g.textAlign='right';font(g,22,500);g.fillText('inkprosamoa.com',w-30,h-18)},
 'Full wrap'(g,w,h){const gr=g.createLinearGradient(0,0,w,h);gr.addColorStop(0,C.coral);gr.addColorStop(1,C.sun);g.fillStyle=gr;g.fillRect(0,0,w,h);g.strokeStyle='rgba(11,26,34,.3)';g.lineWidth=10;for(let k=0;k<3;k++)waves(g,0,w,235+k*30,10,170);mid(g);g.fillStyle='#fff';fit(g,'INKPRO',800,140);g.fillText('INKPRO',w/2,110);font(g,28,500);g.fillStyle=C.ink;g.fillText('Same-day printing available',w/2,195)},
 'Your brand'(g,w,h,ink){g.fillStyle=C.coral;g.fillRect(0,h-34,w,34);g.textBaseline='alphabetic';g.fillStyle=ink;fit(g,'YOUR BRAND',680,96);g.fillText('YOUR BRAND',50,150);font(g,28,500);g.fillText('Your logo and colours on every panel',54,210)}
};

/* ---------- renderer ---------- */
R.setPixelRatio(Math.min(devicePixelRatio,1.5)); /* site: was 2 */R.setClearColor(0,0);
R.outputEncoding=THREE.sRGBEncoding;R.toneMapping=THREE.NoToneMapping;
R.shadowMap.enabled=true;R.shadowMap.type=THREE.PCFSoftShadowMap;
const ENV=THREE.RoomEnvironment?new THREE.PMREMGenerator(R).fromScene(new THREE.RoomEnvironment(),.04).texture:null;
const size=()=>R.setSize(innerWidth,innerHeight,false);size();addEventListener('resize',size);
const header=document.querySelector('[data-ink-header]')||document.querySelector('header');
let mx=0,my=0,smx=0,smy=0;addEventListener('pointermove',e=>{mx=e.clientX/innerWidth*2-1;my=e.clientY/innerHeight*2-1},{passive:true});
const RB=(w,h,d,r)=>THREE.RoundedBoxGeometry?new THREE.RoundedBoxGeometry(w,h,d,3,r):new THREE.BoxGeometry(w,h,d);

const floorTex=tex(512,512,(g,w,h)=>{g.strokeStyle='rgba(127,224,214,.6)';g.lineWidth=1.5;for(let i=0;i<=w;i+=32){g.beginPath();g.moveTo(i,0);g.lineTo(i,h);g.stroke();g.beginPath();g.moveTo(0,i);g.lineTo(w,i);g.stroke()}g.globalCompositeOperation='destination-in';const r=g.createRadialGradient(w/2,h/2,0,w/2,h/2,w/2);r.addColorStop(0,'#000');r.addColorStop(1,'rgba(0,0,0,0)');g.fillStyle=r;g.fillRect(0,0,w,h)});

/* fine knit / weave normal map */
function knit(w,h){const c=document.createElement('canvas');c.width=w;c.height=h;const g=c.getContext('2d'),d=g.createImageData(w,h),H=new Float32Array(w*h);
 for(let y=0;y<h;y++)for(let x=0;x<w;x++)H[y*w+x]=Math.sin(x*2.1)*.5+Math.sin(y*1.3+Math.sin(x*.7))*.25+Math.random()*.35;
 for(let y=0;y<h;y++)for(let x=0;x<w;x++){const l=H[y*w+Math.max(0,x-1)],r=H[y*w+Math.min(w-1,x+1)],u=H[Math.max(0,y-1)*w+x],b=H[Math.min(h-1,y+1)*w+x],nx=(l-r)*.8,ny=(b-u)*.8,L=Math.hypot(nx,ny,1),i=(y*w+x)*4;d.data[i]=(nx/L*.5+.5)*255;d.data[i+1]=(ny/L*.5+.5)*255;d.data[i+2]=(1/L*.5+.5)*255;d.data[i+3]=255}
 g.putImageData(d,0,0);return new THREE.CanvasTexture(c)}
const KNIT=knit(1024,723);

const views=[];
const easeOut=x=>1-(1-x)**3, easeIO=x=>x<.5?4*x*x*x:1-((-2*x+2)**3)/2, back=x=>{const c=1.70158;return 1+(c+1)*((x-1)**3)+c*((x-1)**2)};

function view(key,o){
 const el=document.querySelector(`[data-view="${key}"]`);
 const scene=new THREE.Scene();scene.environment=ENV;
 scene.add(new THREE.HemisphereLight(0xdff7f4,0x0b1a22,.2));
 const k=new THREE.DirectionalLight(0xffffff,1.5);k.position.set(3,6,4);k.castShadow=true;k.shadow.mapSize.set(1024,1024);const sc=k.shadow.camera;sc.left=sc.bottom=-4;sc.right=sc.top=4;sc.near=.5;sc.far=20;k.shadow.bias=-.0004;k.shadow.normalBias=.03;scene.add(k);
 const rim=new THREE.DirectionalLight(0x9ff0e6,1.1);rim.position.set(-4,2.5,-4);scene.add(rim);
 const warm=new THREE.PointLight(0xff6a45,.35,12);warm.position.set(3,-.5,2.5);scene.add(warm);
 const camera=new THREE.PerspectiveCamera(32,1,.1,100);
 const root=new THREE.Group();scene.add(root);
 const fy=o.floor??-1.4, fs=o.fs??5.5;
 const fl=new THREE.Mesh(new THREE.PlaneGeometry(fs,fs),new THREE.MeshBasicMaterial({map:floorTex,transparent:true,depthWrite:false,opacity:.35}));fl.rotation.x=-Math.PI/2;fl.position.y=fy;scene.add(fl);
 const sh=new THREE.Mesh(new THREE.PlaneGeometry(fs,fs),new THREE.ShadowMaterial({opacity:.5}));sh.rotation.x=-Math.PI/2;sh.position.y=fy+.002;sh.receiveShadow=true;scene.add(sh);
 const ring=new THREE.Mesh(new THREE.RingGeometry(fs*.29,fs*.294,128),new THREE.MeshBasicMaterial({color:0xff5a36,transparent:true,opacity:.6,side:THREE.DoubleSide,depthWrite:false,toneMapped:false}));ring.rotation.x=-Math.PI/2;ring.position.y=fy+.004;scene.add(ring);
 const arc=new THREE.Mesh(new THREE.RingGeometry(fs*.33,fs*.333,96,1,0,Math.PI*1.2),new THREE.MeshBasicMaterial({color:0x7fe0d6,transparent:true,opacity:.45,side:THREE.DoubleSide,depthWrite:false,toneMapped:false}));arc.rotation.x=-Math.PI/2;arc.position.y=fy+.006;scene.add(arc);
 const v={el,scene,camera,root,ring,arc,R:o.R||2,dir:new THREE.Vector3(0,o.up??.26,1).normalize(),mode:o.mode||'spin',speed:o.speed??.5,amp:o.amp??.5,base:o.base||0,rot:o.base||0,vel:0,off:0,drag:false,lx:0,appear:0,update:null};
 v.kick=()=>{if(v.mode==='spin')v.vel+=.22;else v.off+=.9};
 el.addEventListener('pointerdown',e=>{v.drag=true;v.lx=v.x0=e.clientX;el.classList.add('used');try{el.setPointerCapture(e.pointerId)}catch(_){}});
 el.addEventListener('pointermove',e=>{if(!v.drag)return;const dx=(e.clientX-v.lx)*.012;v.lx=e.clientX;if(v.mode==='spin'){v.rot+=dx;v.vel=dx}else v.off+=dx});
 const end=()=>v.drag=false;el.addEventListener('pointerup',e=>{v.drag=false;if(el.dataset.go&&Math.abs(e.clientX-v.x0)<6)document.getElementById(el.dataset.go).scrollIntoView({behavior:reduce?'auto':'smooth'})});el.addEventListener('pointercancel',end);
 views.push(v);return v;
}
function place(v,w,h){const f=v.camera.fov*Math.PI/180,a=w/h,dv=v.R/Math.sin(f/2),fh=2*Math.atan(Math.tan(f/2)*a),dh=v.R/Math.sin(fh/2),d=Math.max(dv,dh)*.92;const[lx,ly]=v.look?v.look(w,h):[0,0];v.camera.position.set(lx+v.dir.x*d+smx*d*.07,ly+v.dir.y*d-smy*d*.05,v.dir.z*d);v.camera.lookAt(lx,ly,0)}
function swatches(id,list,cur,on){const el=document.getElementById(id);el.innerHTML=list.map(([n,c])=>`<button type="button" class="sw" style="--c:${c}" aria-label="${n}" title="${n}" aria-pressed="${c===cur}"></button>`).join('');const bs=[...el.children];bs.forEach((b,i)=>b.onclick=()=>{bs.forEach(x=>x.setAttribute('aria-pressed','false'));b.setAttribute('aria-pressed','true');on(list[i][1])})}
function segs(id,names,cur,on){const el=document.getElementById(id);el.innerHTML=names.map(n=>`<button type="button" class="seg" aria-pressed="${n===cur}">${n}</button>`).join('');const bs=[...el.children];bs.forEach((b,i)=>b.onclick=()=>{bs.forEach(x=>x.setAttribute('aria-pressed','false'));b.setAttribute('aria-pressed','true');on(names[i])})}

/* ---------- fabric shirt: inflated cloth with folds, seams, knit ---------- */
const SW=3.4,SH=2.4,CW=1024,CH=723,PX=CW/SW;
const tx=x=>(x+SW/2)*PX, ty=y=>(SH/2-y)*CH/SH;
function trace(p,bk){const m=(x,y)=>p.moveTo(tx(x),ty(y)),l=(x,y)=>p.lineTo(tx(x),ty(y)),q=(a,b,x,y)=>p.quadraticCurveTo(tx(a),ty(b),tx(x),ty(y));m(-.8,-1.1);q(0,-1.13,.8,-1.1);l(.82,.3);l(1.3,.02);l(1.62,.52);q(1.3,.95,.95,1.02);l(.36,1.12);q(0,bk?1.0:.8,-.36,1.12);l(-.95,1.02);q(-1.3,.95,-1.62,.52);l(-1.3,.02);l(-.82,.3);p.closePath()}
function mask(bk){const c=document.createElement('canvas');c.width=CW;c.height=CH;const g=c.getContext('2d');g.fillStyle='#000';g.fillRect(0,0,CW,CH);const p=new Path2D();trace(p,bk);g.fillStyle='#fff';g.fill(p);return{t:new THREE.CanvasTexture(c),g,p}}
function clothGeo(mk,bk){const NX=170,NY=120,geo=new THREE.PlaneGeometry(SW,SH,NX,NY),pos=geo.attributes.position,N=pos.count,ins=new Uint8Array(N),D=new Float32Array(N),W=NX+1,Hn=NY+1,cs=SW/NX;
 for(let i=0;i<N;i++){ins[i]=mk.g.isPointInPath(mk.p,tx(pos.getX(i)),ty(pos.getY(i)))?1:0;D[i]=ins[i]?1e9:0}
 const rel=(i,j,c)=>{if(D[j]+c<D[i])D[i]=D[j]+c};
 for(let y=0;y<Hn;y++)for(let x=0;x<W;x++){const i=y*W+x;if(!ins[i])continue;if(x>0)rel(i,i-1,1);if(y>0){rel(i,i-W,1);if(x>0)rel(i,i-W-1,1.414);if(x<W-1)rel(i,i-W+1,1.414)}}
 for(let y=Hn-1;y>=0;y--)for(let x=W-1;x>=0;x--){const i=y*W+x;if(!ins[i])continue;if(x<W-1)rel(i,i+1,1);if(y<Hn-1){rel(i,i+W,1);if(x<W-1)rel(i,i+W+1,1.414);if(x>0)rel(i,i+W-1,1.414)}}
 const ph=bk?1.7:0;
 for(let i=0;i<N;i++){if(!ins[i]){pos.setZ(i,0);continue}const x=pos.getX(i),y=pos.getY(i),t=Math.min(D[i]*cs/.42,1),pr=1-(1-t)**2.2;let z=.16*pr+.05*pr*Math.max(0,1-x*x/2.6);let f=.012*Math.sin(x*7+y*2+ph)+.008*Math.sin(x*13-y*5+1.3+ph);if(y<-.7)f+=.018*Math.sin(x*16+ph)*((-.7-y)/.4);if(Math.abs(x)>.7&&y>-.1)f+=.012*Math.sin((Math.abs(x)+y)*17+ph);z+=f*Math.min(1,t*2.5);pos.setZ(i,z)}
 geo.computeVertexNormals();return geo}
const MF=mask(false),MB=mask(true),GF=clothGeo(MF,false),GB=clothGeo(MB,true);
const off=document.createElement('canvas');off.width=off.height=512;const og=off.getContext('2d');
function paintFabric(g,col,bk,specs){const dk=isDark(col);g.fillStyle=col;g.fillRect(0,0,CW,CH);
 g.fillStyle=dk?'rgba(255,255,255,.035)':'rgba(0,0,0,.035)';for(let i=0;i<2500;i++)g.fillRect(Math.random()*CW,Math.random()*CH,2,2);
 for(const s of specs||[]){og.clearRect(0,0,512,512);og.save();s.fn(og,512,512,dk?'#ffffff':C.ink);og.restore();const sz=s.size*PX;g.globalAlpha=.95;g.drawImage(off,tx(s.x)-sz/2,ty(s.y)-sz/2,sz,sz);g.globalAlpha=1}
 g.fillStyle=dk?'rgba(0,0,0,.07)':'rgba(0,0,0,.035)';for(let x=0;x<CW;x+=3)g.fillRect(x,0,1,CH);
 g.strokeStyle=shade(col,dk?.18:-.22);g.lineWidth=2;g.setLineDash([7,5]);const seg=(a,b,c,d)=>{g.beginPath();g.moveTo(tx(a),ty(b));g.lineTo(tx(c),ty(d));g.stroke()};seg(-.79,-1.04,.79,-1.04);seg(1.25,.06,1.56,.56);seg(-1.25,.06,-1.56,.56);g.setLineDash([]);
 g.strokeStyle=shade(col,dk?.1:-.1);g.lineWidth=.08*PX;g.beginPath();g.moveTo(tx(.36),ty(1.12));g.quadraticCurveTo(tx(0),ty(bk?1.0:.8),tx(-.36),ty(1.12));g.stroke()}
function shirt(color,front,backS){let col=color,Fs=front,Bs=backS;const ft=tex(CW,CH,g=>paintFabric(g,col,false,Fs)),bt=tex(CW,CH,g=>paintFabric(g,col,true,Bs));
 const mk=(t,m,geo,rb)=>{const me=new THREE.Mesh(geo,new THREE.MeshStandardMaterial({map:t,alphaMap:m.t,alphaTest:.5,normalMap:KNIT,normalScale:new THREE.Vector2(.35,.35),roughness:.92,side:THREE.DoubleSide,envMapIntensity:.55}));me.customDepthMaterial=new THREE.MeshDepthMaterial({depthPacking:THREE.RGBADepthPacking,alphaMap:m.t,alphaTest:.5});if(rb)me.rotation.y=Math.PI;return me};
 const grp=new THREE.Group();grp.add(mk(ft,MF,GF,false),mk(bt,MB,GB,true));
 return{grp,color(c){col=c;ft.redraw();bt.redraw()},front(s){Fs=s;ft.redraw()},redraw(){ft.redraw();bt.redraw()}}}
const logoArt=(g,w,h,ink)=>{mid(g);g.fillStyle=ink;fit(g,'INKPRO',440,80);g.fillText('INKPRO',w/2,h/2)};

/* ---------- stickers ---------- */
function rr(w,h,r){const s=new THREE.Shape(),x=-w/2,y=-h/2;s.moveTo(x+r,y);s.lineTo(x+w-r,y);s.quadraticCurveTo(x+w,y,x+w,y+r);s.lineTo(x+w,y+h-r);s.quadraticCurveTo(x+w,y+h,x+w-r,y+h);s.lineTo(x+r,y+h);s.quadraticCurveTo(x,y+h,x,y+h-r);s.lineTo(x,y+r);s.quadraticCurveTo(x,y,x+r,y);return s}
function normUV(g){g.computeBoundingBox();const b=g.boundingBox,p=g.attributes.position,uv=g.attributes.uv;for(let i=0;i<p.count;i++)uv.setXY(i,(p.getX(i)-b.min.x)/(b.max.x-b.min.x),(p.getY(i)-b.min.y)/(b.max.y-b.min.y));uv.needsUpdate=true;return g}
const SG={c:new THREE.CylinderGeometry(.5,.5,.025,64).rotateX(Math.PI/2),s:new THREE.ExtrudeGeometry(rr(1,1,.18),{depth:.025,bevelEnabled:true,bevelThickness:.004,bevelSize:.004,bevelSegments:2}).translate(0,0,-.0125),cf:new THREE.CircleGeometry(.44,64),sf:normUV(new THREE.ShapeGeometry(rr(.88,.88,.14)))};
const vinyl=new THREE.MeshPhysicalMaterial({color:lin('#f7f7f4'),roughness:.3,clearcoat:.6,clearcoatRoughness:.15}),paperM=new THREE.MeshStandardMaterial({color:lin('#cfc8bb'),roughness:.9});
function sticker(i,round){const g=new THREE.Group();g.add(new THREE.Mesh(round?SG.c:SG.s,vinyl));const t=tex(256,256,stickerArt[i%stickerArt.length]);const f=new THREE.Mesh(round?SG.cf:SG.sf,new THREE.MeshPhysicalMaterial({map:t,roughness:.25,clearcoat:1,clearcoatRoughness:.08}));f.position.z=.019;g.add(f);const b=new THREE.Mesh(round?SG.cf:SG.sf,paperM);b.position.z=-.019;b.rotation.y=Math.PI;g.add(b);g.userData.t=t;return g}

/* TEES */
if(has('tee')){const v=view('tee',{R:1.9,speed:.5});let col='#f5f5f0',d='Badge';const s=shirt(col,[{fn:teeArt[d],x:0,y:.22,size:1}],[{fn:logoArt,x:0,y:.78,size:.5}]);v.root.add(s.grp);
 swatches('tee-c',[['White','#f5f5f0'],['Black','#16181d'],['Navy','#1d3557'],['Coral','#ff5a36'],['Teal','#18b5a8'],['Sun yellow','#ffc93c']],col,c=>{s.color(c);v.kick()});
 segs('tee-d',Object.keys(teeArt),d,n=>{s.front([{fn:teeArt[n],x:0,y:.22,size:1}]);v.kick()});
 v.update=t=>{s.grp.position.y=Math.sin(t*1.2)*.04}}

/* JERSEY */
if(has('jersey')){const v=view('jersey',{R:1.9,mode:'sway',base:Math.PI,amp:.7});const nIn=document.getElementById('jer-n'),xIn=document.getElementById('jer-x');
 const backArt=(g,w,h,ink)=>{mid(g);g.fillStyle=ink;const n=(nIn.value||' ').toUpperCase();fit(g,n,440,62);g.fillText(n,w/2,80);const x=xIn.value||'';fit(g,x,440,280);g.fillText(x,w/2,310)};
 const chestArt=(g,w,h,ink)=>{mid(g);g.fillStyle=ink;fit(g,xIn.value||'',420,300);g.fillText(xIn.value||'',w/2,h/2)};
 const s=shirt('#c8102e',[{fn:chestArt,x:.42,y:.5,size:.4}],[{fn:backArt,x:0,y:.2,size:1.3}]);v.root.add(s.grp);
 const upd=()=>{s.redraw();v.off+=.15};
 nIn.addEventListener('input',upd);xIn.addEventListener('input',()=>{xIn.value=xIn.value.replace(/\D/g,'');upd()});
 swatches('jer-c',[['Red','#c8102e'],['Royal blue','#1f4fd1'],['Black','#16181d'],['White','#f5f5f0'],['Teal','#18b5a8'],['Sun yellow','#ffc93c']],'#c8102e',c=>{s.color(c);v.kick()});
 v.update=t=>{s.grp.position.y=Math.sin(t*1.2)*.04}}

/* reusable van + banner models */
const paintMat=c=>new THREE.MeshPhysicalMaterial({color:lin(c),metalness:.35,roughness:.32,clearcoat:1,clearcoatRoughness:.05});
const decalMat=t=>new THREE.MeshPhysicalMaterial({map:t,transparent:true,roughness:.3,clearcoat:1,clearcoatRoughness:.06,depthWrite:false,polygonOffset:true,polygonOffsetFactor:-2});
function vanModel(paint,dm){
 const glass=new THREE.MeshPhysicalMaterial({color:lin('#0c1218'),metalness:.2,roughness:.04,clearcoat:1,side:THREE.DoubleSide,envMapIntensity:1.6});
 const rubber=new THREE.MeshStandardMaterial({color:lin('#141517'),roughness:.85}),plastic=new THREE.MeshStandardMaterial({color:lin('#1c2228'),roughness:.55,side:THREE.DoubleSide}),chrome=new THREE.MeshStandardMaterial({color:lin('#d9dde2'),metalness:1,roughness:.18});
 const lamp=new THREE.MeshStandardMaterial({color:lin('#fff6d8'),emissive:lin('#ffe7a8'),emissiveIntensity:1.4,roughness:.1}),tail=new THREE.MeshStandardMaterial({color:lin('#8a0f12'),emissive:lin('#c81d25'),emissiveIntensity:.7,roughness:.2});
 const van=new THREE.Group();
 const add=(geo,m,x,y,z)=>{const o=new THREE.Mesh(geo,m);o.position.set(x,y,z);van.add(o);return o};
 const s=new THREE.Shape();s.moveTo(1.92,.32);s.absarc(1.5,.32,.42,0,Math.PI,false);s.lineTo(-.63,.32);s.absarc(-1.05,.32,.42,0,Math.PI,false);s.lineTo(-1.62,.32);s.quadraticCurveTo(-1.7,.32,-1.7,.42);s.lineTo(-1.7,1.6);s.quadraticCurveTo(-1.7,1.72,-1.58,1.72);s.lineTo(1,1.72);s.quadraticCurveTo(1.15,1.72,1.25,1.6);s.lineTo(1.72,1.18);s.quadraticCurveTo(1.78,1.12,1.9,1.1);s.lineTo(2.04,1.07);s.quadraticCurveTo(2.14,1.05,2.14,.95);s.lineTo(2.14,.42);s.quadraticCurveTo(2.14,.32,2.04,.32);s.lineTo(1.92,.32);
 add(new THREE.ExtrudeGeometry(s,{depth:1.36,bevelEnabled:true,bevelThickness:.07,bevelSize:.07,bevelSegments:6,curveSegments:32}).translate(0,0,-.68),paint,0,0,0);
 const nrm=new THREE.Vector3(.42,.47,0).normalize();const ws=add(new THREE.PlaneGeometry(1.22,.5),glass,1.485,1.39,0);ws.position.addScaledVector(nrm,.074);ws.lookAt(ws.position.clone().add(nrm));
 const sw=new THREE.Shape();sw.moveTo(1.02,1.12);sw.lineTo(1.62,1.12);sw.lineTo(1.24,1.55);sw.lineTo(1.02,1.55);sw.closePath();const swg=new THREE.ShapeGeometry(sw);
 for(const z of[.753,-.753]){add(swg,glass,0,0,z);add(new THREE.PlaneGeometry(.012,1.15),plastic,1,.95,z*1.0007);add(RB(.14,.035,.03,.012),chrome,1.12,1.0,z>0?.765:-.765);const mr=add(RB(.05,.16,.12,.02),plastic,1.66,1.2,z>0?.86:-.86)}
 for(const z of[.48,-.48])add(RB(.06,.13,.32,.03),lamp,2.2,.87,z);for(const z of[.62,-.62])add(RB(.05,.32,.12,.02),tail,-1.77,1.05,z);
 add(RB(.05,.24,.7,.03),plastic,2.215,.64,0);for(const y of[.58,.64,.7])add(new THREE.BoxGeometry(.012,.02,.62),chrome,2.245,y,0);
 add(RB(.16,.16,1.58,.05),plastic,2.2,.38,0);add(RB(.16,.16,1.58,.05),plastic,-1.76,.38,0);
 const TY=new THREE.TorusGeometry(.265,.095,24,64),RIM=new THREE.CylinderGeometry(.2,.2,.1,40).rotateX(Math.PI/2),HUB=new THREE.CylinderGeometry(.06,.06,.13,20).rotateX(Math.PI/2),SP=new THREE.BoxGeometry(.38,.035,.03);
 for(const x of[1.5,-1.05])for(const z of[.66,-.66]){const w=new THREE.Group();w.position.set(x,.36,z);w.add(new THREE.Mesh(TY,rubber),new THREE.Mesh(RIM,new THREE.MeshStandardMaterial({color:lin('#2a2f35'),metalness:.6,roughness:.4})),new THREE.Mesh(HUB,chrome));for(let k=0;k<3;k++){const sp=new THREE.Mesh(SP,chrome);sp.rotation.z=k*Math.PI/3;sp.position.z=z>0?.05:-.05;w.add(sp)}van.add(w)}
 const DG=new THREE.PlaneGeometry(2.5,.82).translate(1.25,0,0);const L=add(DG,dm,-1.55,1.21,.752),Rr=add(DG,dm,.95,1.21,-.752);Rr.rotation.y=Math.PI;return{van,L,Rr}}
function bannerModel(t){const g_=new THREE.Group();
 const metal=new THREE.MeshStandardMaterial({color:lin('#c3c9cf'),roughness:.25,metalness:.95}),darkM=new THREE.MeshStandardMaterial({color:lin('#1a242c'),roughness:.4,metalness:.4});
 const base=new THREE.Mesh(RB(1.16,.12,.3,.05),metal);base.position.y=.07;g_.add(base);
 for(const x of[-.5,.5]){const f=new THREE.Mesh(RB(.06,.03,.5,.012),darkM);f.position.set(x,.015,0);g_.add(f)}
 const pole=new THREE.Mesh(new THREE.CylinderGeometry(.014,.014,2.6,12),metal);pole.position.set(0,1.44,-.06);g_.add(pole);
 const bn=new THREE.Mesh(new THREE.PlaneGeometry(1.04,2.5,1,40).translate(0,1.25,0),new THREE.MeshStandardMaterial({map:t,roughness:.5,side:THREE.DoubleSide,normalMap:KNIT,normalScale:new THREE.Vector2(.08,.08)}));bn.position.set(0,.13,0);g_.add(bn);
 const rail=new THREE.Mesh(RB(1.08,.04,.04,.015),metal);g_.add(rail);
 return{grp:g_,bn,rail}}
function roll(p,t,bn,rail){let s=p<1.5?easeOut(p/1.5):p<6.2?1:p<7.2?1-easeIO(p-6.2):0;if(reduce)s=1;s=Math.max(.002,s);bn.scale.y=s;t.repeat.y=s;t.offset.y=1-s;rail.position.y=.13+2.5*s+.02}

/* VAN */
if(has('van')){const v=view('van',{R:2.35,speed:.32,floor:-.86,fs:6.2,up:.3});let col='#f5f5f0',d='Stripes',ap=0;
 const paint=paintMat(col);const t=tex(1024,336,(g,w,h)=>vanArt[d](g,w,h,isDark(col)?'#ffffff':C.ink));
 const {van,L,Rr}=vanModel(paint,decalMat(t));van.position.set(-.21,-.86,0);v.root.add(van);
 swatches('van-c',[['White','#f5f5f0'],['Black','#16181d'],['Silver','#b9bec5'],['Red','#c8102e'],['Navy','#1d3557']],col,c=>{col=c;paint.color.copy(lin(c));t.redraw();v.kick()});
 segs('van-d',Object.keys(vanArt),d,n=>{d=n;t.redraw();ap=0;v.kick()});
 v.update=(tt,dt)=>{ap=Math.min(1,ap+dt*.8);L.scale.x=Rr.scale.x=Math.max(.001,easeOut(ap))}}

/* BANNER */
if(has('banner')){const v=view('banner',{R:1.65,mode:'sway',amp:.55,floor:-1.35,fs:4.6});let d='Launch offer',t0=-1;
 const t=tex(400,1000,(g,w,h)=>banArt[d](g,w,h));const {grp,bn,rail}=bannerModel(t);grp.position.y=-1.35;v.root.add(grp);
 segs('ban-d',Object.keys(banArt),d,n=>{d=n;t.redraw();t0=-1;v.kick()});
 v.update=tt=>{if(t0<0)t0=tt;roll((tt-t0)%8,t,bn,rail)}}

/* HERO B: showroom carousel. site: one model per service on the rate card
   (hero-items), built the first time it is shown, and the next one built
   while the current one is on show, so the page does not pay for ten models
   up front. Flat pieces (tees, banners, stickers, prints, the badge) sway to face the
   visitor instead of spinning edge-on; the van turns all the way. */
if(has('heroB')&&HB){const v=view('heroB',{R:2.45,speed:.3,floor:-1.3,fs:7.5,up:.2});const FY=-1.3;
 v.look=(w,h)=>w/h<1?[0,-.15]:w/h>1.35?[-1.5,-.6]:[-.7,-.45];
 const metal=new THREE.MeshStandardMaterial({color:lin('#c3c9cf'),roughness:.25,metalness:.95}),alu=new THREE.MeshStandardMaterial({color:lin('#1d262e'),roughness:.4,metalness:.6});
 const grp=(...o)=>{const g=new THREE.Group();o.forEach(x=>g.add(x));return g};
 const at=(m,x,y,z)=>{m.position.set(x,y,z);return m};
 const M={
  tee(){const s=shirt('#1d3557',[{fn:teeArt.Badge,x:0,y:.22,size:1}],[{fn:logoArt,x:0,y:.78,size:.5}]);return{g:grp(s.grp),sc:1.1,flat:1,upd:t=>{s.grp.position.y=Math.sin(t*1.1)*.04}}},
  jersey(){const back=(g,w,h,ink)=>{mid(g);g.fillStyle=ink;fit(g,'SAMOA',440,62);g.fillText('SAMOA',w/2,80);fit(g,'10',440,280);g.fillText('10',w/2,310)},chest=(g,w,h,ink)=>{mid(g);g.fillStyle=ink;fit(g,'10',420,300);g.fillText('10',w/2,h/2)};
   const s=shirt('#c8102e',[{fn:chest,x:.42,y:.5,size:.4}],[{fn:back,x:0,y:.2,size:1.3}]);return{g:grp(s.grp),sc:1.1,flat:1,base:Math.PI,upd:t=>{s.grp.position.y=Math.sin(t*1.1)*.04}}},
  banner(){const t=tex(1024,400,(g,w,h)=>{g.fillStyle=C.ink;g.fillRect(0,0,w,h);const s=g.createLinearGradient(0,0,w*.36,h);s.addColorStop(0,C.coral);s.addColorStop(1,C.sun);g.fillStyle=s;g.fillRect(0,0,w*.36,h);mid(g);g.fillStyle=C.ink;fit(g,'INKPRO',w*.28,80);g.fillText('INKPRO',w*.18,h/2);g.textAlign='left';g.fillStyle='#fff';fit(g,'GRAND OPENING',w*.56,80);g.fillText('GRAND OPENING',w*.41,h*.42);g.fillStyle=C.mint;font(g,30,500);g.fillText('Saturday · Apia · All welcome',w*.41,h*.66);g.strokeStyle='rgba(255,255,255,.18)';g.lineWidth=3;g.strokeRect(10,10,w-20,h-20)});
   const geo=new THREE.PlaneGeometry(2.8,1.1,48,1),p=geo.attributes.position;for(let i=0;i<p.count;i++)p.setZ(i,Math.sin(p.getX(i)*2.4)*.035);geo.computeVertexNormals();
   const g=new THREE.Group();g.add(at(new THREE.Mesh(geo,new THREE.MeshStandardMaterial({map:t,roughness:.55,side:THREE.DoubleSide,normalMap:KNIT,normalScale:new THREE.Vector2(.08,.08)})),0,1.55,0));
   const eye=new THREE.TorusGeometry(.028,.009,8,24),rope=new THREE.MeshStandardMaterial({color:lin('#e9e4d8'),roughness:.9});
   for(const x of[-1.33,1.33])for(const y of[1.04,2.06]){g.add(at(new THREE.Mesh(eye,metal),x,y,.04*Math.sin(x*2.4)));const r=new THREE.Mesh(new THREE.CylinderGeometry(.008,.008,.24,6).rotateZ(Math.PI/2),rope);g.add(at(r,x+(x>0?.12:-.12),y,0))}
   for(const x of[-1.58,1.58]){g.add(at(new THREE.Mesh(new THREE.CylinderGeometry(.03,.03,2.3,16),metal),x,1.15,0));g.add(at(new THREE.Mesh(RB(.34,.06,.34,.02),alu),x,.03,0))}
   g.position.y=FY;return{g,sc:.95,flat:1}},
  stickers(){const g=new THREE.Group(),st=[],P=[[-.95,.55,.1,.95],[.05,.8,-.05,.8],[.95,.5,.15,.9],[-.55,-.35,.2,.85],[.45,-.3,0,1],[1.25,-.45,-.1,.7],[-1.3,-.5,-.15,.7]];
   P.forEach(([x,y,z,s],i)=>{const k=sticker(i,i%2===1);k.scale.setScalar(s);k.userData.p=[x,y,z];g.add(k);st.push(k)});
   for(let i=0;i<4;i++){const k=sticker(i+3,i%2===0);k.scale.setScalar(.6);k.rotation.x=-Math.PI/2;k.rotation.z=i*.7;k.position.set((i-1.5)*.06,FY+.02+i*.028,(i%2)*.06);g.add(k)}
   return{g,sc:1,flat:1,upd:t=>st.forEach((k,i)=>{const[x,y,z]=k.userData.p;k.position.set(x,y+Math.sin(t*1.2+i*1.7)*.07,z);k.rotation.set(Math.sin(t*.8+i)*.18,Math.sin(t*.6+i*2)*.3,Math.sin(t*.5+i)*.12)})}},
  sheet(){const g=new THREE.Group();g.add(new THREE.Mesh(RB(1.5,2.1,.02,.01),new THREE.MeshStandardMaterial({color:lin('#f4f1ea'),roughness:.85})));
   const lt=tex(512,80,(c,w,h)=>{c.fillStyle='#f4f1ea';c.fillRect(0,0,w,h);mid(c);c.fillStyle=C.ink;font(c,30);c.fillText('INKPRO · KISS-CUT',w/2,h/2)});g.add(at(new THREE.Mesh(new THREE.PlaneGeometry(1.1,.17),new THREE.MeshStandardMaterial({map:lt,roughness:.8})),0,.9,.012));
   let pk=null;for(let r=0;r<4;r++)for(let c=0;c<3;c++){const i=r*3+c,k=sticker(i,(r+c)%2===0);k.scale.setScalar(.36);if(i===10){pk=k;const hole=new THREE.Mesh((r+c)%2===0?SG.cf:SG.sf,new THREE.MeshStandardMaterial({color:lin('#e2ddd2'),roughness:.9}));hole.scale.setScalar(.36);g.add(at(hole,(c-1)*.44,.52-r*.44,.012));k.position.set(.62,-.62,.5);g.add(k);continue}k.position.set((c-1)*.44,.52-r*.44,.016);g.add(k)}
   return{g,sc:1,flat:1,upd:t=>{pk.position.y=-.55+Math.sin(t*1.4)*.08;pk.rotation.set(-.3+Math.sin(t*.9)*.15,-.5+Math.sin(t*.7)*.3,Math.sin(t)*.3)}}},
  van(){const vt=tex(1024,336,(g,w,h)=>vanArt.Stripes(g,w,h,C.ink));const {van}=vanModel(paintMat('#f5f5f0'),decalMat(vt));van.position.set(-.21,FY,0);return{g:grp(van),sc:1}},
  window(){const g=new THREE.Group(),W=2.7,H=1.9,y0=.18;
   const t=tex(1024,720,(c,w,h)=>{wallArt.Promo(c,w,h);c.globalCompositeOperation='destination-out';c.fillStyle='#000';const s=11;for(let y=s/2,r=0;y<h;y+=s,r++)for(let x=r%2?s:s/2;x<w;x+=s){c.beginPath();c.arc(x,y,3.3,0,7);c.fill()}c.globalCompositeOperation='source-over'});
   g.add(at(new THREE.Mesh(new THREE.PlaneGeometry(W,H),new THREE.MeshPhysicalMaterial({color:lin('#9fc9cf'),transparent:true,opacity:.18,roughness:.05,metalness:.1,side:THREE.DoubleSide,depthWrite:false})),0,y0+H/2,0));
   g.add(at(new THREE.Mesh(new THREE.PlaneGeometry(W,H),new THREE.MeshStandardMaterial({map:t,transparent:true,alphaTest:.05,roughness:.45,side:THREE.DoubleSide})),0,y0+H/2,.012));
   const bar=(w,h,x,y)=>g.add(at(new THREE.Mesh(RB(w,h,.1,.015),alu),x,y,0));bar(W+.16,.08,0,y0+H+.04);bar(W+.16,.14,0,y0-.07);bar(.08,H,-W/2-.04,y0+H/2);bar(.08,H,W/2+.04,y0+H/2);
   g.add(at(new THREE.Mesh(RB(W+.5,.06,.5,.02),new THREE.MeshStandardMaterial({color:lin('#2a3138'),roughness:.8})),0,.03,0));
   g.position.y=FY;return{g,sc:.95,flat:1}},
  canvas(){const t=tex(1024,683,(c,w,h)=>cvArt.Sunset(c,w,h)),side=new THREE.MeshStandardMaterial({color:lin('#2a2f35'),roughness:.85}),front=new THREE.MeshStandardMaterial({map:t,roughness:.8,normalMap:KNIT,normalScale:new THREE.Vector2(.3,.3)});
   const fr=new THREE.Mesh(RB(2.4,1.6,.12,.015),[side,side,side,side,front,side]);return{g:grp(fr),sc:1,flat:1,upd:t=>{fr.position.y=Math.sin(t*.9)*.07}}},
  pullup(){const bt=tex(400,1000,(g,w,h)=>banArt['Launch offer'](g,w,h));const bm=bannerModel(bt);bm.grp.position.y=FY;const m={g:grp(bm.grp),sc:1.05,flat:1,t0:-1,upd:t=>{if(m.t0<0)m.t0=t;roll(Math.min(t-m.t0,3),bt,bm.bn,bm.rail)}};return m},
  badge(){const t=tex(512,512,(c,w,h)=>{const cx=w/2,cy=h/2;c.fillStyle='#f6f1e7';c.fillRect(0,0,w,h);
    for(let i=0;i<36;i++){const a=i/36*Math.PI*2,r=w*.4;c.save();c.translate(cx+Math.cos(a)*r,cy+Math.sin(a)*r);c.rotate(a+Math.PI/2+.5);c.fillStyle=i%2?'#7d9a72':'#56744f';c.beginPath();c.ellipse(0,0,7,17,0,0,7);c.fill();c.restore()}
    for(let i=0;i<8;i++){const a=i/8*Math.PI*2+.2,x=cx+Math.cos(a)*w*.4,y=cy+Math.sin(a)*w*.4;c.fillStyle=i%2?'#ffffff':'#ecc9d2';c.beginPath();c.arc(x,y,12,0,7);c.fill();c.fillStyle='#e3b54a';c.beginPath();c.arc(x,y,4,0,7);c.fill()}
    c.save();c.beginPath();c.ellipse(cx,cy-4,w*.16,w*.2,0,0,7);c.clip();const pg=c.createLinearGradient(0,cy-w*.2,0,cy+w*.2);pg.addColorStop(0,'#d3d7db');pg.addColorStop(1,'#959ca3');c.fillStyle=pg;c.fillRect(0,0,w,h);c.fillStyle='#646c74';c.beginPath();c.arc(cx,cy-26,32,0,7);c.fill();c.beginPath();c.ellipse(cx,cy+70,66,54,0,Math.PI,0);c.fill();c.restore();
    c.strokeStyle='#b8933e';c.lineWidth=4;c.beginPath();c.ellipse(cx,cy-4,w*.16,w*.2,0,0,7);c.stroke();
    mid(c);c.fillStyle='#2e2440';font(c,19);c.fillText('IN LOVING MEMORY',cx,cy-w*.265);font(c,18,500);c.fillText('1948 – 2026',cx,cy+w*.265)});
   const g=new THREE.Group(),R0=.62;
   g.add(new THREE.Mesh(new THREE.CylinderGeometry(R0,R0,.07,96).rotateX(Math.PI/2),new THREE.MeshStandardMaterial({color:lin('#c9a44c'),metalness:.9,roughness:.3})));
   g.add(at(new THREE.Mesh(new THREE.CircleGeometry(R0*.93,96),new THREE.MeshPhysicalMaterial({map:t,roughness:.35,clearcoat:1,clearcoatRoughness:.08})),0,0,.037));
   g.add(at(new THREE.Mesh(new THREE.TorusGeometry(R0*.965,.022,12,96),new THREE.MeshStandardMaterial({color:lin('#d8b45a'),metalness:1,roughness:.22})),0,0,.035));
   const tail=new THREE.Shape();tail.moveTo(-.12,0);tail.lineTo(.12,0);tail.lineTo(.12,-1);tail.lineTo(0,-.88);tail.lineTo(-.12,-1);tail.closePath();
   const satin=new THREE.MeshPhysicalMaterial({color:lin('#3a2a5c'),roughness:.32,clearcoat:.4,clearcoatRoughness:.3,side:THREE.DoubleSide});
   for(const s of[-1,1]){const r=new THREE.Mesh(new THREE.ShapeGeometry(tail),satin);r.position.set(s*.17,-.3,-.05);r.rotation.z=s*.22;g.add(r)}
   g.position.y=.25;return{g,sc:1.2,flat:1,upd:t=>{g.position.y=.25+Math.sin(t*1.1)*.05}}},
  print(name){const t=tex(512,704,(c,w,h)=>{c.fillStyle=C.ink;c.fillRect(0,0,w,h);const s=c.createLinearGradient(0,0,w,h*.5);s.addColorStop(0,C.coral);s.addColorStop(1,C.sun);c.fillStyle=s;c.fillRect(0,0,w,h*.5);mid(c);c.fillStyle='#fff';const words=String(name).toUpperCase().split(' ');let lines=[''];for(const wd of words){const l=lines[lines.length-1];font(c,40);if(c.measureText((l+' '+wd).trim()).width>w-80&&l)lines.push(wd);else lines[lines.length-1]=(l+' '+wd).trim()}lines.forEach((l,i)=>{fit(c,l,w-80,40);c.fillText(l,w/2,h*.62+i*50)});c.fillStyle=C.ink;font(c,52);c.fillText('INKPRO',w/2,h*.25);c.fillStyle=C.mint;font(c,18,500);c.fillText('inkprosamoa.com',w/2,h*.92)});
   const side=new THREE.MeshStandardMaterial({color:lin('#e9e4d8'),roughness:.9}),p=new THREE.Mesh(RB(1.6,2.2,.03,.01),[side,side,side,side,new THREE.MeshStandardMaterial({map:t,roughness:.6}),side]);return{g:grp(p),sc:1,flat:1,upd:t=>{p.position.y=Math.sin(t*.9)*.06}}}
 };
 const items=HB.items.map(d=>({d,m:null,k:0}));
 const ensure=i=>{const it=items[i];if(!it.m){const m=(M[it.d.model]||M.print)(it.d.name);m.g.scale.setScalar(.001);m.g.visible=false;m.g.traverse(o=>{if(o.isMesh){o.castShadow=true;o.receiveShadow=true}});v.root.add(m.g);it.m=m}return it.m};
 let cur=HB.cur;ensure(cur);
 HB.on(i=>{cur=i;const m=ensure(i);if('t0'in m)m.t0=-1});
 v.update=(t,dt)=>{HB.tick(dt,v.drag);const nx=(cur+1)%items.length;if(!items[nx].m&&items[cur].k>.95)ensure(nx);
  items.forEach((it,i)=>{const m=it.m;if(!m)return;it.k+=((i===cur?1:0)-it.k)*Math.min(1,dt*(reduce?20:3.2));m.g.visible=it.k>.01;if(!m.g.visible)return;
   m.g.scale.setScalar(Math.max(.001,m.sc*it.k));m.g.rotation.y=(m.flat?Math.sin(v.rot)*.55-v.rot+(m.base||0):0)+(1-it.k)*2.2;m.upd&&m.upd(t,m)})}}

/* STICKERS */
if(has('stickers')){const v=view('stickers',{R:2.1,speed:.4,floor:-1.3,fs:5});const st=[];
 for(let i=0;i<8;i++){const k=sticker(i,i%2===1);k.scale.setScalar(.85);k.userData.a=i/8*Math.PI*2;v.root.add(k);st.push(k)}
 for(let i=0;i<5;i++){const k=sticker(i+3,i%2===0);k.scale.setScalar(.6);k.rotation.x=-Math.PI/2;k.rotation.z=i*.7;k.position.set((i-2)*.05,-1.28+i*.028,(i%2)*.06);v.root.add(k)}
 let order=[...stickerArt.keys()],pop=1;
 document.getElementById('stk-s').onclick=()=>{order.sort(()=>Math.random()-.5);st.forEach((k,i)=>k.userData.t.redraw(stickerArt[order[i%order.length]]));pop=0;v.kick()};
 v.update=(tt,dt)=>{pop=Math.min(1,pop+dt*1.6);st.forEach((k,i)=>{const a=k.userData.a;k.position.set(Math.cos(a)*1.35,Math.sin(tt*1.2+i)*.18+(i%2?.35:-.25),Math.sin(a)*1.35);k.rotation.set(Math.sin(tt*.8+i)*.25,Math.PI/2-a+Math.sin(tt+i)*.35+(1-back(pop))*Math.PI*2,0)})}}

/* WALL */
if(has('wall')){const v=view('wall',{R:2.45,mode:'sway',amp:.35,floor:-1.35,fs:6});let d='Shopfront',t0=-1;
 const conc=tex(512,512,(g,w,h)=>{g.fillStyle='#cfc9bf';g.fillRect(0,0,w,h);for(let i=0;i<9000;i++){const a=Math.random()*.08;g.fillStyle=Math.random()<.5?`rgba(0,0,0,${a})`:`rgba(255,255,255,${a})`;g.fillRect(Math.random()*w,Math.random()*h,2,2)}});
 const wall=new THREE.Mesh(RB(4.4,2.6,.14,.02),new THREE.MeshStandardMaterial({map:conc,roughness:.95,normalMap:KNIT,normalScale:new THREE.Vector2(.15,.15)}));v.root.add(wall);
 const trim=new THREE.Mesh(RB(4.5,.08,.22,.02),new THREE.MeshStandardMaterial({color:lin('#1a242c'),roughness:.4,metalness:.5}));trim.position.y=1.33;v.root.add(trim);
 const t=tex(1024,563,(g,w,h)=>wallArt[d](g,w,h));const gm=new THREE.MeshPhysicalMaterial({map:t,transparent:true,roughness:.5,depthWrite:false,polygonOffset:true,polygonOffsetFactor:-2});
 const gp=new THREE.Mesh(new THREE.PlaneGeometry(4,2.2).translate(2,0,0),gm);gp.position.set(-2,0,.072);v.root.add(gp);
 const sq=new THREE.Group();sq.add(new THREE.Mesh(RB(.05,2.36,.1,.02),new THREE.MeshStandardMaterial({color:lin('#ff5a36'),roughness:.35})));const hd=new THREE.Mesh(RB(.12,.5,.14,.04),new THREE.MeshStandardMaterial({color:lin('#14202a'),roughness:.5}));hd.position.z=.1;sq.add(hd);sq.position.z=.15;v.root.add(sq);
 segs('wall-d',Object.keys(wallArt),d,n=>{d=n;t.redraw();t0=-1;v.kick()});
 v.update=tt=>{if(t0<0)t0=tt;const p=(tt-t0)%9;let s=p<2.6?easeIO(p/2.6):1;if(reduce)s=1;s=Math.max(.002,s);gp.scale.x=s;t.repeat.x=s;gm.opacity=p>8.3?1-(p-8.3)/.7:1;sq.visible=p<2.8&&!reduce;sq.position.x=-2+4*s}}

/* CANVAS */
if(has('canvas')){const v=view('canvas',{R:1.75,mode:'sway',amp:.5,floor:-1.25,fs:4.8});let d='Sunset',img=null,pop=1;
 const t=tex(1024,683,(g,w,h)=>{if(img){const r=Math.max(w/img.width,h/img.height),iw=img.width*r,ih=img.height*r;g.drawImage(img,(w-iw)/2,(h-ih)/2,iw,ih)}else cvArt[d](g,w,h)});
 const side=new THREE.MeshStandardMaterial({color:lin('#2a2f35'),roughness:.85}),front=new THREE.MeshStandardMaterial({map:t,roughness:.8,normalMap:KNIT,normalScale:new THREE.Vector2(.3,.3)});
 const fr=new THREE.Mesh(RB(2.4,1.6,.12,.015),[side,side,side,side,front,side]);v.root.add(fr);
 segs('cv-d',Object.keys(cvArt),d,n=>{d=n;img=null;t.redraw();pop=0;v.kick()});
 document.getElementById('cv-f').addEventListener('change',e=>{const f=e.target.files[0];if(!f)return;const im=new Image();im.onload=()=>{img=im;t.redraw();pop=0;v.kick();document.querySelectorAll('#cv-d .seg').forEach(b=>b.setAttribute('aria-pressed','false'))};im.src=URL.createObjectURL(f)});
 v.update=(tt,dt)=>{pop=Math.min(1,pop+dt*1.8);fr.position.y=Math.sin(tt*.9)*.07;fr.rotation.x=(1-easeOut(pop))*Math.PI*.5+Math.sin(tt*.7)*.04}}

views.forEach(v=>v.root.traverse(o=>{if(o.isMesh){o.castShadow=true;o.receiveShadow=true}}));
Promise.all([document.fonts.load("700 40px Unbounded"),document.fonts.load("500 40px Unbounded")]).then(()=>redraws.forEach(r=>r())).catch(()=>{});

/* ---------- loop ---------- */
let last=performance.now()/1000,drew=true;
function frame(ms){const t=ms/1000,dt=Math.min(.05,t-last);last=t;smx+=(mx-smx)*.05;smy+=(my-smy)*.05;
 const top=header?Math.max(0,header.getBoundingClientRect().bottom):0,H=innerHeight;
 /* site: once nothing is on screen, clear once and then do no GPU work at all */
 const shown=views.map(v=>[v,v.el.getBoundingClientRect()]).filter(([,r])=>!(r.bottom<top||r.top>H||r.width<2));
 if(!shown.length){if(drew){R.setScissorTest(false);R.clear();drew=false}requestAnimationFrame(frame);return}
 drew=true;
 R.setScissorTest(false);R.clear();R.setScissorTest(true);
 for(const [v,r] of shown){
  v.appear=Math.min(1,v.appear+dt*(reduce?10:1.4));
  if(v.mode==='spin'){if(!v.drag){v.vel*=.94;v.rot+=v.vel+(reduce?0:v.speed*dt)}}else{if(!v.drag)v.off*=.97;v.rot=v.base+(reduce?0:Math.sin(t*.6)*v.amp)+v.off}
  v.root.rotation.y=v.rot;v.root.scale.setScalar(Math.max(.001,back(v.appear)));
  v.update&&v.update(t,dt);
  v.ring.material.opacity=.35+.25*Math.sin(t*2);v.arc.rotation.z=t*.4;
  place(v,r.width,r.height);v.camera.aspect=r.width/r.height;v.camera.updateProjectionMatrix();
  R.setViewport(r.left,H-r.bottom,r.width,r.height);const st=Math.max(r.top,top);R.setScissor(r.left,H-r.bottom,r.width,Math.max(0,r.bottom-st));R.setScissorTest(true);
  R.render(v.scene,v.camera)}
 requestAnimationFrame(frame)}
requestAnimationFrame(frame);
}
}
