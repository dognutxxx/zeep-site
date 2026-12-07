// Logic/syntax test with DOM/Three.js stubs. Does not claim visual QA.
const fs = require('node:fs');
const vm = require('node:vm');
const assert = require('node:assert/strict');
const path = require('node:path');
const html = fs.readFileSync(path.join(__dirname, 'index.html'), 'utf8');
const script = html.match(/<script>([\s\S]*?)<\/script>/)[1];
const elements = new Map();
const context2d = new Proxy({}, {get: (o,k) => o[k] || (()=>{}), set: (o,k,v)=>(o[k]=v,true)});
const element = id => {
  if (!elements.has(id)) elements.set(id, {
    style:{}, clientWidth:700, clientHeight:235, textContent:'', value:'',
    hidden:false, innerHTML:'', scrollTop:0, scrollHeight:0,
    getContext:()=>context2d, setAttribute:()=>{}, appendChild:()=>{},
    classList:{toggle:()=>{}, add:()=>{}, remove:()=>{}}
  });
  return elements.get(id);
};
const state = {
  on_device:true, runtime:'ESP32-S3 test stub', samples:11,
  sensor:{temperature_c:31,humidity_percent:66},
  anomaly:{ready:true,alarm:false,score:1.25,center:.6,scale:.02},
  latent:{ready:true,label:'comfortable',action:'observe',confidence:.734,dimension:4},
  fan1:false, fan2:false, last_inference_us:900, max_inference_us:2200,
  overruns:0, heap_free:8300000
};
class Vector3 { project(){ return this; } }
const sandbox = {
  document:{getElementById:element, querySelectorAll:()=>[], createElement:()=>element('__created')},
  window:{addEventListener:()=>{}, innerWidth:1280, innerHeight:720},
  THREE:{Vector3}, devicePixelRatio:1, URLSearchParams, Blob, URL,
  fetch:async()=>({ok:true,json:async()=>state}), setInterval:()=>{}, setTimeout:()=>{}
};
vm.createContext(sandbox);
vm.runInContext(script, sandbox);
vm.runInContext('syncUI('+JSON.stringify(state)+')', sandbox);
assert.equal(element('board-text').textContent, 'ESP32-S3: LINKED');
assert.equal(element('val-temp').textContent, '31.0');
assert.equal(element('val-hum').textContent, '66');
assert.equal(element('stat-score').textContent, '1.250');
assert.equal(element('latent-badge').textContent, 'ON DEVICE');
assert.equal(element('latent-label').textContent, 'comfortable');
assert.equal(element('latent-action').textContent, 'observe');
assert.equal(element('latent-confidence').textContent, '0.734');
assert.equal(element('latent-dimension').textContent, '4D');
assert.equal(element('stat-inf-us').textContent, '900 µs');
console.log('UI script syntax and 10 state assertions passed (DOM stubs, no visual QA)');
