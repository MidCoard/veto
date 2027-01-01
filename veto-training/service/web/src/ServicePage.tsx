import { FAlert, FButton, FDialog, FProgress, FTag } from '@focess/ui';
import { defineComponent, ref, type PropType } from 'vue';
import { action, type Snapshot } from './api';
import { storageSize } from './storageSize';

const labels:Record<string,string> = {
  running:'运行中', starting:'正在启动', disabled:'未启用', failed:'启动失败', external:'独立运行',
};

export default defineComponent({
  props:{
    snapshot:{type:Object as PropType<Snapshot>,required:true},
    disabled:{type:Boolean,required:true},
    onRefresh:{type:Function as PropType<()=>Promise<void>>,required:true},
    onStopped:{type:Function as PropType<()=>void>,required:true},
  },
  setup(props) {
    const stopping=ref(false),confirm=ref(false),error=ref(''),refreshing=ref(false);
    async function refreshUsage() {
      if (props.disabled || refreshing.value) return;
      refreshing.value=true;
      try {
        await props.onRefresh();
      } finally {
        refreshing.value=false;
      }
    }
    async function stop() {
      if (stopping.value || props.disabled) return;
      stopping.value=true;
      error.value='';
      try {
        await action(props.snapshot,'service/stop');
        confirm.value=false;
        props.onStopped();
      } catch(e) {
        error.value=e instanceof Error?e.message:'停止请求失败';
      } finally {
        stopping.value=false;
      }
    }
    return ()=>{
      const state=props.snapshot, c=state.capacity;
      return <>
        <div class="section-head page-head"><h2>服务与存储</h2>
          <FButton variant="secondary" loading={refreshing.value} disabled={props.disabled} onClick={refreshUsage}>刷新用量</FButton>
        </div>
        <section class="stack panel">
          <div class="section-head"><h3>训练服务占用</h3>
            {c && !('error' in c) && <strong>{storageSize(c.usedBytes)}{c.limitBytes!=null?' / '+storageSize(c.limitBytes):''}</strong>}
          </div>
          {!c || 'error' in c ? <FAlert tone="warning">{c?.error || '无法读取用量。'}</FAlert> : <>
            {c.warning && <FAlert tone="warning">{c.warning}</FAlert>}
            {c.limitBytes!=null && c.limitBytes > 0 && <FProgress aria-label="训练服务占用" value={Math.min(c.usedBytes,c.limitBytes)} max={c.limitBytes}/>}
            <dl class="usage-grid">
              <div><dt>数据集和快照</dt><dd>{storageSize(c.datasetBytes)}</dd></div>
              <div><dt>评测报告</dt><dd>{storageSize(c.reportBytes)}</dd></div>
              <div><dt>运行文件和日志</dt><dd>{storageSize(c.stateBytes)} / {storageSize(c.stateLimitBytes)}</dd></div>
            </dl>
            <p class="muted">操作预留 {storageSize(c.headroomBytes)}，单次模型最多输出 {storageSize(c.modelLimitBytes)}。</p>
          </>}
        </section>
        <section class="panel stack">
          <h3>磁盘可用空间</h3>
          {state.storage && Object.keys(state.storage).length ? <dl class="usage-grid">{Object.entries(state.storage).map(([volume,free])=>
            <div key={volume}><dt translate="no">{volume}</dt><dd>{storageSize(free)}</dd></div>)}</dl> : <p class="muted">未取得磁盘用量。</p>}
          {state.reserveBytes != null && <p class="muted">写入后，每个目标磁盘须至少留出 {storageSize(state.reserveBytes)}。</p>}
        </section>
        <section class="panel stack">
          <h3>本机服务</h3>
          <div class="row">
            <FTag color="success"><span class="tag-facts"><span translate="no">Trainer</span><span>{state.busy?'任务运行中':'空闲'}</span></span></FTag>
            {(['backend','frontend'] as const).map(key=><FTag key={key} color={state[key]==='failed'?'danger':'muted'}>
              <span class="tag-facts"><span>{key==='backend'?'Veto 后端':'Veto 前端'}</span><span>{labels[state[key]??'']??'未知'}</span></span>
            </FTag>)}
          </div>
          <div>
            <FButton variant="ghost" class="danger-text" disabled={props.disabled} onClick={()=>{error.value='';confirm.value=true;}}>停止训练服务</FButton>
          </div>
        </section>
        {confirm.value && <FDialog modelValue title="停止训练服务？" closeLabel="关闭" dismissible={!stopping.value}
          onUpdate:modelValue={open=>{if(!stopping.value)confirm.value=open;}}
          v-slots={{actions:()=> <>
            <FButton variant="secondary" disabled={stopping.value} onClick={()=>{confirm.value=false;}}>取消</FButton>
            <FButton variant="danger" loading={stopping.value} disabled={props.disabled} onClick={stop}>{stopping.value?'正在请求停止…':'确认停止服务'}</FButton>
          </>}}>
          <div class="stack">
            <p>训练会先保存，导出会等到完成。正在进行的评测和下载会停止，托管的 Veto 前后端也会关闭。</p>
            {error.value && <FAlert tone="danger">{error.value}</FAlert>}
          </div>
        </FDialog>}
      </>;
    };
  },
});
