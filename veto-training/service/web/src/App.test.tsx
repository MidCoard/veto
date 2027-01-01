import { cleanup, fireEvent, render, screen, waitFor, within } from './test-utils';
import { afterEach, beforeEach, expect, test, vi } from 'vitest';
import App from './App';
import {RecordEditor, RecordView} from './SampleRecord';
import { fields } from './api';
import { fixtureState, mockRecords, type FixtureSnapshot } from './recordFixtures';
import { selectionReportResponse } from './selectionReportFixture';
const settings=Object.fromEntries(fields.map(f=>[f.key,f.min===undefined?'local/path':String(f.min || 1)]));settings['prompt.format']='native_tools';settings['learning.rate']='0.0001';settings['lora.dropout']='0.05';
let state:FixtureSnapshot;
async function openSelect(name: string) {
  await waitFor(()=>expect(screen.getByRole('combobox',{name})).toBeEnabled());
  await fireEvent.keyDown(screen.getByRole('combobox',{name}),{key:'ArrowDown'});
}
async function chooseOption(name:string) {
  await fireEvent.click(await screen.findByRole('option',{name}));
  await waitFor(()=>expect(screen.queryByRole('listbox')).not.toBeInTheDocument());
}
const openDataset = async (name: string) => fireEvent.click(await screen.findByRole('button', {name}));

const response=(body:unknown,ok=true)=>Promise.resolve({ok,json:async()=>body} as Response);
const stateResponse=()=>response(fixtureState(state));
type ToolFixture = {signature: string; function: {name: string; description?: string}; count: number};
function toolGroupsResponse(groups: readonly ToolFixture[], revision: number, options: RequestInit) {
  const {mode, q = '', page = 1, selected, exclude = []} = JSON.parse(String(options.body)) as {
    mode?: string; q?: string; page?: number; selected?: string; exclude?: string[];
  };
  const size = 6;
  const query = q.trim().toLowerCase();
  if (mode === 'references') {
    const choices = groups.map(group => group.function.name).filter(name => !exclude.includes(name))
      .map(name => ({label: name, value: name}));
    const matches = choices.filter(choice => choice.label.toLowerCase().includes(query));
    const item = choices.find(choice => choice.value === selected) ?? null;
    return response({items: matches.slice((page - 1) * size, page * size), count: choices.length, total: matches.length,
      page, size, selected: item, selectedPage: item ? 1 : null});
  }
  const matches = groups.filter(group => group.function.name.toLowerCase().includes(query));
  const item = groups.find(group => group.signature === selected) ?? null;
  return response({items: matches.slice((page - 1) * size, page * size), count: groups.length, total: matches.length,
    page, size, selected: item, selectedPage: item ? 1 : null, revision,
    referenceCount: groups.reduce((sum, group) => sum + group.count, 0), activeJob: null});
}
const setOutput=async()=>await fireEvent.input(screen.getByRole('textbox',{name:'输出目录'}),{target:{value:'D:/test-output'}});
beforeEach(()=>{vi.stubGlobal('scrollTo', vi.fn());window.history.replaceState(null,'','/');state={revision:1,csrf:'token',busy:false,stopping:false,backendUrl:'http://localhost:5177',profiles:[{id:'secret',name:'Secret',enabled:true,settings},{id:'core',name:'Core',enabled:false,settings}],runs:[],assets:[],datasets:[{id:'secret-data',name:'Secret samples',format:'native_tools',revision:2},{id:'core-data',name:'Core samples',format:'instruction',revision:3}],templates:[{id:'secret',name:'Secret',settings},{id:'screening',name:'Core 意图识别模型',settings:{...settings,'prompt.format':'instruction','sequence.length':'1024'}}]};mockRecords(()=>state);vi.stubGlobal('fetch',vi.fn(()=>stateResponse()));});
afterEach(()=>{cleanup();vi.restoreAllMocks();vi.unstubAllGlobals();});
const archiveRules = {kind: 'archive', requireCompletion: false};
const accepted = {matched: true, automaticPassed: true, passed: true, unmet: []};

test('selection judge separates incorrect calls from completion', async()=>{
 const good={expected:1,hit:1,calls:1,completed:true,extra:0,invalid:0,rangeErrors:0,checkErrors:0,duplicate:0,...accepted};
 const report={status:'completed',judge:'secret-selection-v1',archiveRules,judgeRevision:0,reportId:'2'.repeat(64),model:'renamed.gguf',modelSha256:'1'.repeat(64),
   datasetSha256:'2'.repeat(64),cases:[good,{...good,hit:0,invalid:1,rangeErrors:1,completed:false,matched:false,automaticPassed:false,passed:false},
     {...good,expected:0,hit:0,calls:0,completed:false}]};
 vi.stubGlobal('fetch',vi.fn((url:string)=>response(url.split('?')[0]==='/api/selection-report'
   ? selectionReportResponse(report,url) : fixtureState(state))));
 render(<App/>);
 await fireEvent.click(await screen.findByRole('link',{name:'评测'}));
 expect(await screen.findByText('renamed.gguf')).toBeVisible();
 expect(window.location.search).toBe('?page=evaluations');
 expect(screen.getByText('66.67%')).toBeVisible();
 expect(screen.getAllByText('50.00%')).toHaveLength(2);
 expect(screen.getByText('#2')).toBeVisible();
 expect(screen.getByText(/超出范围 1/)).toBeVisible();
 expect(screen.queryByRole('button',{name:/整行等价命中/})).toBeNull();
 await fireEvent.click(screen.getByRole('button',{name:'无效结果 1'}));
 await waitFor(()=>{
   expect(screen.getByText('#2')).toBeVisible();
   expect(screen.queryByText('#1')).toBeNull();
 });
 await fireEvent.click(screen.getByRole('button',{name:'未正常结束 2'}));
 expect(await screen.findByText('#3')).toBeVisible();
 expect(screen.getByText('#2')).toBeVisible();
 const line=screen.getByRole('searchbox',{name:'按行号查找'});
 await fireEvent.input(line,{target:{value:'1'}});
 expect(await screen.findByText('#1')).toBeVisible();
 expect(screen.queryByText('#2')).toBeNull();
 await fireEvent.input(line,{target:{value:'4'}});
 expect(await screen.findByText(/请输入 1 至 3/)).toBeVisible();
});

test('selection report refresh distinguishes missing, invalid and undefined rates', async()=>{
 window.history.replaceState(null,'','/?page=evaluations');
 let status:'missing'|'invalid'|'completed'='missing';
 vi.stubGlobal('fetch',vi.fn((url:string)=>response(url.split('?')[0]==='/api/selection-report'?
   selectionReportResponse({status,model:'demo.gguf',reportId:'3'.repeat(64),archiveRules,judgeRevision:0,modelSha256:'1'.repeat(64),datasetSha256:'2'.repeat(64),cases:[
     {expected:0,calls:0,hit:0,extra:0,invalid:0,duplicate:0,rangeErrors:0,checkErrors:0,completed:true,...accepted}]},url):
   fixtureState(state))));
 render(<App/>);
 expect(await screen.findByText(/还没有评测报告/)).toBeVisible();
 status='invalid';
 await fireEvent.click(screen.getByRole('button',{name:'刷新报告'}));
 expect(await screen.findByText(/报告格式有误/)).toBeVisible();
 status='completed';
 await fireEvent.click(screen.getByRole('button',{name:'刷新报告'}));
 expect(await screen.findByText('100.00%')).toBeVisible();
 expect(screen.getAllByText('—')).toHaveLength(2);
});

test('a real capacity warning does not lock reports or unrelated controls', async()=>{
 const warning='当前占用与预留合计已达训练服务上限。';
 state.capacity={usedBytes:24000000,limitBytes:25000000,datasetBytes:23000000,stateBytes:1000000,reportBytes:0,stateLimitBytes:32000000,modelLimitBytes:2000000000,headroomBytes:8000000,warning};
 state.runs=[{id:'past',profile:'secret',status:'completed',updated:'',output:'',checkpoints:[],progress:{completed_step:10}}];
 render(<App/>);
 expect(await screen.findByText(warning)).toBeVisible();
 expect(screen.getByRole('link',{name:'查看存储'})).toHaveAttribute('href','/?page=service');
 expect(screen.getByRole('button',{name:'创建任务'})).toBeEnabled();
 expect(await screen.findByRole('button',{name:'归档记录'})).toBeEnabled();
 expect(await screen.findByRole('button',{name:'查看日志'})).toBeEnabled();
 expect(screen.getByRole('button',{name:'刷新'})).toBeEnabled();
 expect(await screen.findByText('训练报告')).toBeVisible();
 await fireEvent.click(screen.getByRole('link',{name:'查看存储'}));
 expect(await screen.findByRole('heading',{name:'服务与存储'})).toBeVisible();
 expect(screen.getAllByText(warning)).toHaveLength(1);
});

test('validation advances its sample counter without advancing optimizer progress', async()=>{
 state.busy=true;
 state.runs=[{id:'validation',name:'Validation task',profile:'secret',status:'running',updated:'',output:'',checkpoints:[],progress:{current_step:8,completed_step:8,max_steps:80,validation_completed:2,validation_total:4,validation_optimizer_step:8}}];
 render(<App/>);
 expect(await screen.findByRole('progressbar',{name:'验证进度'})).toHaveAttribute('value','2');
 expect(screen.getByText('验证样本 2 / 4 条')).toBeVisible();
 expect(screen.getByRole('progressbar',{name:'训练进度'})).toHaveAttribute('value','8');
});

test('retained validation counts do not show as an active next optimizer step', async()=>{
 state.busy=true;
 state.runs=[{id:'validation',name:'Validation task',profile:'secret',status:'running',updated:'',output:'',checkpoints:[],progress:{current_step:9,completed_step:8,max_steps:80,validation_completed:4,validation_total:4,validation_optimizer_step:8}}];
 render(<App/>);
 await screen.findByRole('heading',{name:'Validation task'});
 expect(screen.queryByRole('progressbar',{name:'验证进度'})).not.toBeInTheDocument();
 expect(screen.getByRole('progressbar',{name:'训练进度'})).toHaveAttribute('value','8');
});
test('shows configured tasks without obsolete notices',async()=>{render(<App/>);await screen.findByText('Secret');expect(screen.queryByText('Core')).not.toBeInTheDocument();expect(screen.queryByText('本机管理')).not.toBeInTheDocument();expect(screen.getByRole('button',{name:'删除'})).toBeEnabled();});
test('native parameter disclosure retains its icon and open state on refresh', async () => {
 render(<App/>);
 const summary = await screen.findByText('数据与参数', {selector:'summary'});
 const details = summary.closest('details');
 const icon = summary.querySelector('svg');
 expect(details).not.toHaveAttribute('open');
 expect(icon).toHaveAttribute('aria-hidden', 'true');
 await fireEvent.click(summary);
 expect(details).toHaveAttribute('open');
 await fireEvent.click(screen.getByRole('button', {name:'刷新'}));
 await waitFor(() => expect(screen.getByRole('button', {name:'刷新'})).toBeEnabled());
 expect(summary.closest('details')).toBe(details);
 expect(summary.querySelector('svg')).toBe(icon);
 expect(details).toHaveAttribute('open');
 await fireEvent.click(summary);
 expect(details).not.toHaveAttribute('open');
});
test('live preparation and training progress rerender when revision does not change',async()=>{
 state.runs=[{id:'run',name:'Secret run',profile:'secret',status:'running',updated:'2026-11-09T00:00:00Z',message:'准备中',output:'D:/output',progress:{prepare_step:5,prepare_total:10},checkpoints:[]}];
 render(<App/>);expect(await screen.findByText('5 / 10 条')).toBeVisible();
 expect(screen.getByRole('progressbar',{name:'数据准备进度'})).toHaveAttribute('value','5');
 state={...state,runs:[{...state.runs[0],status:'running',progress:{current_step:1,completed_step:0,max_steps:10,epoch:1,effective_batch:8,loss:1}}]};
 await fireEvent.click(screen.getByRole('button',{name:'刷新'}));
 expect(await screen.findByText('0 / 10 步')).toBeVisible();
 expect(screen.getByText('第 1 轮')).toBeVisible();
 expect(screen.getByText('有效批大小 8')).toBeVisible();
 state={...state,runs:[{...state.runs[0],progress:{completed_step:2,max_steps:10,epoch:1.2,effective_batch:8,loss:0.9}}]};
 await fireEvent.click(screen.getByRole('button',{name:'刷新'}));
 expect(await screen.findByText('2 / 10 步')).toBeVisible();
});

test('completed export shows the selected checkpoint and independent evaluation status',async()=>{
 state.runs=[{id:'run',name:'Secret run',profile:'secret',status:'exporting',updated:'2026-11-09T00:00:00Z',message:'导出中',output:'D:/output',progress:{completed_step:4,max_steps:4,epoch:1,effective_batch:1,export_step:5,export_total:10},checkpoints:[]}];
 render(<App/>);expect(await screen.findByText('5 / 10 张量')).toBeVisible();expect(screen.getByText('正在合并与导出模型')).toBeVisible();
 state={...state,runs:[{...state.runs[0],status:'completed',trainingReport:{
   bestCheckpoint:'checkpoint-2',earlyStopped:true,
   validations:[{step:2,epoch:1,loss:.179041},{step:4,epoch:2,loss:.274998}],
 }}]};
 await fireEvent.click(screen.getByRole('button',{name:'刷新'}));
 expect(await screen.findByText('训练报告')).toBeVisible();
 expect(screen.getByText('checkpoint-2')).toBeVisible();
 expect(await screen.findByRole('row',{name:/1 2 0.179 选中导出/})).toBeVisible();
 expect(screen.getByText('本次运行没有可用的独立评估报告。')).toBeVisible();
 expect(screen.queryByText('100%')).not.toBeInTheDocument();
});

test('cancel start never sends a mutation',async()=>{render(<App/>);await screen.findByText('Secret');await fireEvent.click(screen.getByRole('button',{name:'开始训练'}));const dialog=screen.getByRole('dialog');expect(within(dialog).getByText('Secret')).toBeVisible();await fireEvent.click(within(dialog).getByRole('button',{name:'取消'}));expect(vi.mocked(fetch).mock.calls.every(([,options])=>!options?.method)).toBe(true);});
test('confirmed removal calls the task endpoint and refreshes',async()=>{vi.mocked(fetch).mockImplementation((_,options)=>{if(options?.method==='POST'){state={...state,revision:2,profiles:[]};return response({accepted:true});}return stateResponse();});render(<App/>);await screen.findByText('Secret');await fireEvent.click(screen.getByRole('button',{name:'删除'}));await fireEvent.click(within(screen.getByRole('dialog')).getByRole('button',{name:'删除'}));await screen.findByText('暂无任务');const call=vi.mocked(fetch).mock.calls.find(([,options])=>options?.method==='POST');expect(call?.[0]).toBe('/api/profiles/secret/remove');expect(JSON.parse(call?.[1]?.body as string)).toMatchObject({revision:1,confirmed:true});});
test('empty name is validated without posting or losing form input',async()=>{render(<App/>);await screen.findByText('Secret');await fireEvent.click(screen.getByRole('button',{name:'创建任务'}));await fireEvent.click(screen.getByRole('button',{name:'保存任务'}));expect(await screen.findByText('请输入任务名称')).toBeVisible();expect(vi.mocked(fetch).mock.calls.every(([,options])=>!options?.method)).toBe(true);});
test('failed operation stays in the confirmation dialog',async()=>{vi.mocked(fetch).mockImplementation((_,options)=>options?.method==='POST'?response({error:'状态已变化'},false):stateResponse());render(<App/>);await screen.findByText('Secret');await fireEvent.click(screen.getByRole('button',{name:'删除'}));await fireEvent.click(within(screen.getByRole('dialog')).getByRole('button',{name:'删除'}));expect(await screen.findByText('状态已变化')).toBeVisible();expect(screen.getByRole('dialog')).toBeVisible();});

test('a non-JSON action failure keeps the confirmation open and reports an operation error',async()=>{
 vi.mocked(fetch).mockImplementation((_,options)=>options?.method==='POST'
   ? Promise.resolve(new Response('<html>Bad gateway</html>', {status:502}))
   : stateResponse());
 render(<App/>);await fireEvent.click(await screen.findByRole('button',{name:'删除'}));
 await fireEvent.click(within(screen.getByRole('dialog')).getByRole('button',{name:'删除'}));
 expect(await screen.findByText('操作失败')).toBeVisible();
 expect(screen.getByRole('dialog')).toBeVisible();
});

test('create saves a recipe without starting training',async()=>{vi.mocked(fetch).mockImplementation((_,options)=>{if(options?.method==='POST'){const body=JSON.parse(options.body as string);state={...state,revision:2,profiles:[...state.profiles,{id:'custom-new',name:body.name,enabled:true,settings:body.settings}]};return response({accepted:true});}return stateResponse();});render(<App/>);await screen.findByText('Secret');await fireEvent.click(screen.getByRole('button',{name:'创建任务'}));await fireEvent.input(screen.getByRole('textbox',{name:'任务名称'}),{target:{value:'New task'}});await setOutput();await fireEvent.click(screen.getByRole('button',{name:'保存任务'}));await screen.findByText('New task');expect(vi.mocked(fetch).mock.calls.filter(([,options])=>options?.method==='POST').map(([url])=>url)).toEqual(['/api/profiles/create']);});

test('Add Model registers existing local content through the shared source dialog',async()=>{window.history.replaceState(null,'','/?page=models');vi.mocked(fetch).mockImplementation((_,options)=>options?.method==='POST'?response({accepted:true}):stateResponse());render(<App/>);await fireEvent.click(await screen.findByRole('button',{name:'添加模型'}));await fireEvent.keyDown(screen.getByRole('combobox',{name:'来源'}),{key:'ArrowDown'});await chooseOption('本地已有模型');await fireEvent.input(screen.getByRole('textbox',{name:'名称'}),{target:{value:'Base'}});await fireEvent.input(screen.getByRole('textbox',{name:'模型目录或 GGUF 文件'}),{target:{value:'D:/models/base'}});await fireEvent.click(screen.getByRole('button',{name:'登记模型'}));await waitFor(()=>expect(screen.queryByRole('dialog')).not.toBeInTheDocument());expect(vi.mocked(fetch).mock.calls.filter(([,options])=>options?.method==='POST').map(([url])=>url)).toEqual(['/api/assets/create']);});

test('Core template changes the recipe and saves without training',async()=>{vi.mocked(fetch).mockImplementation((_,options)=>options?.method==='POST'?response({accepted:true}):stateResponse());render(<App/>);await screen.findByText('Secret');await fireEvent.click(screen.getByRole('button',{name:'创建任务'}));await openSelect('训练模板');await chooseOption('Core 意图识别模型');expect(screen.getByRole('textbox',{name:'任务名称'})).toHaveValue('Core 意图识别模型');await setOutput();await fireEvent.click(screen.getByRole('button',{name:'保存任务'}));await waitFor(()=>expect(screen.queryByRole('dialog')).not.toBeInTheDocument());const posts=vi.mocked(fetch).mock.calls.filter(([,options])=>options?.method==='POST');expect(posts).toHaveLength(1);expect(JSON.parse(posts[0][1]?.body as string)).toMatchObject({template:'screening',settings:{'prompt.format':'instruction','sequence.length':'1024'}});});

test('all task types show counts before a configuration check', async () => {
 state.profiles[0].counts = {'training.data':10000, 'validation.data':899};
 state.profiles.push({id:'screening', name:'Core task', enabled:true, settings, counts:{'training.data':960, 'validation.data':480}});
 render(<App/>);
 for (const [value,label] of [['10,000 条','训练集'],['899 条','验证集'],['960 条','训练集'],['480 条','验证集']]) {
   const total = await screen.findByText(value);
   expect(total).toBeVisible();
   expect(total.previousElementSibling).toHaveTextContent(label);
 }
 expect(screen.queryByText('配置检查通过')).not.toBeInTheDocument();
});


test('a dataset name never replaces a local source filename after creation',async()=>{
 window.history.replaceState(null,'','/?page=datasets');
 vi.mocked(fetch).mockImplementation((url,options)=>{
  if(options?.method!=='POST') return stateResponse();
  if(String(url).endsWith('/create')){
   state.datasets=[{id:'fresh',name:'New samples',format:'instruction',revision:0}];
   return response({id:'fresh'});
  }
  if(String(url).endsWith('/browse')) return response({rows:[],total:0,counts:{train:0,validation:0,test:0},revision:0});
  return response({accepted:true});
 });
 render(<App/>);
 await fireEvent.click(await screen.findByRole('button',{name:'新建数据集'}));
 await fireEvent.input(screen.getByRole('textbox',{name:'名称'}),{target:{value:'New samples'}});
 await fireEvent.click(screen.getByRole('button',{name:'保存'}));
 await screen.findByRole('heading',{name:'New samples'});
 for(const path of ['D:/data/train.jsonl','E:/other/examples.jsonl']){
  await waitFor(()=>expect(screen.getByRole('button',{name:'导入 JSONL'})).toBeEnabled());
  await fireEvent.click(screen.getByRole('button',{name:'导入 JSONL'}));
  const input=screen.getByRole('combobox',{name:'JSONL 文件路径'});
  await fireEvent.input(input,{target:{value:path}});
  await fireEvent.keyDown(input,{key:'Escape'});
  await fireEvent.click(screen.getByRole('button',{name:'导入'}));
  await waitFor(()=>expect(screen.queryByRole('dialog')).not.toBeInTheDocument());
  const call=vi.mocked(fetch).mock.calls.filter(([url])=>String(url)==='/api/datasets/fresh/import').at(-1);
  expect(JSON.parse(call?.[1]?.body as string)).toEqual({revision:1,datasetRevision:0,path,split:'train'});
 }
});

test('manual dataset creates a sample only after save',async()=>{
 window.history.replaceState(null,'','/?page=datasets');
 state.datasets=[{id:'core',name:'Core samples',format:'instruction',revision:0}];
 vi.mocked(fetch).mockImplementation((url,options)=>options?.method==='POST'?response(String(url).endsWith('/browse')?{rows:[],total:0,counts:{train:0,validation:0,test:0},revision:0}:{accepted:true}):stateResponse());
 render(<App/>);await screen.findByRole('button',{name:'新建数据集'});
 await openDataset('Core samples');
 await waitFor(()=>expect(screen.getByRole('button',{name:'新增样本'})).toBeEnabled());
 await fireEvent.click(screen.getByRole('button',{name:'新增样本'}));
 await fireEvent.input(screen.getByRole('textbox',{name:'指令'}),{target:{value:'manual'}});
 await fireEvent.input(screen.getByRole('textbox',{name:'回答'}),{target:{value:'safe'}});
 expect(vi.mocked(fetch).mock.calls.some(([url])=>String(url).endsWith('/save'))).toBe(false);
 await fireEvent.click(within(screen.getByRole('dialog')).getByRole('button',{name:'保存'}));
 await waitFor(()=>expect(screen.queryByRole('dialog')).not.toBeInTheDocument());
 const call=vi.mocked(fetch).mock.calls.find(([url])=>String(url).endsWith('/save'));
 expect(JSON.parse(call?.[1]?.body as string)).toMatchObject({datasetRevision:0,split:'train',record:{instruction:'manual',output:'safe'}});
});

test('start validates automatically and keeps failure in the dialog',async()=>{vi.mocked(fetch).mockImplementation((_,options)=>options?.method==='POST'?response({error:'模型缺少权重文件'},false):stateResponse());render(<App/>);await screen.findByText('Secret');expect(screen.queryByRole('button',{name:'检查配置'})).not.toBeInTheDocument();await fireEvent.click(screen.getByRole('button',{name:'开始训练'}));await fireEvent.click(within(screen.getByRole('dialog')).getByRole('button',{name:'开始训练'}));expect(await screen.findByText('模型缺少权重文件')).toBeVisible();});
test('Add Model submits a Hugging Face source through the same dialog',async()=>{window.history.replaceState(null,'','/?page=models');vi.mocked(fetch).mockImplementation((_,options)=>options?.method==='POST'?response({accepted:true}):stateResponse());render(<App/>);await fireEvent.click(await screen.findByRole('button',{name:'添加模型'}));expect(screen.getByRole('combobox',{name:'来源'})).toHaveTextContent('Hugging Face');await fireEvent.input(screen.getByRole('textbox',{name:'模型仓库'}),{target:{value:'org/model'}});await fireEvent.click(screen.getByRole('button',{name:'下载模型'}));await waitFor(()=>expect(screen.queryByRole('dialog')).not.toBeInTheDocument());const call=vi.mocked(fetch).mock.calls.find(([url])=>String(url)==='/api/downloads/create');expect(JSON.parse(call?.[1]?.body as string)).toMatchObject({repo:'org/model',revisionName:'main'});});

test('failed export retries without showing an empty checkpoint section or internal run id',async()=>{
 state.runs=[{id:'internal-run-id',name:'Export task',profile:'secret',status:'failed',updated:new Date().toISOString(),output:'D:/output',progress:{},checkpoints:[],exportReady:true}];
 vi.mocked(fetch).mockImplementation((_,options)=>options?.method==='POST'?response({accepted:true}):stateResponse());
 render(<App/>);await fireEvent.click(await screen.findByRole('button',{name:'重试导出'}));
 const dialog=screen.getByRole('dialog');expect(within(dialog).getByText('Export task')).toBeVisible();expect(within(dialog).queryByText(/internal-run-id/)).not.toBeInTheDocument();
 await fireEvent.click(within(dialog).getByRole('button',{name:'重试导出'}));
 await waitFor(()=>expect(screen.queryByRole('dialog')).not.toBeInTheDocument());
 const call=vi.mocked(fetch).mock.calls.find(([url])=>String(url)==='/api/runs/internal-run-id/export');
 expect(JSON.parse(call?.[1]?.body as string)).toMatchObject({confirmed:true});
 expect(screen.queryByText('暂无保存点')).not.toBeInTheDocument();
});

test('create selects a registered model by name instead of entering its directory',async()=>{
 state.assets=[{id:'tiny',kind:'model',name:'Tiny model',path:'D:/models/tiny',format:'huggingface',available:true,trainable:true,bytes:null,tasks:[],runs:[]},{id:'gguf',kind:'model',name:'Inference only',path:'D:/models/output.gguf',format:'gguf',available:true,trainable:false,bytes:10,tasks:[],runs:[]}];
 vi.mocked(fetch).mockImplementation((_,options)=>options?.method==='POST'?response({accepted:true}):stateResponse());
 render(<App/>);await fireEvent.click(await screen.findByRole('button',{name:'创建任务'}));
 expect(screen.queryByRole('textbox',{name:'模型目录'})).not.toBeInTheDocument();
 await fireEvent.input(screen.getByRole('textbox',{name:'任务名称'}),{target:{value:'Registered model task'}});
 await openSelect('训练模型');
 await chooseOption('Tiny model');
 expect(screen.queryByRole('option',{name:'Inference only'})).not.toBeInTheDocument();
 await setOutput();
 await fireEvent.click(screen.getByRole('button',{name:'保存任务'}));
 await waitFor(()=>expect(screen.queryByRole('dialog')).not.toBeInTheDocument());
 const call=vi.mocked(fetch).mock.calls.find(([url])=>String(url)==='/api/profiles/create');
 expect(JSON.parse(call?.[1]?.body as string).settings['base.model']).toBe('D:/models/tiny');
});

test('changing templates preserves a user-entered task name',async()=>{
 render(<App/>);await fireEvent.click(await screen.findByRole('button',{name:'创建任务'}));
 await fireEvent.input(screen.getByRole('textbox',{name:'任务名称'}),{target:{value:'My own task'}});
 await openSelect('训练模板');
 await chooseOption('Core 意图识别模型');
 expect(screen.getByRole('textbox',{name:'任务名称'})).toHaveValue('My own task');
});

test('editing restores the managed dataset that owns the frozen snapshots',async()=>{
 state.datasets=[{id:'managed',name:'Managed samples',format:'instruction',revision:4}];
 state.profiles[0].datasetId='managed';
 state.profiles[0].settings={...settings,'training.data':'D:/work/training-datasets/managed/exports/4-abcd/train.jsonl','validation.data':'D:/work/training-datasets/managed/exports/4-abcd/validation.jsonl'};
 render(<App/>);await fireEvent.click(await screen.findByRole('button',{name:'编辑'}));
 const dialog=screen.getByRole('dialog');
 await waitFor(()=>expect(within(dialog).getByRole('combobox',{name:'训练数据集'})).toHaveTextContent('Managed samples'));
 expect(within(dialog).queryByRole('textbox',{name:'训练集（JSONL）'})).not.toBeInTheDocument();
 expect(within(dialog).queryByRole('textbox',{name:'验证集（JSONL）'})).not.toBeInTheDocument();
});

test('new tasks default to a compatible managed dataset and hide redundant paths and format',async()=>{
 state.datasets=[{id:'secret-data',name:'Secret samples',format:'native_tools',revision:2},{id:'core-data',name:'Core samples',format:'instruction',revision:3}];
 render(<App/>);await fireEvent.click(await screen.findByRole('button',{name:'创建任务'}));
 await waitFor(()=>expect(screen.getByRole('combobox',{name:'训练数据集'})).toHaveTextContent('Secret samples'));
 expect(screen.queryByRole('textbox',{name:'训练集（JSONL）'})).not.toBeInTheDocument();
 expect(screen.queryByRole('combobox',{name:'数据格式'})).not.toBeInTheDocument();
 await openSelect('训练模板');await chooseOption('Core 意图识别模型');
 await waitFor(()=>expect(screen.getByRole('combobox',{name:'训练数据集'})).toHaveTextContent('Core samples'));
 await openSelect('训练数据集');
 expect(screen.queryByRole('option',{name:'使用 JSONL 文件'})).not.toBeInTheDocument();
 expect(screen.queryByRole('combobox',{name:'训练集（JSONL）'})).not.toBeInTheDocument();
 expect(screen.queryByRole('combobox',{name:'验证集（JSONL）'})).not.toBeInTheDocument();
});

test('explicit snapshot refresh uses the managed dataset format and revision',async()=>{
 state.datasets=[{id:'managed',name:'Managed samples',format:'instruction',revision:4}];
 state.profiles[0].datasetId='managed';
 state.profiles[0].settings={...settings,'prompt.format':'native_tools','training.data':'D:/work/training-datasets/managed/exports/4-abcd/train.jsonl','validation.data':'D:/work/training-datasets/managed/exports/4-abcd/validation.jsonl'};
 vi.mocked(fetch).mockImplementation((_,options)=>options?.method==='POST'?response({accepted:true}):stateResponse());
 render(<App/>);await fireEvent.click(await screen.findByRole('button',{name:'编辑'}));
 expect(screen.queryByRole('combobox',{name:'数据格式'})).not.toBeInTheDocument();
 await fireEvent.click(await screen.findByRole('button',{name:'使用当前版本'}));
 await fireEvent.click(screen.getByRole('button',{name:'保存任务'}));
 await waitFor(()=>expect(screen.queryByRole('dialog')).not.toBeInTheDocument());
 const call=vi.mocked(fetch).mock.calls.find(([url])=>String(url)==='/api/profiles/secret/update');
 expect(JSON.parse(call?.[1]?.body as string)).toMatchObject({dataset:'managed',datasetRevision:4,settings:{'prompt.format':'instruction'}});
});

test('unchanged task data stays frozen even when the managed source has a newer revision',async()=>{
 const trainingPath='D:/work/training-datasets/old-name/exports/4-abcd/train.jsonl';
 state.datasets=[{id:'managed',name:'Renamed samples',format:'native_tools',revision:7}];
 state.profiles[0].datasetId='managed';
 state.profiles[0].settings={...settings,'training.data':trainingPath};
 vi.mocked(fetch).mockImplementation((_,options)=>options?.method==='POST'?response({accepted:true}):stateResponse());
 render(<App/>);await fireEvent.click(await screen.findByRole('button',{name:'编辑'}));
 await waitFor(()=>expect(screen.getByRole('combobox',{name:'训练数据集'})).toHaveTextContent('Renamed samples'));
 await fireEvent.click(screen.getByRole('button',{name:'保存任务'}));
 await waitFor(()=>expect(screen.queryByRole('dialog')).not.toBeInTheDocument());
 const call=vi.mocked(fetch).mock.calls.find(([url])=>String(url)==='/api/profiles/secret/update');
 const body=JSON.parse(call?.[1]?.body as string);
 expect(body).not.toHaveProperty('dataset');
 expect(body.settings['training.data']).toBe(trainingPath);
});

test('new task requires a choice when multiple datasets have the same format',async()=>{
 state.datasets?.push({id:'other',name:'Another tool dataset',format:'native_tools',revision:1});
 render(<App/>);await fireEvent.click(await screen.findByRole('button',{name:'创建任务'}));
 expect(screen.getByRole('combobox',{name:'训练数据集'})).toHaveTextContent('请选择数据集');
});

test('tasks require Dataset management and offer no JSONL source fallback',async()=>{
 state.datasets=[];
 render(<App/>);await fireEvent.click(await screen.findByRole('button',{name:'创建任务'}));
 await fireEvent.input(screen.getByRole('textbox',{name:'任务名称'}),{target:{value:'Needs dataset'}});
 await fireEvent.click(screen.getByRole('button',{name:'保存任务'}));
 expect(await screen.findByText('请选择数据集',{selector:'small'})).toBeVisible();
 expect(screen.queryByText('使用 JSONL 文件')).not.toBeInTheDocument();
 expect(screen.queryByRole('combobox',{name:'训练集（JSONL）'})).not.toBeInTheDocument();
 expect(vi.mocked(fetch).mock.calls.every(([,options])=>!options?.method)).toBe(true);
});

test('removing the last file on a dataset page returns to the last populated page',async()=>{
 window.history.replaceState(null,'','/?page=datasets');
 state.datasets=[{id:'core',name:'Core samples',format:'instruction',revision:1}];
 let total=21;
 const rows=Array.from({length:21},(_,index)=>({id:`file-${index+1}`,name:`records-${index+1}.jsonl`,split:'train',enabled:true,records:1}));
 vi.mocked(fetch).mockImplementation((url,options)=>{
   if(String(url).endsWith('/browse')) {
     const {page}=JSON.parse(options?.body as string);
     return response({rows:rows.slice(page*20,Math.min(total,(page+1)*20)),total,counts:{train:total,validation:0,test:0},disabled:0,revision:1});
   }
   if(String(url).endsWith('/delete')) {
     total=20;
     return response({accepted:true});
   }
   return stateResponse();
 });
 render(<App/>);await openDataset('Core samples');
 await fireEvent.click(await screen.findByRole('button',{name:'下一页'}));
 const row=await screen.findByRole('row',{name:/records-21\.jsonl/});
 await fireEvent.click(within(row).getByRole('button',{name:'删除'}));
 await fireEvent.click(within(screen.getByRole('dialog')).getByRole('button',{name:'永久删除'}));
 expect(await screen.findByRole('row',{name:/records-20\.jsonl/})).toBeVisible();
 expect(screen.queryByRole('button',{name:'下一页'})).not.toBeInTheDocument();
});

test('dataset records navigate, edit and retain file-level enable/disable',async()=>{
 window.history.replaceState(null,'','/?page=datasets');
 state.datasets=[{id:'core',name:'Core samples',format:'instruction',revision:1}];
 vi.mocked(fetch).mockImplementation((url,options)=>{
  if(options?.method!=='POST')return stateResponse();
  if(String(url).endsWith('/browse'))return response({rows:[{id:'file',name:'input.jsonl',split:'train',enabled:true,records:12}],total:1,counts:{train:12,validation:0,test:0},disabled:0,revision:1});
  if(String(url).endsWith('/record')){const index=JSON.parse(options.body as string).index;return response({name:'input.jsonl',index,total:12,record:{instruction:index?'second':'hello',output:'safe'}});}
  return response({accepted:true});
 });
 render(<App/>);await openDataset('Core samples');
 expect(await screen.findByText('input.jsonl')).toBeVisible();
 expect(screen.queryByRole('button',{name:'生成训练快照'})).not.toBeInTheDocument();
 expect(screen.queryByRole('button',{name:'回收站'})).not.toBeInTheDocument();
 await fireEvent.click(screen.getByRole('button',{name:'样本'}));
 expect(await screen.findByRole('spinbutton',{name:'样本序号'})).toHaveValue(1);expect(screen.getByText('hello')).toBeVisible();expect(screen.queryByRole('button',{name:'跳转'})).not.toBeInTheDocument();
 await fireEvent.click(screen.getByRole('button',{name:'下一条'}));
 await waitFor(()=>expect(screen.getByRole('spinbutton',{name:'样本序号'})).toHaveValue(2));expect(screen.getByText('second')).toBeVisible();
 await fireEvent.input(screen.getByRole('spinbutton',{name:'样本序号'}),{target:{value:'12'}});
 await fireEvent.keyDown(screen.getByRole('spinbutton',{name:'样本序号'}),{key:'Enter'});
 await waitFor(()=>expect(screen.getByRole('spinbutton',{name:'样本序号'})).toHaveValue(12));expect(screen.getByRole('button',{name:'下一条'})).toBeDisabled();
 await waitFor(()=>expect(screen.getByRole('button',{name:'编辑'})).toBeEnabled());
 await fireEvent.click(screen.getByRole('button',{name:'编辑'}));
 await fireEvent.input(screen.getByRole('textbox',{name:'指令'}),{target:{value:'edited'}});
 await fireEvent.click(screen.getByRole('button',{name:'保存'}));
 await waitFor(()=>{const call=vi.mocked(fetch).mock.calls.find(([url])=>String(url).endsWith('/update_record'));expect(call).toBeDefined();expect(JSON.parse(call?.[1]?.body as string)).toMatchObject({sample:'file',index:11,record:{instruction:'edited',output:'safe'}});});
 expect(await screen.findByText('已保存到 input.jsonl')).toBeVisible();expect(screen.getByRole('dialog',{name:'样本'})).toBeVisible();expect(screen.getByRole('spinbutton',{name:'样本序号'})).toHaveValue(12);
 await waitFor(()=>expect(screen.getByRole('button',{name:'关闭'})).toBeEnabled());
 await fireEvent.click(screen.getByRole('button',{name:'关闭'}));
 await waitFor(()=>expect(screen.getByRole('button',{name:'停用'})).toBeEnabled());
 await fireEvent.click(screen.getByRole('button',{name:'停用'}));
 await waitFor(()=>{const call=vi.mocked(fetch).mock.calls.find(([url])=>String(url).endsWith('/toggle'));expect(call).toBeDefined();expect(JSON.parse(call?.[1]?.body as string)).toMatchObject({sample:'file',enabled:false});});
});

test('bound tasks warn but do not block permanent model removal',async()=>{
 window.history.replaceState(null,'','/?page=models');
 state.assets=[{id:'bound',kind:'model',name:'Bound model',path:'D:/models/bound',format:'huggingface',available:true,trainable:true,bytes:null,tasks:['Bound task'],runs:[]}];
 vi.mocked(fetch).mockImplementation((_,options)=>options?.method==='POST'?response({accepted:true}):stateResponse());
 render(<App/>);await fireEvent.click(await screen.findByRole('button',{name:'移除模型'}));
 const dialog=screen.getByRole('dialog');expect(await within(dialog).findByText(/Bound task/)).toBeVisible();
 await fireEvent.click(within(dialog).getByRole('button',{name:'永久移除模型'}));
 await waitFor(()=>expect(screen.queryByRole('dialog')).not.toBeInTheDocument());
 const call=vi.mocked(fetch).mock.calls.find(([url])=>String(url)==='/api/assets/bound/remove');
 expect(JSON.parse(call?.[1]?.body as string)).toMatchObject({confirmed:true});
});

test('native tool arguments use syntax preview and structured JSON editing',async()=>{
 window.history.replaceState(null,'','/?page=datasets');
 state.datasets=[{id:'secret',name:'Tool samples',format:'native_tools',revision:1}];
 const record={messages:[{role:'assistant',content:'### Working\n\n**done**',tool_calls:[{id:'call',type:'function',function:{name:'view_file',arguments:{path:'README.md'}}}]}],tool_refs:['view_file']};
 vi.mocked(fetch).mockImplementation((url,options)=>{
  if(options?.method!=='POST')return stateResponse();
  if(String(url).endsWith('/browse'))return response({rows:[{id:'file',name:'tools.jsonl',split:'train',enabled:true,records:1}],total:1,counts:{train:1,validation:0,test:0},disabled:0,revision:1});
  if(String(url).endsWith('/record'))return response({name:'tools.jsonl',index:0,total:1,record});
  if(String(url).endsWith('/tool_groups'))return toolGroupsResponse([
    {signature:'view',function:{name:'view_file'},count:1},{signature:'import',function:{name:'import_credential'},count:0},
  ],1,options);
  return response({accepted:true});
 });
 render(<App/>);await openDataset('Tool samples');
 await fireEvent.click(await screen.findByRole('button',{name:'样本'}));
 expect((await screen.findAllByLabelText('JSON 语法预览'))[0]).toHaveTextContent('README.md');expect(screen.getByText('工具引用')).toBeVisible();
 await waitFor(()=>expect(screen.getByRole('button',{name:'编辑'})).toBeEnabled());
 await fireEvent.click(screen.getByRole('button',{name:'编辑'}));
 await fireEvent.click(screen.getByRole('button',{name:'返回'}));expect(screen.getByRole('dialog',{name:'样本'})).toBeVisible();
 await waitFor(()=>expect(screen.getByRole('button',{name:'编辑'})).toBeEnabled());
 await fireEvent.click(screen.getByRole('button',{name:'编辑'}));
 const argument=screen.getByRole('textbox',{name:'工具参数（JSON 对象）'});
 await fireEvent.input(argument,{target:{value:'{'}});expect(screen.getByRole('button',{name:'保存'})).toBeDisabled();
 await fireEvent.input(argument,{target:{value:'{"path":"DESIGN.md"}'}});expect(screen.getByRole('button',{name:'保存'})).toBeEnabled();
 await fireEvent.click(screen.getByRole('button',{name:'返回'}));
 await fireEvent.click(screen.getByRole('button',{name:'放弃并返回查看'}));expect(screen.getByRole('dialog',{name:'样本'})).toBeVisible();
 await waitFor(()=>expect(screen.getByRole('button',{name:'编辑'})).toBeEnabled());
 await fireEvent.click(screen.getByRole('button',{name:'编辑'}));
 await fireEvent.input(screen.getByRole('textbox',{name:'工具参数（JSON 对象）'}),{target:{value:'{"path":"DESIGN.md"}'}});
 await openSelect('添加工具引用');await chooseOption('import_credential');
 await fireEvent.click(screen.getByRole('button',{name:'添加工具调用'}));
 const callNames=screen.getAllByRole('textbox',{name:'工具调用名称'});await fireEvent.input(callNames[1],{target:{value:'import_credential'}});
 await fireEvent.click(screen.getByRole('button',{name:'保存'}));
 await waitFor(()=>{const call=vi.mocked(fetch).mock.calls.find(([url])=>String(url).endsWith('/update_record'));const body=JSON.parse(call?.[1]?.body as string);expect(body.record.messages[0].tool_calls).toHaveLength(2);expect(body.record.tool_refs).toEqual(['view_file','import_credential']);expect(body.record.tools).toBeUndefined();expect(body.record.messages[0].tool_calls[0].function.arguments).toEqual({path:'DESIGN.md'});});
},90000);

test('removing the last call omits tool_calls and keeps empty assistant content',async()=>{
 const onChange=vi.fn();
 const record={messages:[{role:'assistant',content:'',tool_calls:[{id:'call',type:'function',function:{name:'view_file',arguments:{}}}]}],tool_refs:['view_file']};
 render(<RecordEditor format="native_tools" record={record} onChange={onChange}/>);
 const call=screen.getByRole('textbox',{name:'工具调用名称'}).closest('.sample-box') as HTMLElement;
 await fireEvent.click(within(call).getByRole('button',{name:'删除'}));
 expect(onChange).toHaveBeenLastCalledWith({messages:[{role:'assistant',content:''}],tool_refs:['view_file']},true);
});

test('editor role badge uses the reader badge and opens role choices',async()=>{
 const onChange=vi.fn();const record={messages:[{role:'assistant',content:''}],tool_refs:[]};
 render(<RecordEditor format="native_tools" record={record} onChange={onChange}/>);
 await fireEvent.click(within(screen.getByRole('group',{name:'修改消息 1 角色'})).getByRole('button'));
 await fireEvent.click(screen.getByRole('menuitem',{name:'user'}));
 expect(onChange).toHaveBeenLastCalledWith({messages:[{role:'user',content:''}],tool_refs:[]},true);
});

test('task configures effective batch and fixed or dynamic training policy',async()=>{
 vi.mocked(fetch).mockImplementation((_,options)=>options?.method==='POST'?response({accepted:true}):stateResponse());
 render(<App/>);await fireEvent.click(await screen.findByRole('button',{name:'创建任务'}));
 await fireEvent.input(screen.getByRole('textbox',{name:'任务名称'}),{target:{value:'Policy'}});await setOutput();
 await fireEvent.click(screen.getByText('训练参数'));
 await fireEvent.input(screen.getByRole('spinbutton',{name:'单批样本数'}),{target:{value:'2'}});
 await fireEvent.input(screen.getByRole('spinbutton',{name:'梯度累积次数'}),{target:{value:'4'}});
 expect(screen.getByText('每次更新用 8 条样本（2 × 4）。')).toBeVisible();
 await fireEvent.input(screen.getByRole('spinbutton',{name:'最大训练轮数（Epoch）'}),{target:{value:'10'}});
 await fireEvent.input(screen.getByRole('spinbutton',{name:'连续无改善轮数'}),{target:{value:'3'}});
 await fireEvent.keyDown(screen.getByRole('combobox',{name:'训练策略'}),{key:'ArrowDown'});await chooseOption('固定轮数');
 expect(screen.queryByRole('spinbutton',{name:'连续无改善轮数'})).not.toBeInTheDocument();
 await fireEvent.click(screen.getByRole('button',{name:'保存任务'}));
 await waitFor(()=>expect(screen.queryByRole('dialog')).not.toBeInTheDocument());
 const call=vi.mocked(fetch).mock.calls.find(([url])=>String(url)==='/api/profiles/create');
 const saved=JSON.parse(call?.[1]?.body as string).settings;
 expect(saved).toMatchObject({epochs:'10','batch.size':'2','accumulation.steps':'4','early.stopping.patience':'0'});
});

test('task saves the user-configured output directory in its recipe',async()=>{
 vi.mocked(fetch).mockImplementation((_,options)=>options?.method==='POST'?response({accepted:true}):stateResponse());
 render(<App/>);await fireEvent.click(await screen.findByRole('button',{name:'创建任务'}));
 await fireEvent.input(screen.getByRole('textbox',{name:'任务名称'}),{target:{value:'Custom output'}});
 await fireEvent.input(screen.getByRole('textbox',{name:'输出目录'}),{target:{value:'D:/chosen/training-output'}});
 expect(screen.queryByText('每轮运行会创建独立子目录')).not.toBeInTheDocument();
 await fireEvent.click(screen.getByRole('button',{name:'保存任务'}));
 await waitFor(()=>expect(screen.queryByRole('dialog')).not.toBeInTheDocument());
 const call=vi.mocked(fetch).mock.calls.find(([url])=>String(url)==='/api/profiles/create');
 expect(JSON.parse(call?.[1]?.body as string).settings['output.directory']).toBe('D:/chosen/training-output');
});


test('record prose renders Markdown safely with GFM and fenced code',async()=>{
 const instruction='## Safety rules\n\n**important**\n\n- first item\n\n| Field | Value |\n| --- | --- |\n| mode | safe |\n\n```json\n{"ok":true}\n```';
 const output='[safe link](https://example.com)\n\n<script>alert(1)</script>\n\n![remote](https://example.com/private.png)';
 const {container}=render(<RecordView format="instruction" record={{instruction,output}}/>);
 expect(screen.getByRole('heading',{name:'Safety rules'})).toBeVisible();
 expect(screen.getByText('important').tagName).toBe('STRONG');
 expect(screen.getByRole('listitem')).toHaveTextContent('first item');
 expect(screen.getByRole('table')).toBeVisible();expect(screen.getByRole('columnheader',{name:'Field'})).toBeVisible();
 expect(container.querySelector('pre code')).toHaveTextContent('{"ok":true}');
 expect(screen.getByRole('link',{name:'safe link'})).toHaveAttribute('rel','noopener noreferrer');
 expect(screen.queryByText('alert(1)')).not.toBeInTheDocument();
 expect(container.querySelector('img')).not.toBeInTheDocument();expect(screen.getByText('[图片：remote]')).toBeVisible();
 await fireEvent.click(screen.getByRole('radio',{name:'完整 JSON'}));
 expect(screen.getByLabelText('JSON 语法预览')).toHaveTextContent('## Safety rules');expect(screen.queryByRole('heading',{name:'Safety rules'})).not.toBeInTheDocument();
 await fireEvent.click(screen.getByRole('radio',{name:'阅读'}));expect(screen.getByRole('heading',{name:'Safety rules'})).toBeVisible();
});


test('role messages have independent views, standard empty calls and collapsed previews',async()=>{
 const record={messages:[{role:'system',content:'## System heading'},{role:'user',content:'**literal**'},{role:'assistant',content:''}],tool_refs:[]};
 render(<RecordView format="native_tools" record={record}/>);
 expect(screen.getByRole('heading',{name:'System heading'})).toBeVisible();
 expect(screen.getByLabelText('原始内容')).toHaveTextContent('**literal**');expect(screen.queryByText('literal')).not.toBeInTheDocument();
 expect(screen.getByText('无需调用工具')).toBeVisible();expect(screen.queryByText('此消息不包含工具调用。')).not.toBeInTheDocument();
 const userDetails=screen.getByLabelText('原始内容').closest('.sample-box') as HTMLElement;
 expect(userDetails).toHaveTextContent('"role": "user"');
 await fireEvent.click(within(userDetails).getByRole('radio',{name:'阅读'}));expect(screen.getByText('literal').tagName).toBe('STRONG');
 const assistantDetails=screen.getByText('assistant').closest('.sample-box') as HTMLElement;
 await fireEvent.click(within(assistantDetails).getByRole('radio',{name:'原文'}));expect(screen.getByLabelText('原始内容')).toHaveTextContent('"content": ""');expect(screen.getByLabelText('原始内容')).not.toHaveTextContent('tool_calls');
 await fireEvent.click(screen.getByRole('button',{name:'展开或收起消息 1'}));expect(screen.getByText('## System heading')).toBeVisible();
 await fireEvent.click(screen.getByRole('button',{name:'展开或收起消息 2'}));expect(screen.getByText('**literal**')).toBeVisible();
 await fireEvent.click(screen.getByRole('button',{name:'展开或收起消息 3'}));expect(screen.getByText('无需调用工具')).toBeVisible();
});


test('users can add a dataset-level tool definition for later references',async()=>{
 window.history.replaceState(null,'','/?page=datasets');
 state.datasets=[{id:'secret',name:'Tool samples',format:'native_tools',revision:1}];
 let groups:{signature:string;function:{name:string;description?:string};count:number}[]=[];let datasetRevision=1;
 vi.mocked(fetch).mockImplementation((url,options)=>{
  if(options?.method!=='POST')return stateResponse();
  if(String(url).endsWith('/browse'))return response({rows:[],total:0,counts:{train:0,validation:0,test:0},disabled:0,revision:datasetRevision});
  if(String(url).endsWith('/tool_groups'))return toolGroupsResponse(groups,datasetRevision,options);
  if(String(url).endsWith('/add_tool')){const body=JSON.parse(options.body as string);datasetRevision=2;groups=[{signature:'new',function:body.function,count:0}];return response({revision:2});}
  return response({accepted:true});
 });
 render(<App/>);await openDataset('Tool samples');
 await fireEvent.click(await screen.findByRole('button',{name:'添加定义'}));
 const dialog=await screen.findByRole('dialog',{name:'新建工具定义'});
 await fireEvent.input(within(dialog).getByRole('textbox',{name:'工具名称'}),{target:{value:'read_credential'}});
 await fireEvent.input(within(dialog).getByRole('textbox',{name:'工具说明'}),{target:{value:'Read a credential reference'}});
 await fireEvent.click(within(dialog).getByRole('button',{name:'添加定义'}));
 expect(await screen.findByText('已添加工具定义，现在可以在样本中引用。')).toBeVisible();
 const call=vi.mocked(fetch).mock.calls.find(([url])=>String(url).endsWith('/add_tool'));
 expect(JSON.parse(call?.[1]?.body as string)).toMatchObject({datasetRevision:1,function:{name:'read_credential',description:'Read a credential reference'}});
 expect(await screen.findByText('工具定义')).toBeVisible();
});

test('shared tool definitions stay at dataset level and update asynchronously',async()=>{
 window.history.replaceState(null,'','/?page=datasets');
 state.datasets=[{id:'secret',name:'Tool samples',format:'native_tools',revision:1}];
 const fn={name:'import_credential',description:'old',parameters:{type:'object'}};
 let datasetRevision=1;
 vi.mocked(fetch).mockImplementation((url,options)=>{
  if(options?.method!=='POST')return stateResponse();
  if(String(url).endsWith('/browse'))return response({rows:[{id:'file',name:'tools.jsonl',split:'train',enabled:true,records:2}],total:1,counts:{train:2,validation:0,test:0},disabled:0,revision:datasetRevision});
  if(String(url).endsWith('/tool_groups'))return toolGroupsResponse([{signature:'same',function:fn,count:2}],datasetRevision,options);
  if(String(url).endsWith('/record'))return response({name:'tools.jsonl',index:0,total:2,record:{messages:[{role:'assistant',content:''}],tool_refs:['import_credential']}});
  if(String(url).endsWith('/bulk_tools')){datasetRevision=2;return response({id:'job',status:'running',processed:0,total:1,updated:0});}
  if(String(url).endsWith('/bulk_status'))return response({id:'job',status:'completed',processed:1,total:1,updated:1});
  return response({accepted:true});
 });
 render(<App/>);await openDataset('Tool samples');
 expect(await screen.findByText('工具定义')).toBeVisible();
 await fireEvent.click(screen.getByRole('button',{name:'样本'}));
 const recordDialog=await screen.findByRole('dialog',{name:'样本'});expect(within(recordDialog).queryByText('工具定义')).not.toBeInTheDocument();expect(within(recordDialog).getByText('工具引用')).toBeVisible();expect(within(recordDialog).getByText('import_credential')).toBeVisible();
 await waitFor(()=>expect(screen.getByRole('button',{name:'编辑'})).toBeEnabled());
 await fireEvent.click(screen.getByRole('button',{name:'编辑'}));expect(screen.getByRole('button',{name:'返回'})).toBeVisible();expect(within(screen.getByRole('group',{name:'修改消息 1 角色'})).getByRole('button')).toBeVisible();
 await fireEvent.click(screen.getByRole('button',{name:'返回'}));await fireEvent.click(screen.getByRole('button',{name:'关闭'}));
 await waitFor(()=>expect(screen.queryByRole('dialog')).not.toBeInTheDocument());
 await fireEvent.click(await screen.findByRole('button',{name:'编辑定义'}));
 expect(await screen.findByRole('dialog',{name:'编辑共享工具定义'})).toBeVisible();expect(screen.queryByRole('combobox',{name:'相同定义分组'})).not.toBeInTheDocument();
 await fireEvent.input(screen.getByRole('textbox',{name:'工具说明'}),{target:{value:'concise'}});
 await fireEvent.click(screen.getByRole('button',{name:'保存定义'}));
 expect(await screen.findByText('已更新 1 个工具定义。')).toBeVisible();
 const call=vi.mocked(fetch).mock.calls.find(([url])=>String(url).endsWith('/bulk_tools'));
 expect(JSON.parse(call?.[1]?.body as string)).toMatchObject({datasetRevision:1,signature:'same',function:{name:'import_credential',description:'concise'}});
});


test('tool references and calls retain reading and raw views',async()=>{
 const record={
  messages:[{role:'assistant',content:'',tool_calls:[{id:'call',type:'function',function:{name:'import_credential',arguments:{value:'abc'}}}]}],
  tool_refs:['import_credential']
 };
 render(<RecordView format="native_tools" record={record}/>);
 expect(screen.getByText('工具引用')).toBeVisible();expect(screen.getByText('import_credential')).toBeVisible();
 const callPaper=screen.getByText('调用 import_credential').closest('.sample-box') as HTMLElement;
 await fireEvent.click(within(callPaper).getByRole('radio',{name:'原文'}));expect(within(callPaper).getByLabelText('原始内容')).toHaveTextContent('import_credential');
 await fireEvent.click(screen.getByRole('radio',{name:'完整 JSON'}));expect(screen.getByLabelText('JSON 语法预览')).toHaveTextContent('tool_refs');expect(screen.getByLabelText('JSON 语法预览')).not.toHaveTextContent('"tools"');
});

test('service view refreshes live usage and capacity without restarting', async()=>{
 state.storage={D:5230000000};
 const capacity={usedBytes:1000000,limitBytes:8000000000,reportBytes:0,datasetBytes:750000,stateBytes:250000,
  headroomBytes:8000000,modelLimitBytes:10000000000,stateLimitBytes:32000000};
 state.capacity=capacity;
 render(<App/>);
 await fireEvent.click(await screen.findByRole('link',{name:'服务'}));
 expect(await screen.findByText('5.23 GB')).toBeVisible();
 expect(screen.getByText('1 MB / 8 GB')).toBeVisible();
 state={...state,capacity:{...capacity,usedBytes:250000,datasetBytes:0}};
 let completeRefresh!: (result: Response) => void;
 vi.mocked(fetch).mockImplementationOnce(()=>new Promise(resolve=>{completeRefresh=resolve;}));
 const refresh=screen.getByRole('button',{name:'刷新用量'});
 await fireEvent.click(refresh);
 expect(refresh).toHaveAttribute('aria-busy','true');
 expect(refresh).toBeDisabled();
 expect(screen.getByText('1 MB / 8 GB')).toBeVisible();
 await fireEvent.click(refresh);
 expect(vi.mocked(fetch)).toHaveBeenCalledTimes(2);
 completeRefresh(await stateResponse());
 expect(await screen.findByText('250,000 B / 8 GB')).toBeVisible();
 expect(refresh).toBeEnabled();
 await fireEvent.click(screen.getByRole('button',{name:'停止训练服务'}));
 await fireEvent.click(screen.getByRole('button',{name:'取消'}));
 expect(vi.mocked(fetch).mock.calls.some(([,init])=>init?.method==='POST')).toBe(false);
});

test('task preflight shows errors then a ready destination without training',async()=>{
 let ready=false;
 vi.mocked(fetch).mockImplementation((_,init)=>init?.method==='POST'
  ?response({ready,issues:ready?[]:['模型文件不可用'],counts:{'training.data':5000},destination:'E:/out',freeBytes:5430000000})
  :stateResponse());
 render(<App/>);
 await fireEvent.click(await screen.findByRole('button',{name:'训练前检查'}));
 expect(await screen.findByText('模型文件不可用')).toBeVisible();
 await fireEvent.click(screen.getByRole('button',{name:'关闭'}));
 ready=true;
 await fireEvent.click(screen.getByRole('button',{name:'训练前检查'}));
 expect(await screen.findByText(/训练前检查通过/)).toBeVisible();
 expect(screen.getByText(/可用 5[.]43 GB/)).toBeVisible();
 expect(vi.mocked(fetch).mock.calls.filter(([,init])=>init?.method==='POST').map(([url])=>url))
  .toEqual(['/api/profiles/secret/check','/api/profiles/secret/check']);
});

test('datasets allow inspecting definitions and records without any write request', async()=>{
 window.history.replaceState(null,'','/?page=datasets');
 state.datasets=[{id:'renamed',name:'Audit set',format:'native_tools',revision:6}];
 vi.mocked(fetch).mockImplementation((url,options)=>{
  if(options?.method!=='POST')return stateResponse();
  if(String(url).endsWith('/browse'))return response({rows:[{id:'part',name:'audit.jsonl',split:'validation',enabled:true,records:1}],total:1,counts:{train:0,validation:1,test:0},disabled:0,revision:6});
  if(String(url).endsWith('/tool_groups'))return toolGroupsResponse([
    {signature:'tool',function:{name:'locate',description:'Find the range'},count:1},
  ],6,options);
  if(String(url).endsWith('/record'))return response({name:'audit.jsonl',index:0,total:1,record:{messages:[{role:'assistant',content:''}],tool_refs:['locate']}});
  throw Error('Unexpected request');
 });
 render(<App/>);
 await openDataset('Audit set');
 expect(await screen.findByRole('heading',{name:'Audit set'})).toHaveFocus();
 await fireEvent.click(await screen.findByText('locate'));
 expect(screen.getByText(/Find the range/)).toBeVisible();
 expect(screen.getByRole('button',{name:'编辑定义'})).toBeEnabled();
 await fireEvent.click(screen.getByRole('button',{name:'样本'}));
 const dialog=await screen.findByRole('dialog',{name:'样本'});
 expect(within(dialog).getByText('locate')).toBeVisible();
 expect(within(dialog).getByRole('button',{name:'编辑'})).toBeEnabled();
 const posts=vi.mocked(fetch).mock.calls.filter(([,options])=>options?.method==='POST');
 expect([...new Set(posts.map(([url])=>url))].sort()).toEqual(['browse','record','tool_groups'].map(op=>'/api/datasets/renamed/'+op));
 await fireEvent.click(within(dialog).getByRole('button',{name:'关闭'}));
 await fireEvent.click(screen.getByRole('button',{name:'返回列表'}));
 expect(await screen.findByRole('heading',{name:'可用数据集'})).toHaveFocus();
});

test('initial loading follows navigation and never reports a task load for other routes', async () => {
 window.history.replaceState(null, '', '/?page=models');
 vi.mocked(fetch).mockImplementation(() => new Promise<Response>(() => {}));
 render(<App/>);
 expect(screen.getByRole('status')).toHaveTextContent('正在加载模型');
 await fireEvent.click(screen.getByRole('link', {name:'数据集'}));
 expect(screen.getByRole('status')).toHaveTextContent('正在加载数据集');
 expect(screen.queryByText('暂无数据集')).toBeNull();
});

test('console navigation uses route links and marks the current page', async () => {
 window.history.replaceState(null, '', '/?page=models');
 render(<App/>);
 const navigation = screen.getByRole('navigation', {name:'训练管理导航'});
 expect(navigation).toHaveAttribute('data-variant','subtle');
 const nav = within(navigation);
 expect(nav.getByRole('link', {name:'模型'})).toHaveAttribute('aria-current', 'page');
 expect(nav.getAllByRole('link').map(link => link.getAttribute('href')))
  .toEqual(['/', '/?page=models', '/?page=datasets', '/?page=evaluations', '/?page=service']);
 await fireEvent.click(nav.getByRole('link', {name:'数据集'}));
 expect(window.location.search).toBe('?page=datasets');
 expect(nav.getByRole('link', {name:'数据集'})).toHaveAttribute('aria-current', 'page');
 expect(nav.getByRole('link', {name:'模型'})).not.toHaveAttribute('aria-current');
 expect(await screen.findByRole('button', {name:'Core samples'})).toBeVisible();
});

test('dataset row actions identify the exact long file before deletion', async () => {
 window.history.replaceState(null, '', '/?page=datasets');
 const prefix='operations_dataset_export_'.repeat(5);
 const first={id:'first',name:`${prefix}january.jsonl`,split:'train',enabled:true,records:10000};
 const second={id:'second',name:`${prefix}february.jsonl`,split:'validation',enabled:false,records:7};
 vi.mocked(fetch).mockImplementation((url,options)=>options?.method==='POST'
  ? response(String(url).endsWith('/browse') ? {rows:[first,second],total:2,counts:{train:10000,validation:7,test:0},revision:3} : {accepted:true})
  : stateResponse());
 render(<App/>);
 await openDataset('Core samples');
 const table=await screen.findByRole('table',{name:'数据集文件'});
 expect(within(table).getAllByRole('columnheader')).toHaveLength(5);
 for (const file of [first,second]) {
  const name=await within(table).findByRole('rowheader',{name:file.name});
  const row=name.closest('tr')!;
  expect(name).toHaveAttribute('title',file.name);
  expect(within(row).getByRole('button',{name:'样本'})).toHaveAccessibleDescription(file.name);
  await fireEvent.click(within(row).getByRole('button',{name:'删除'}));
  const dialog=await screen.findByRole('dialog',{name:'永久删除此文件？'});
  expect(within(dialog).getByText(file.name,{exact:true})).toBeVisible();
  expect(within(dialog).queryByText(file===first ? second.name : first.name,{exact:true})).not.toBeInTheDocument();
  await fireEvent.click(within(dialog).getByRole('button',{name:'取消'}));
 }
 expect(vi.mocked(fetch).mock.calls.filter(([,init])=>init?.method==='POST').map(([url])=>url)).toEqual(['/api/datasets/core-data/browse']);
});

test('the run artifact link moves to the models content', async () => {
 state.runs=[{id:'run',profile:'secret',status:'completed',updated:'',output:'',progress:{},checkpoints:[],artifacts:['D:/models/result.gguf']}];
 const scroll=vi.spyOn(window,'scrollTo').mockImplementation(()=>{});
 try {
  render(<App/>);
  const link=await screen.findByRole('link',{name:'查看模型'});
  expect(link).toHaveAttribute('href','/?page=models');
  await fireEvent.click(link);
  expect(await screen.findByRole('heading',{name:'模型'})).toBeVisible();
  expect(screen.getByRole('main')).toHaveFocus();
  expect(scroll).toHaveBeenCalledWith(0,0);
 } finally {
  scroll.mockRestore();
 }
});

test('the theme button shows the destination icon and saves the choice', async () => {
 const key='veto-trainer-theme';
 const previous=localStorage.getItem(key);
 localStorage.setItem(key,'light');
 try {
  render(<App/>);
  const night=screen.getByRole('button',{name:'切换为深色主题'});
  expect(night.querySelector('svg')).toHaveAttribute('aria-hidden','true');
  expect(night.querySelector('svg circle')).toBeNull();
  await fireEvent.click(night);
  const day=screen.getByRole('button',{name:'切换为浅色主题'});
  expect(day.querySelector('svg circle')).toBeInTheDocument();
  expect(document.documentElement).toHaveAttribute('data-theme','dark');
  expect(localStorage.getItem(key)).toBe('dark');
  await fireEvent.click(day);
  expect(document.documentElement).toHaveAttribute('data-theme','light');
 } finally {
  if (previous===null) localStorage.removeItem(key); else localStorage.setItem(key,previous);
 }
});

test('task and run lists remain searchable and actionable past the old limits', async()=>{
 state.profiles=Array.from({length:12},(_,i)=>({...state.profiles[0],id:String(i),name:'Job '+i}));
 state.runs=Array.from({length:22},(_,i)=>({id:'run-'+i,name:'Repeated',profile:'0',status:'completed',
  updated:'2026-12-20T10:00:00Z',output:'',checkpoints:[],progress:{completed_step:i}}));
 render(<App/>);
 expect(await screen.findByRole('button',{name:'创建任务'})).toBeEnabled();
 await fireEvent.click((await screen.findAllByRole('button',{name:'下一页'}))[0]);
 expect(await screen.findByText('Job 11')).toBeVisible();
 await fireEvent.input(screen.getByRole('searchbox',{name:'查找任务'}),{target:{value:'Job 11'}});
 expect(await screen.findByRole('button',{name:'开始训练'})).toBeEnabled();
 await fireEvent.input(screen.getByRole('searchbox',{name:'查找运行记录'}),{target:{value:'run-21'}});
 expect(await screen.findByText('run-21')).toBeVisible();
 const run=await screen.findByRole('button',{name:/Repeated/});
 expect(run).toHaveAttribute('aria-expanded','true');
 await fireEvent.click(run);
 expect(screen.queryByText('run-21')).not.toBeInTheDocument();
});

test('a model lists only its linked runs even when task names match',async()=>{
 window.history.replaceState(null,'','/?page=models');
 state.assets=[{id:'model',kind:'model',name:'Registered',path:'D:/models/registered',format:'huggingface',
  available:true,trainable:true,bytes:null,tasks:['Same'],runs:['id-b']}];
 state.runs=['id-a','id-b'].map((id,i)=>({id,name:'Same',profile:'a',status:'completed',updated:'',
  output:'',checkpoints:[],progress:{completed_step:i+1}}));
 render(<App/>);
 const runs = await screen.findByRole('button', {name:'运行记录 1'});
 expect(runs.querySelector('svg')).toHaveAttribute('aria-hidden', 'true');
 expect(runs).toHaveAttribute('aria-expanded', 'false');
 await fireEvent.click(runs);
 expect(runs).toHaveAttribute('aria-expanded', 'true');
 const linkedRun = await screen.findByText('2 步');
 expect(screen.queryByText('1 步')).not.toBeInTheDocument();
 await fireEvent.click(linkedRun);
 expect(screen.getByText('id-b')).toBeVisible();
 expect(screen.queryByRole('link',{name:'查看模型'})).not.toBeInTheDocument();
});

test('archived dataset purge binds confirmation to the exact revision and preserves the target on refusal',async()=>{
 window.history.replaceState(null,'','/?page=datasets');
 state.datasets=[{id:'retired',name:'Archived batch',archived:true,format:'instruction',revision:4}];
 let reject=true;
 vi.mocked(fetch).mockImplementation((url,options)=>{
  if(String(url).endsWith('/browse'))return response({revision:4,rows:[],counts:{train:0,test:0,validation:0},total:0,disabled:0});
  if(String(url).endsWith('/purge')){
   expect(JSON.parse(options!.body as string)).toMatchObject({datasetRevision:4,revision:1,confirmed:true});
   if(reject)return response({error:'运行历史仍在引用'},false);
   state={...state,datasets:[]};
   return response({deleted:true});
  }
  return stateResponse();
 });
 render(<App/>);
 await fireEvent.click(await screen.findByRole('button',{name:'查看归档'}));
 await fireEvent.click(await screen.findByRole('button',{name:'Archived batch'}));
 const remove=await screen.findByRole('button',{name:'永久删除'});
 await waitFor(()=>expect(remove).toBeEnabled());
 await fireEvent.click(remove);
 const dialog=await screen.findByRole('dialog',{name:'永久删除数据集？'});
 expect(within(dialog).getByText('Archived batch')).toBeVisible();
 await fireEvent.click(within(dialog).getByRole('button',{name:'取消'}));
 expect(vi.mocked(fetch).mock.calls.some(([url])=>String(url).endsWith('/purge'))).toBe(false);
 await fireEvent.click(remove);
 const confirm=()=>within(screen.getByRole('dialog')).getByRole('button',{name:'永久删除'});
 await fireEvent.click(confirm());
 expect(await screen.findByText('运行历史仍在引用')).toBeVisible();
 reject=false;
 await fireEvent.click(confirm());
 expect(await screen.findByText('暂无归档数据集')).toBeVisible();
});

test('jumps to the final dataset page and finds duplicate names by ID before paging', async () => {
  window.history.replaceState(null, '', '/?page=datasets');
  state.datasets = Array.from({length: 601}, (_, index) => ({
    id: 'batch-' + index, format: 'instruction', revision: 1, name: 'Batch ' + (index || 1),
  })).reverse();
  render(<App/>);
  const page = await screen.findByRole('textbox', {name: '数据集页码'});
  expect(await screen.findByRole('button', {name: 'Batch 2'})).toBeVisible();
  expect(screen.queryByRole('button', {name: 'Batch 600'})).toBeNull();
  await fireEvent.input(page, {target: {value: '101'}});
  await fireEvent.keyDown(page, {key: 'Enter'});
  expect(await screen.findByRole('button', {name: 'Batch 600'})).toBeVisible();
  expect(screen.getByRole('button', {name: '下一页'})).toBeDisabled();
  const query = screen.getByRole('searchbox', {name: '查找数据集'});
  await fireEvent.input(query, {target: {value: ' BATCH-0 '}});
  expect(await screen.findByRole('button', {name: 'Batch 1'})).toHaveTextContent('batch-0');
  await fireEvent.input(query, {target: {value: ''}});
  await waitFor(() => expect(screen.getAllByRole('button', {name: 'Batch 1'})).toHaveLength(2));
  expect(screen.getByRole('textbox', {name: '数据集页码'})).toHaveValue('1');
});

test('keeps active downloads visible and searches the full download history separately', async () => {
  window.history.replaceState(null, '', '/?page=models');
  state.downloads = Array.from({length: 210}, (_, index) => ({
    id: 'download-' + index, repo: 'Repository ' + index, status: index === 209 ? 'downloading' : 'completed',
    downloaded: 1, total: 2,
  }));
  render(<App/>);
  const query = await screen.findByRole('searchbox', {name: '查找下载记录'});
  expect(screen.queryByText('Repository 208')).toBeNull();
  await fireEvent.input(query, {target: {value: 'download-208'}});
  expect(await screen.findByText('Repository 208')).toBeVisible();
  expect(screen.getByText('Repository 209')).toBeVisible();
  expect(screen.getByRole('button', {name: '暂停下载'})).toBeVisible();
});

test('ignores late file searches, removes stale actions on error and retries the current query', async () => {
  window.history.replaceState(null, '', '/?page=datasets');
  let done!: (response: Response) => void;
  const slow = new Promise<Response>(resolve => { done = resolve; });
  const page = (name: string) => ({rows: [{id: 'file', name, records: 1, enabled: true, split: 'train'}],
    total: 1, counts: {train: 1}, disabled: 0, revision: 1});
  let fail = true;
  const searches: string[] = [];
  vi.mocked(fetch).mockImplementation((url, options) => {
    if (!String(url).endsWith('/browse')) return stateResponse();
    const {query} = JSON.parse(options?.body as string);
    searches.push(query);
    if (query === 'old') return slow;
    if (query === 'new' && fail) return response({error: '读取失败'}, false);
    return response(page(query || 'first'));
  });
  render(<App/>);
  await openDataset('Core samples');
  expect(await screen.findByText('first')).toBeVisible();
  const input = screen.getByRole('searchbox', {name: '搜索文件名'});
  await fireEvent.input(input, {target: {value: 'old'}});
  await waitFor(() => expect(searches).toContain('old'));
  await fireEvent.input(input, {target: {value: ' new '}});
  expect(await screen.findByText('读取失败')).toBeVisible();
  expect(screen.queryByText('first')).toBeNull();
  expect(screen.queryByRole('button', {name: '删除'})).toBeNull();
  fail = false;
  await fireEvent.click(screen.getByRole('button', {name: '重试'}));
  expect(await screen.findByText('new')).toBeVisible();
  done(Response.json(page('obsolete')));
  await slow;
  await new Promise(resolve => setTimeout(resolve, 0));
  expect(screen.queryByText('obsolete')).toBeNull();
  expect(screen.getByText('new')).toBeVisible();
  expect(searches).toEqual(['', 'old', 'new', 'new']);
});
