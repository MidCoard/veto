export type Settings = Record<string, string>;
export type Profile = {active?:boolean;datasetArchived?:boolean;id:string;name:string;enabled:boolean;purpose?:string;datasetId?:string|null;counts?:Record<string,number|null>;settings:Settings};
export type Download = {id:string;repo:string;status:string;downloaded:number;total:number;message?:string};
export type RuntimeDiagnostic = {
 kind:string; native_process_exit_code?:number|null; message?:string|null; attribution?:string; exception_type?:string; phase?:string;
 message_status?:string; raw_event_data?:string;
 optimizer_step?:number|null; micro_step?:number|null; sample_ids?:number[]|null; input_tokens?:number|null;
 cuda_error_code?:string|number|null; progress_state?:string; seconds_without_progress?:number;
 timestamp?:number; discovered_at?:number;
 provider?:string; event_id?:number; incomplete?:boolean;
};
export type TrainingReport = {
 readonly validationCount: number;
 readonly bestCheckpoint: string|null;
 readonly earlyStopped: boolean;
};
export type QualityMetric = Readonly<{label:string; unit:'count'|'rate'; value:number; warning:boolean}>;
export type QualityReport = {
 readonly model: string;
 readonly status: 'running'|'completed'|'failed';
 readonly completed: number;
 readonly total: number;
 readonly metricCount: number;
 readonly hasBaseline: boolean;
};
export type Run = {diagnostic?:RuntimeDiagnostic;monitorStatus?:RuntimeDiagnostic;name?:string;archived?:boolean;id:string;profile:string;status:string;updated:string;message?:string;output:string;progress:Record<string,number>;checkpointsCount:number;artifactsCount:number;unavailableArtifactsCount:number;exportReady?:boolean;trainingReport?:TrainingReport|null;qualityReport?:QualityReport|{status:'invalid'|'unavailable'}|null};
export type Asset = {id:string;kind:'model'|'dataset';name:string;path:string;format:string;available:boolean;trainable:boolean;bytes:number|null;taskCount:number;runCount:number;duplicateName?:boolean};
export type Dataset = {duplicateName?:boolean;archived?:boolean;id:string;name:string;format:string;revision:number};
export type Capacity = {error:string} | {
  usedBytes:number; limitBytes:number|null; stateBytes:number; datasetBytes:number;
  reportBytes:number; stateLimitBytes:number; modelLimitBytes:number; headroomBytes:number; warning?:string;
};
export type Snapshot = {
  capacity?:Capacity; storage?:Record<string,number|null>; reserveBytes?:number;
  backend?:string; frontend?:string;
  evaluation?:{status:'idle'|'running'|'failed'|'cancelled'|'completed';model?:string;processed?:number;total?:number;message?:string;revision?:number};
  activeRun?:string|null;activeDownload?:Download|null;runCount:number;revision:number;csrf:string;busy:boolean;stopping:boolean;backendUrl:string};
export type Template = {id:string;name:string;settings:Settings;defaultDataset?:Dataset|null;duplicateName?:boolean};
export const active = new Set(['starting','running','pause_pending','pausing','exporting']);
export const status:Record<string,string> = {starting:'加载中',running:'训练中',pause_pending:'等待暂停',pausing:'正在保存',paused:'已暂停',completed:'已导出',failed:'失败',interrupted:'已中断',exporting:'导出中'};
export const formats = {native_tools:'工具调用',instruction:'指令与回答',raw:'原始提示词与回答'};
export const fields: {key:string;label:string;min?:number;max?:number;step?:number|string}[] = [
 {key:'base.model',label:'训练模型'}, {key:'training.data',label:'训练集（JSONL）'}, {key:'validation.data',label:'验证集（JSONL）'}, {key:'output.directory',label:'输出目录'},
 {key:'prompt.format',label:'数据格式'}, {key:'epochs',label:'训练轮数（Epoch）',min:1,max:100},
 {key:'learning.rate',label:'学习率',min:0.000000001,max:0.999999999,step:'any'},
 {key:'batch.size',label:'单批样本数',min:1,max:128}, {key:'accumulation.steps',label:'梯度累积次数',min:1,max:1024},
 {key:'early.stopping.patience',label:'连续无改善轮数',min:0,max:100},
 {key:'sequence.length',label:'序列长度',min:32,max:65536}, {key:'lora.rank',label:'LoRA Rank',min:1,max:512},
 {key:'lora.alpha',label:'LoRA Alpha',min:1,max:1024}, {key:'lora.dropout',label:'LoRA Dropout',min:0,max:0.999999999,step:'any'},
 {key:'checkpoint.steps',label:'保存间隔（步）',min:1,max:100000}
];
export class ApiError extends Error { constructor(message:string,public field?:string) { super(message); } }
export async function readActionResponse(response:Response, fallback='操作失败') {
 const body=await response.json().catch(()=>null);
 if (!response.ok || body === null) {
   throw new ApiError(typeof body?.error==='string' ? body.error : fallback,
     typeof body?.field==='string' ? body.field : undefined);
 }
 return body;
}
export async function getSnapshot(signal?:AbortSignal):Promise<Snapshot> {
 const response=await fetch('/api/state',{signal});
 if(!response.ok) throw new Error('无法读取训练状态');
 return response.json();
}
export async function action(snapshot:Snapshot,path:string,values:Record<string,unknown>={},signal?:AbortSignal) {
 const timeout=AbortSignal.timeout(path.startsWith('datasets/') || path.startsWith('downloads/') || path.startsWith('profiles/') ? 180000 : 15000);
 const response=await fetch(`/api/${path}`,{method:'POST',headers:{'Content-Type':'application/json','X-Veto-CSRF':snapshot.csrf},body:JSON.stringify({revision:snapshot.revision,...values}),signal:signal ? AbortSignal.any([signal,timeout]) : timeout});
 return readActionResponse(response);
}
