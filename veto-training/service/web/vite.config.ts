import vueJsx from '@vitejs/plugin-vue-jsx';
import { readFileSync, readdirSync } from 'node:fs';
import { defineConfig } from 'vitest/config';

export default defineConfig({
  plugins: [vueJsx({enableObjectSlots:false}), {
    name:'focess-notices',
    generateBundle() {
      const root='node_modules/@focess/ui';
      this.emitFile({type:'asset',fileName:'licenses/focess-ui.txt',source:readFileSync(root+'/LICENSE')});
      for(const name of readdirSync(root+'/dist/licenses')) {
        if(name.startsWith('focess-ui-') && name.endsWith('.txt'))
          this.emitFile({type:'asset',fileName:'licenses/'+name,source:readFileSync(root+'/dist/licenses/'+name)});
      }
    },
  }],
  test:{environment:'jsdom',testTimeout:30000,setupFiles:['./src/test-setup.ts']},
  build:{sourcemap:false,chunkSizeWarningLimit:750},
});
