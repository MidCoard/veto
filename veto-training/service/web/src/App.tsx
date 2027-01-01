import { computed, defineComponent, nextTick, onBeforeUnmount, onMounted, provide, ref, shallowRef, watchEffect } from 'vue';
import SampleCounts from './SampleCounts';
import TrainerDisclosure from './TrainerDisclosure';
import { FAlert, FButton, FDialog, FIcon, FLink, FNav, FProgress, FSpinner } from '@focess/ui';
import { action, active, getSnapshot, type Profile, type Run, type Settings, type Snapshot } from './api';
import CreateTask, { Parameters } from './CreateTask';
import AssetsPage from './AssetsPage';
import DatasetPage from './DatasetPage';
import ServicePage from './ServicePage';
import { storageSize } from './storageSize';
import EvaluationPage from './EvaluationPage';
import RunDiagnostics from './RunDiagnostics';
import { recordCollection, refreshPages, usePage } from './browse';
import RunHistory from './RunHistory';
import RunReport from './RunReport';

const pages = {tasks:'任务',models:'模型',datasets:'数据集',evaluations:'评测',service:'服务'};
const pageTitles = {...pages, evaluations:'模型评测',service:'服务与存储'};
const Artifacts = recordCollection<string>('artifacts', '模型产物', '搜索文件名或路径');
const Checkpoints = recordCollection<string>('checkpoints', '保存点', '搜索保存点');
type Page = keyof typeof pages;
const pageFromLocation = () => {
  const page = new URLSearchParams(location.search).get('page');
  return page && Object.hasOwn(pages,page) ? page as Page : 'tasks';
};
type Confirmation = {path:string;title:string;name:string;revision:number;settings?:Settings;values?:Record<string,unknown>;remove?:boolean;stop?:boolean;export?:boolean};
const number = new Intl.NumberFormat('zh-CN',{maximumFractionDigits:4});
const metricLabels:Record<string,string> = {epoch:'轮数',loss:'训练损失',eval_loss:'验证损失'};
function Progress({run}:{run:Run}) {
  const p=run.progress;
  const step=p.completed_step ?? 0;
  const exporting=run.status==='exporting';
  const preparing=!exporting && !p.max_steps && p.prepare_total;
  const total=exporting ? p.export_total : preparing ? p.prepare_total : p.max_steps;
  const done=(exporting ? p.export_step : preparing ? p.prepare_step : step) ?? 0;
  const label=exporting ? '导出进度' : preparing ? '数据准备进度' : '训练进度';
  const validating=!exporting && p.validation_total>0 && (p.current_step||0)<=(p.validation_optimizer_step??-1);
  return <div class="stack">
    {(exporting || preparing || !!p.max_steps) && <div>
      <div class="section-head">{exporting ? <span>正在合并与导出模型</span> : preparing ? <span>正在准备数据</span> :
        <span class="inline-facts"><span>第 {number.format(p.epoch || 0)} 轮</span><span>有效批大小 {p.effective_batch ?? '—'}</span></span>}
      {!!total && <strong>{number.format(done)} / {number.format(total)} {exporting ? '张量' : preparing ? '条' : '步'}</strong>}</div>
      <FProgress value={total ? Math.min(done,total) : undefined} max={total || undefined} aria-label={label}/>
    </div>}
    {validating && <div><span>验证样本 {p.validation_completed||0} / {p.validation_total} 条</span>
      <FProgress aria-label="验证进度" value={Math.min(p.validation_completed||0,p.validation_total)} max={p.validation_total}/></div>}
  </div>;
}

type Check = {
  ready:boolean;
  issues:string[];
  counts:Record<string,number|null>;
  destination?:string;
  freeBytes?:number;
};

export default defineComponent({
  setup() {
    const snapshot=shallowRef<Snapshot>();
    const stopped=ref(false);
    const checking=ref<string>();
    const checked=shallowRef<{name:string;result:Check}>();
    const online=ref(true),loading=ref(true),pending=ref(false),error=ref(''),dialogError=ref('');
    const creating=ref(false),editing=shallowRef<Profile>(),confirmation=shallowRef<Confirmation>();
    const archived=ref(false),logs=ref<string>(),logsPending=ref(false);
    const page=ref<Page>(pageFromLocation());
    const revision=ref(0);
    provide(refreshPages,revision);
    const taskList=usePage<Profile>('任务',()=>snapshot.value && page.value==='tasks' ? {kind:'profiles'} : undefined, undefined, revision);
    const main=ref<HTMLElement>();
    const dark=ref(false);
    try {dark.value=localStorage.getItem('veto-trainer-theme')==='dark';}
    catch { /* Browser storage is optional. */ }
    watchEffect(()=>{document.documentElement.dataset.theme=dark.value?'dark':'light';});
    const toggle=()=>{
      dark.value=!dark.value;
      try {localStorage.setItem('veto-trainer-theme',dark.value?'dark':'light');}
      catch { /* Keep the choice for the current page. */ }
    };
    let inFlight:AbortController|undefined;
    async function refresh(replace=false) {
      if(stopped.value || (inFlight && !replace))return;
      inFlight?.abort();
      const controller=new AbortController();
      inFlight=controller;loading.value=true;
      const timeout=setTimeout(()=>controller.abort(),snapshot.value ? 10000 : 45000);
      try {
        const next=await getSnapshot(controller.signal);
        if(inFlight!==controller)return;
        const current=snapshot.value;
        if(current && (replace || current.revision!==next.revision || current.busy!==next.busy ||
          (next.activeRun && (page.value==='tasks' || page.value==='models')) ||
          current.activeDownload?.id!==next.activeDownload?.id)) revision.value++;
        if(JSON.stringify(snapshot.value)!==JSON.stringify(next))snapshot.value=next;
        online.value=true;
      } catch { if(inFlight===controller)online.value=false; }
      finally {
        clearTimeout(timeout);
        if(inFlight===controller){inFlight=undefined;loading.value=false;}
      }
    }
    const reload=()=>refresh(true);
    const visible=()=>{if(!document.hidden)void refresh();};
    const pop=()=>{page.value=pageFromLocation();};
    let timer:number;
    onMounted(()=>{
      void refresh();timer=window.setInterval(visible,5000);
      document.addEventListener('visibilitychange',visible);window.addEventListener('popstate',pop);
    });
    onBeforeUnmount(()=>{
      clearInterval(timer);inFlight?.abort();document.removeEventListener('visibilitychange',visible);window.removeEventListener('popstate',pop);
    });
    const href=(p:Page)=>p==='tasks'?'/':'/?page='+p;
    async function followRoute(event:MouseEvent,destination:Page,focusMain=false) {
      if(event.defaultPrevented||event.ctrlKey||event.metaKey||event.shiftKey||event.altKey||event.button!==0)return;
      event.preventDefault();
      if(destination===page.value)return;
      history.pushState(null,'',href(destination));
      page.value=destination;
      if(focusMain){
        await nextTick();
        window.scrollTo(0,0);
        main.value?.focus({preventScroll:true});
      }
    }
    const disabled=computed(()=>!online.value || pending.value || !!snapshot.value?.stopping);
    async function focusAfterRequest(trigger: EventTarget | null) {
      await nextTick();
      if (trigger instanceof HTMLButtonElement) trigger.focus({preventScroll:true});
    }
    async function checkTask(profile:Profile,trigger:EventTarget|null) {
      const state=snapshot.value;
      if (!state || disabled.value || checking.value) return;
      checking.value=profile.id;
      error.value='';
      let result: Check;
      try {
        result=await action(state,'profiles/'+profile.id+'/check');
      } catch(e) {
        error.value=e instanceof Error?e.message:'无法检查训练配置';
        return;
      } finally {
        checking.value=undefined;
      }
      await focusAfterRequest(trigger);
      checked.value={name:profile.name,result};
    }
    function confirm(value:Omit<Confirmation,'revision'>) {
      dialogError.value='';confirmation.value={...value,revision:snapshot.value!.revision};
    }
    async function execute(path:string,values:Record<string,unknown>={},revision?:number) {
      const state=snapshot.value;
      if(!state || disabled.value)return;
      pending.value=true;error.value='';dialogError.value='';
      try {
        await action({...state,revision:revision ?? state.revision},path,values);
        confirmation.value=undefined;
      } catch(e) {
        const message=e instanceof Error?e.message:'操作失败';
        if(confirmation.value)dialogError.value=message;else error.value=message;
      } finally {await reload();pending.value=false;}
    }
    async function showLog(run:Run,trigger:EventTarget|null) {
      logsPending.value=true;
      let text:string;
      try {text=(await action(snapshot.value!,'runs/'+run.id+'/logs')).text;}
      catch(e){error.value=(e as Error).message;return;}
      finally {logsPending.value=false;}
      await focusAfterRequest(trigger);
      logs.value=text;
    }
    function task(profile:Profile) {
      const state=snapshot.value!;
      const path='profiles/'+profile.id+'/';
      return <article class="record profile" key={profile.id}>
        <div class="section-head">
          <div class="grow"><h3>{profile.name}</h3>
            <p class="muted inline-facts">
              <SampleCounts train={profile.counts?.['training.data']} validation={profile.counts?.['validation.data']}/>
            </p></div>
          <div class="row">
            <FButton size="sm" variant="ghost" disabled={disabled.value||!!checking.value}
              onClick={event=>checkTask(profile,event.currentTarget)}>{checking.value===profile.id?'检查中…':'训练前检查'}</FButton>
            <FButton size="sm" variant="ghost" disabled={disabled.value||state.busy} onClick={()=>{editing.value=profile;creating.value=true;}}>编辑</FButton>
            <FButton size="sm" variant="ghost" class="danger-text" disabled={disabled.value||profile.active} onClick={()=>confirm({path:path+'remove',title:'删除任务？',name:profile.name,remove:true})}>删除</FButton>
            <FButton size="sm" variant="secondary" disabled={disabled.value||state.busy} onClick={()=>confirm({path:path+'start',title:'开始训练？',name:profile.name,settings:profile.settings})}>开始训练</FButton>
          </div>
        </div>
        <TrainerDisclosure summary="数据与参数"><Parameters settings={profile.settings}/></TrainerDisclosure>
      </article>;
    }
    function detail(run:Run,state:Snapshot) {
      const path='runs/'+run.id+'/';
      const name=run.name||run.profile;
      const running=active.has(run.status);
      const pauseRequested=['pause_pending','pausing'].includes(run.status);
      const locked=disabled.value||state.busy||run.archived;
      return <div class="stack run-detail" key={run.id}>
        <div class="run-meta muted">运行编号 <code translate="no">{run.id}</code></div>
        {run.output && <TrainerDisclosure summary="输出目录"><code translate="no">{run.output}</code></TrainerDisclosure>}
        {running && <Progress run={run}/>}
        {run.message && run.status!=='completed' && <p>{run.message}</p>}
        {run.status!=='completed' && <dl class="row">{Object.entries(run.progress).filter(([key])=>Object.hasOwn(metricLabels,key) && (!running || key==='loss' || key==='eval_loss')).map(([key,v])=><div key={key}><dt>{metricLabels[key]}</dt><dd>{number.format(v)}</dd></div>)}</dl>}
        {!!run.artifactsCount && <div><h4>模型产物</h4><Artifacts owner={run.id} render={files => files.map(file=><p key={file}>{file.split(/[\\/]/).pop()}</p>)}/>{page.value !== 'models' && <FLink href={href('models')} variant="ghost" size="sm" onClick={event=>followRoute(event,'models',true)}>查看模型</FLink>}</div>}
        <div class="row">
          {running && run.status!=='exporting' && <FButton disabled={disabled.value||pauseRequested} onClick={()=>execute(path+'pause')}>{pauseRequested?'等待保存…':'暂停并保存'}</FButton>}
          {running && <FButton variant="danger" disabled={disabled.value} onClick={()=>confirm({path:path+'stop',title:run.status==='exporting'?'立即停止导出？':'立即停止训练？',name,stop:true})}>立即停止</FButton>}
          {run.exportReady && <FButton disabled={locked} onClick={()=>confirm({path:path+'export',title:'重新导出模型？',name,export:true})}>重试导出</FButton>}
          <FButton size="sm" variant="secondary" disabled={disabled.value||logsPending.value} onClick={event=>showLog(run,event.currentTarget)}>查看日志</FButton>
          {!running && <FButton size="sm" variant="ghost" disabled={disabled.value} onClick={()=>execute(path+(run.archived?'restore':'archive'))}>{run.archived?'恢复记录':'归档记录'}</FButton>}
        </div>
        {!!run.checkpointsCount && run.status!=='completed' && !run.exportReady && <div><h4>保存点</h4><Checkpoints owner={run.id} render={points => points.map(point=><div key={point} class="section-head"><span>{point}</span><FButton size="sm" disabled={locked} onClick={()=>confirm({path:path+'resume',title:'恢复训练？',name:name+' / '+point,values:{checkpoint:point}})}>恢复</FButton></div>)}/></div>}
        {run.status==='completed' && <RunReport run={run} onOpenEvaluations={event=>void followRoute(event,'evaluations',true)}/>}
        <RunDiagnostics run={run}/>
      </div>;
    }
    function tasks(state:Snapshot) {
      const {shown,toolbar,empty}=taskList.view('搜索任务名称或编号');
      return <>
        <div class="section-head page-head"><h2>任务</h2><div class="row">
          <FButton variant="secondary" disabled={loading.value} onClick={reload}>刷新</FButton>
          <FButton variant="primary" disabled={disabled.value} onClick={()=>{editing.value=undefined;creating.value=true;}}>创建任务</FButton>
        </div></div>
        <div class="panel flush record-list">
          {toolbar}
          {shown.length?shown.map(task):empty && <p class="empty">{empty}</p>}
        </div>
        <div class="section-head"><h2>{archived.value?'已归档运行':'运行记录'}</h2>
          <FButton size="sm" variant="secondary" onClick={()=>{archived.value=!archived.value;}}>{archived.value?'返回运行记录':'查看归档'}</FButton>
        </div>
        <div class="panel flush">
          <RunHistory key={String(archived.value)} archived={archived.value} detail={run=>detail(run,state)} expandFirst/>
        </div>
      </>;
    }
    function dialogs(state:Snapshot) {
      const c=confirmation.value;
      const check=checked.value;
      return <>
        {check && <FDialog modelValue title="训练前检查" closeLabel="关闭" onUpdate:modelValue={v=>{if(!v)checked.value=undefined;}}>
          <div class="stack">
            <h3>{check.name}</h3>
            <FAlert tone={check.result.ready?'success':'warning'}>
              {check.result.ready?'训练前检查通过，尚未启动训练。':'请先解决以下问题。'}
              {check.result.issues.length>0 && <ul>{check.result.issues.map((issue,index)=><li key={index}>{issue}</li>)}</ul>}
            </FAlert>
            <dl class="grid-2">
              <div><dt>训练样本</dt><dd>{check.result.counts['training.data']?.toLocaleString('zh-CN')??'未知'}</dd></div>
              <div><dt>验证样本</dt><dd>{check.result.counts['validation.data']?.toLocaleString('zh-CN')??'未知'}</dd></div>
            </dl>
            {check.result.destination && <div><p class="inline-facts"><span>输出目录</span>
              <span class="muted">可用 {storageSize(check.result.freeBytes)}</span></p><code>{check.result.destination}</code></div>}
          </div>
        </FDialog>}
        {creating.value && <CreateTask profile={editing.value} snapshot={state} onSaved={async()=>{
          await reload();
          if(!editing.value)taskList.reset(Math.ceil(((taskList.data.value?.count ?? 0)+1)/(taskList.data.value?.size ?? 1)));
        }} onClose={()=>{creating.value=false;}}/>}
        {logs.value!==undefined && <FDialog modelValue title="运行日志" closeLabel="关闭" onUpdate:modelValue={v=>{if(!v)logs.value=undefined;}}><pre>{logs.value}</pre></FDialog>}
        {c && <FDialog modelValue title={c.title} closeLabel="关闭" dismissible={!pending.value} onUpdate:modelValue={v=>{if(!v&&!pending.value)confirmation.value=undefined;}}
          v-slots={{actions:()=> <><FButton disabled={pending.value} variant="secondary" onClick={()=>{confirmation.value=undefined;}}>取消</FButton>
            <FButton variant={c.remove||c.stop?'danger':'primary'} loading={pending.value} disabled={disabled.value} onClick={()=>execute(c.path,{confirmed:true,...c.values},c.revision)}>
              {pending.value?'处理中…':c.stop?'立即停止':c.remove?'删除':c.export?'重试导出':c.values?'恢复训练':'开始训练'}
            </FButton></>}}>
          <div class="stack"><h3>{c.name}</h3>
          {c.stop && <p>立即退出，保留已有保存点。</p>}
          {c.export && <p>使用已保存的权重重新导出。</p>}
          {c.remove && <p>删除任务配置。已有运行记录、数据集和模型会保留。</p>}
          {c.settings && <Parameters settings={c.settings}/>}
          {dialogError.value && <FAlert tone="danger">{dialogError.value}</FAlert>}</div>
        </FDialog>}
      </>;
    }
    return ()=>{
      const state=snapshot.value;
      const capacity=state?.capacity;
      const warning=capacity && ('error' in capacity ? capacity.error : capacity.warning);
      const themeLabel=dark.value?'切换为浅色主题':'切换为深色主题';
      if(stopped.value)return <main class="stack"><h1>已请求停止训练服务</h1>
        <p>服务将在训练保存或导出完成后退出。本机重新启动后可再次连接。</p>
        <div><FButton onClick={()=>location.reload()}>重新连接</FButton></div>
      </main>;
      return <>
        <a class="skip" href="#main">跳到正文</a>
        <header class="bar"><div class="bar-inner">
          <h1><span aria-hidden="true" class="brand">V</span>Veto Train</h1>
          <FNav class="page-nav" label="训练管理导航" variant="subtle">{(Object.keys(pages) as Page[]).map(key=><a key={key} href={href(key)} aria-current={page.value===key?'page':undefined} onClick={event=>followRoute(event,key)}>{pages[key]}</a>)}</FNav>
          <div class="row bar-links">{state?.backendUrl && <a href={state.backendUrl} target="_blank" rel="noopener">打开 Veto <FIcon name="external-link"/></a>}
          <FButton variant="ghost" size="sm" class="theme-toggle" onClick={toggle} aria-label={themeLabel} title={themeLabel}
            v-slots={{icon:()=> <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor"
              stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true" focusable="false">
              {dark.value ? <><circle cx="12" cy="12" r="4"/><path d="M12 2v2m0 16v2M2 12h2m16 0h2M4.9 4.9l1.4 1.4m11.4 11.4 1.4 1.4m0-14.2-1.4 1.4M6.3 17.7l-1.4 1.4"/></>
                : <path d="M20.4 15.4A8.9 8.9 0 0 1 8.6 3.6a9 9 0 1 0 11.8 11.8Z"/>}
            </svg>}}/></div>
        </div></header>
        <main class="stack" id="main" tabindex={-1} ref={main}>
          {!state && <div class="section-head page-head"><h2>{pageTitles[page.value]}</h2></div>}
          {!state && loading.value && <div class="panel list-loading page-loading">
            <FSpinner size="sm" label={'正在加载' + pages[page.value] + '…'}/>
          </div>}
          {!online.value && (state || !loading.value) && <FAlert tone="danger" v-slots={{actions:()=> <FButton variant="secondary" onClick={reload}>重试</FButton>}}>{state?'刷新失败，正在显示上次的数据。':'无法连接训练服务'}</FAlert>}
          {warning && page.value!=='service' && <FAlert tone="warning" v-slots={{actions:()=> <FLink href={href('service')} onClick={event=>followRoute(event,'service',true)}>查看存储</FLink>}}>{warning}</FAlert>}
          {error.value && <FAlert tone="danger" v-slots={{actions:()=> <FButton variant="ghost" onClick={()=>{error.value='';}}>关闭</FButton>}}>{error.value}</FAlert>}
          {state && page.value==='tasks' && tasks(state)}
          {state && page.value==='models' && <AssetsPage detail={run=>detail(run,state)} snapshot={state} disabled={disabled.value} onRefresh={reload}/>}
          {state && page.value==='datasets' && <DatasetPage snapshot={state} disabled={disabled.value} onRefresh={reload}/>}
          {state && page.value==='evaluations' && <EvaluationPage snapshot={state} disabled={disabled.value} onRefresh={reload}/>}
          {state && page.value==='service' && <ServicePage snapshot={state} disabled={disabled.value} onRefresh={reload} onStopped={()=>{stopped.value=true;}}/>}
          {state && dialogs(state)}
        </main>
      </>;
    };
  }
});
