/* EVARA shared sound engine (original Web Audio synthesis). Muted by default, never autoplays; preference saved as evara_sound. */
var Sound=(function(){
var ctx,master,bus,on=false,pending=false,vol=.5,timer,noise,saved={};
try{saved=JSON.parse(localStorage.getItem('evara_sound')||'{}')}catch(e){}
if(typeof saved.vol==='number')vol=Math.min(1,Math.max(0,saved.vol));
function save(){try{localStorage.setItem('evara_sound',JSON.stringify({on:on||pending,vol:vol}))}catch(e){}}   /* UI preference only, never auth */
function gain(){return vol*vol*.9}
function init(){if(ctx)return;ctx=new (window.AudioContext||window.webkitAudioContext)();master=ctx.createGain();master.gain.value=0;
 var comp=ctx.createDynamicsCompressor();master.connect(comp);comp.connect(ctx.destination);
 var len=ctx.sampleRate*3,buf=ctx.createBuffer(2,len,ctx.sampleRate);for(var c=0;c<2;c++){var d=buf.getChannelData(c);for(var i=0;i<len;i++)d[i]=(Math.random()*2-1)*Math.pow(1-i/len,2.6)}
 var verb=ctx.createConvolver();verb.buffer=buf;var vg=ctx.createGain();vg.gain.value=.55;verb.connect(vg);vg.connect(master);
 bus=ctx.createGain();bus.connect(master);bus.connect(verb);
 noise=ctx.createBuffer(1,ctx.sampleRate*2,ctx.sampleRate);var nd=noise.getChannelData(0);for(var j=0;j<nd.length;j++)nd[j]=Math.random()*2-1;
 /* dreamy pad: soft sustained chord, slowly breathing */
 var lp=ctx.createBiquadFilter();lp.type='lowpass';lp.frequency.value=900;var pg=ctx.createGain();pg.gain.value=.07;lp.connect(pg);pg.connect(bus);
 var lfo=ctx.createOscillator(),lg=ctx.createGain();lfo.frequency.value=.07;lg.gain.value=.035;lfo.connect(lg);lg.connect(pg.gain);lfo.start();
 [146.83,220,293.66,369.99,440,554.37].forEach(function(f,i){[-4,4].forEach(function(dt){var o=ctx.createOscillator();o.type=i%2?'triangle':'sine';o.frequency.value=f;o.detune.value=dt;var g=ctx.createGain();g.gain.value=.16;o.connect(g);g.connect(lp);o.start()})})}
function note(f,at,dur,v){var t=ctx.currentTime+at,o=ctx.createOscillator(),o2=ctx.createOscillator(),g=ctx.createGain();o.frequency.value=f;o2.frequency.value=f*2.76;
 var g2=ctx.createGain();g2.gain.value=.12;o2.connect(g2);g2.connect(g);o.connect(g);g.gain.setValueAtTime(0,t);g.gain.linearRampToValueAtTime(v,t+.012);g.gain.exponentialRampToValueAtTime(.0001,t+dur);g.connect(bus);o.start(t);o2.start(t);o.stop(t+dur+.1);o2.stop(t+dur+.1)}
var PENT=[587.33,659.25,739.99,880,987.77,1108.73,1318.51];
function drift(){if(!on)return;note(PENT[Math.floor(Math.random()*PENT.length)],0,3.2,.035);timer=setTimeout(drift,3500+Math.random()*3500)}
function whoosh(){var s=ctx.createBufferSource();s.buffer=noise;var f=ctx.createBiquadFilter();f.type='bandpass';f.Q.value=.8;var g=ctx.createGain(),t=ctx.currentTime;
 f.frequency.setValueAtTime(280,t);f.frequency.exponentialRampToValueAtTime(1500,t+.9);g.gain.setValueAtTime(0,t);g.gain.linearRampToValueAtTime(.05,t+.35);g.gain.linearRampToValueAtTime(0,t+1);s.connect(f);f.connect(g);g.connect(bus);s.start(t);s.stop(t+1.1)}
function ui(kind){if(!on||!ctx)return;
 if(kind==='tap'){note(880,0,.9,.07);note(1318.51,.07,1.1,.05)}
 else if(kind==='step'){note(659.25,0,.9,.06);note(880,.09,.9,.06);note(1108.73,.18,1.2,.06)}
 else if(kind==='done'){[587.33,739.99,880,1108.73,1479.98].forEach(function(f,i){note(f,i*.11,1.8,.06)})}
 else if(kind==='soft'){note(493.88,0,.7,.04)}
 else if(kind==='whoosh')whoosh()}
function set(v){if(v===on)return;
 if(v){init();ctx.resume();on=true;pending=false;master.gain.cancelScheduledValues(ctx.currentTime);master.gain.setTargetAtTime(gain(),ctx.currentTime,.7);clearTimeout(timer);timer=setTimeout(drift,900);ui('soft')}
 else{on=false;clearTimeout(timer);if(ctx){master.gain.setTargetAtTime(0,ctx.currentTime,.15);setTimeout(function(){if(!on)ctx.suspend()},900)}}
 pending=false;save();paint()}
function setVol(v){vol=v;if(on&&ctx)master.gain.setTargetAtTime(gain(),ctx.currentTime,.1);save()}
var btn,lb,box,rng;
function paint(){var s=on||pending;box.setAttribute('data-on',s);btn.setAttribute('aria-pressed',s);btn.setAttribute('aria-label',s?'Turn sound off':'Turn sound on');lb.textContent=s?'Sound on':'Sound off';
 document.getElementById('sw1').style.display=s?'':'none';document.getElementById('sx').style.display=s?'none':''}
function mount(){btn=document.getElementById('sndBtn');lb=document.getElementById('sndLb');box=document.getElementById('snd');rng=document.getElementById('vol');rng.value=Math.round(vol*100);
 btn.onclick=function(){if(pending){pending=false;save();paint()}else set(!on)};rng.oninput=function(){setVol(rng.value/100)};
 if(saved.on){pending=true;try{init();ctx.resume().then(function(){if(ctx.state==='running'&&pending)set(true)})}catch(e){}   /* you chose sound before: it resumes at your first tap (browsers block autoplay), never by itself */
  var go=function(e){if(e.target.closest&&e.target.closest('#snd'))return;removeEventListener('pointerdown',go,true);removeEventListener('keydown',go,true);if(pending)set(true)};
  addEventListener('pointerdown',go,true);addEventListener('keydown',go,true)}
 paint()}
return {mount:mount,ui:ui}})();