// Lumi 的记忆星云入口：读 data/sky.json（由 tools/lumi_sky 每天更新）。原版演示仍是 index.html。
import {createMemorySky} from '../src/index.js';
import '../demo/demo.css';

const host = document.querySelector('#sky');
const fail = text => { host.textContent = text; host.style.cssText = 'color:#ccc;padding:2rem;font:14px sans-serif'; };

try {
  const SKY_URL = import.meta.env.VITE_SKY_URL || '/data/sky.json'; // 小家里是只读接口，开发时是 vite 的 /data
  const res = await fetch(SKY_URL + '?t=' + Date.now(), {cache: 'no-store'});
  if (!res.ok) throw new Error('HTTP ' + res.status);
  const raw = await res.json();
  const nodes = Array.isArray(raw.nodes) ? raw.nodes : [];
  const ids = new Set(nodes.map(n => n.id));
  const pairs = list => (Array.isArray(list) ? list : []).filter(p => Array.isArray(p) && ids.has(p[0]) && ids.has(p[1]));
  const families = (Array.isArray(raw.families) ? raw.families : [])
    .map(f => ({...f, members: (f.members || []).filter(id => ids.has(id))}))
    .filter(f => f.members.length);
  createMemorySky(host, {data: {nodes, links: pairs(raw.links), softlinks: pairs(raw.softlinks), families}, title: 'Lumi 的记忆星云'});
} catch (e) {
  fail('读不到星云数据：' + e.message + '（先运行 tools/lumi_sky/lumi_sky.py 生成）');
}
