import { cleanup, render, screen } from './test-utils';
import { afterEach, expect, test } from 'vitest';
import RunDiagnostics from './RunDiagnostics';
import type { Run } from './api';

const run: Run = { id: 'run', profile: 'tiny', status: 'paused', updated: '', output: '', progress: {}, checkpointsCount: 0, artifactsCount: 0, unavailableArtifactsCount: 0 };
afterEach(cleanup);
test('missing monitoring evidence never claims no errors', () => {
 render(<RunDiagnostics run={run}/>);
 expect(screen.getByText('暂无监控记录。')).toBeVisible();
});
test('exception evidence exposes original message and unknown code', () => {
 render(<RunDiagnostics run={{...run,status:'running', diagnostic: {kind:'training_exception',exception_type:'RuntimeError',message:'injected CUDA error',optimizer_step:4,micro_step:2,progress_state:'no_progress'}}}/>);
 expect(screen.getByText('injected CUDA error')).toBeVisible();
 expect(screen.getByText('未观察到进度')).toBeVisible();
 expect(screen.getByText('CUDA 错误码')).toBeVisible();
});
test('event 153 preserves correlation caveat', () => {
 render(<RunDiagnostics run={{...run, diagnostic:{kind:'windows_driver_event',provider:'nvlddmkm',event_id:153,message:'injected driver event'}}}/>);
 expect(screen.getByText('nvlddmkm')).toBeVisible();
 expect(screen.getByText('Event 153')).toBeVisible();
 expect(screen.getByText('这是同期的驱动事件，训练异常原因仍待确认。')).toBeVisible();
});

test('unavailable Windows text shows preserved raw event data explicitly', () => {
 render(<RunDiagnostics run={{...run,status:'running',diagnostic:{kind:'windows_driver_event',provider:'nvlddmkm',event_id:153,message:null,message_status:'unavailable',raw_event_data:'injected original EventData'}}}/>);
 expect(screen.getByText('无法读取事件正文。可在原始诊断记录查看 XML。')).toBeVisible();
 expect(screen.getByText('injected original EventData')).toBeVisible();
 expect(screen.getByText('CUDA 错误码').nextElementSibling).toHaveTextContent('未知');
});

test('resumed progress does not erase the original incident', () => {
 render(<RunDiagnostics run={{...run,status:'running',diagnostic:{kind:'no_progress',message:'Earlier stalled step',progress_state:'no_progress',timestamp:10},monitorStatus:{kind:'progress_resumed',progress_state:'recent_progress',timestamp:20}}}/>);
 expect(screen.getByText('最近仍有进度')).toBeVisible();
 expect(screen.getByText('进度已恢复')).toBeVisible();
 expect(screen.getByText('Earlier stalled step')).toBeVisible();
});

test('startup monitoring cannot hide a newer stalled step', () => {
 render(<RunDiagnostics run={{...run,status:'running',diagnostic:{kind:'no_progress',message:'Stalled now',progress_state:'no_progress',timestamp:20},monitorStatus:{kind:'windows_historical_event',progress_state:'recent_progress',timestamp:1}}}/>);
 expect(screen.getByText('未观察到进度')).toBeVisible();
 expect(screen.queryByText('最近仍有进度')).not.toBeInTheDocument();
});

test('an old resume observation cannot hide a subsequent stalled step', () => {
 render(<RunDiagnostics run={{...run,status:'running',diagnostic:{kind:'no_progress',message:'Stalled again',progress_state:'no_progress',timestamp:30},monitorStatus:{kind:'progress_resumed',progress_state:'recent_progress',timestamp:20}}}/>);
 expect(screen.getByText('未观察到进度')).toBeVisible();
 expect(screen.queryByText('最近仍有进度')).not.toBeInTheDocument();
});

test('failed workers cannot imply ongoing progress from saved evidence', () => {
 render(<RunDiagnostics run={{...run,status:'failed',diagnostic:{kind:'training_exception',message:'injected CUDA error',progress_state:'recent_progress',timestamp:30}}}/>);
 expect(screen.getByText('训练进程已停止')).toBeVisible();
 expect(screen.queryByText('最近仍有进度')).not.toBeInTheDocument();
});

test('resumed training cannot clear an unavailable monitor', () => {
 render(<RunDiagnostics run={{...run,status:'running',diagnostic:{kind:'monitor_unavailable',message:'injected permission denied',timestamp:20},monitorStatus:{kind:'progress_resumed',progress_state:'recent_progress',timestamp:30}}}/>);
 expect(screen.getByText('监控不可用或不完整')).toBeVisible();
 expect(screen.getByText('需要关注')).toBeVisible();
 expect(screen.getByText('最近仍有进度')).toBeVisible();
 expect(screen.queryByText('进度已恢复')).not.toBeInTheDocument();
});

test('historical monitor start cannot imply healthy monitoring after a crash', () => {
 render(<RunDiagnostics run={{...run,status:'failed',monitorStatus:{kind:'windows_monitor_started'}}}/>);
 expect(screen.getByText('监控不完整')).toBeVisible();
 expect(screen.getByText('监控未完整结束，无法确认退出前后是否还有异常，请查看日志。')).toBeVisible();
});

test('reader recovery retains the timeout and incomplete coverage on an active run', () => {
 render(<RunDiagnostics run={{...run,status:'running',diagnostic:{kind:'monitor_incomplete',message:'injected read timeout',timestamp:20},monitorStatus:{kind:'windows_monitor_recovered',incomplete:true,timestamp:30}}}/>);
 expect(screen.getByText('Windows 事件读取已恢复；此前的不完整记录仍保留。')).toBeVisible();
 expect(screen.getByText('injected read timeout')).toBeVisible();
 expect(screen.getByText('监控曾读取失败或记录不完整，请查看原始诊断。')).toBeVisible();
 expect(screen.getByText('需要关注')).toBeVisible();
 expect(screen.queryByText('监控未完整结束，无法确认退出前后是否还有异常，请查看日志。')).not.toBeInTheDocument();
});

test('native process exit is separate from an unknown CUDA code', () => {
 render(<RunDiagnostics run={{...run,status:'failed',diagnostic:{kind:'process_exit',native_process_exit_code:-1073741819,message:'Training subprocess exited with code -1073741819'},monitorStatus:{kind:'monitor_incomplete',incomplete:true}}}/>);
 expect(screen.getByText('训练进程异常退出')).toBeVisible();
 expect(screen.getByText('-1073741819')).toBeVisible();
 expect(screen.getByText('监控未完整结束，无法确认退出前后是否还有异常，请查看日志。')).toBeVisible();
 expect(screen.getByText('CUDA 错误码')).toBeVisible();
});
