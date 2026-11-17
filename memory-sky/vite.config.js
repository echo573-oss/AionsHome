import {defineConfig} from 'vite';
// mode=pages：GitHub Pages；mode=home：构建进小家（aion-chat/memory_nebula/static），见 tools/lumi_sky/README.md
export default defineConfig(({mode})=>{
  if (mode==='home') return {
    base:'/memory-nebula-assets/',
    build:{outDir:'../aion-chat/memory_nebula/static', emptyOutDir:true, rollupOptions:{input:'sky.html'}},
  };
  return {base:mode==='pages'?'/memory-sky/':'/'};
});
