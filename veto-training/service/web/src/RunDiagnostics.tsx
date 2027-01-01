import { FAlert, FTag } from '@focess/ui';
import TrainerDisclosure from './TrainerDisclosure';
import type { Run } from './api';
import { active } from './api';


const progressLabels: Record<string, string> = {
  recent_progress: '最近仍有进度', slow_step: '步骤耗时较长', no_progress: '未观察到进度',
};

export default function RunDiagnostics({ run }: { run: Run }) {
  const event = run.diagnostic;
  const monitor = run.monitorStatus;
  const incomplete = monitor?.incomplete || (!!monitor && ['failed', 'interrupted'].includes(run.status) && monitor.kind !== 'monitor_ended');
  const incompleteMessage = active.has(run.status) ? '监控曾读取失败或记录不完整，请查看原始诊断。' : '监控未完整结束，无法确认退出前后是否还有异常，请查看日志。';
  const resumedAt = monitor?.kind === 'progress_resumed' ? monitor.discovered_at ?? monitor.timestamp : undefined;
  const diagnosticAt = event?.discovered_at ?? event?.timestamp;
  const resumed = resumedAt !== undefined && diagnosticAt !== undefined && resumedAt >= diagnosticAt;
  const progressRecord = event && !resumed ? event : monitor;
  const progressLabel = active.has(run.status) ? progressLabels[progressRecord?.progress_state || ''] || '进度状态未知' : '训练进程已停止';
  const secondsWithoutProgress = active.has(run.status) ? progressRecord?.seconds_without_progress : undefined;
  const unavailable = event?.kind === 'monitor_unavailable' || event?.kind === 'monitor_incomplete';
  const fields = event ? [
    ['阶段', event.phase], ['Optimizer step', event.optimizer_step],
    ['Micro-step', event.micro_step], ['样本 ID', event.sample_ids?.join(', ')],
    ['Token 长度', event.input_tokens], ['CUDA 错误码', event.cuda_error_code ?? '未知'],
    ...(event.kind === 'process_exit' ? [['进程退出码', event.native_process_exit_code ?? '未知']] : []),
  ] : [];

  if (!event && !incomplete && monitor?.kind !== 'windows_monitor_recovered') {
    return <p class="muted">{monitor ? '已保存的监控记录中没有告警。' : '暂无监控记录。'}</p>;
  }
  const recovered = resumed && active.has(run.status) && !unavailable && !incomplete;
  const label = event ? recovered ? '进度已恢复' : '需要关注' : incomplete ? '监控不完整' : monitor ? '监控记录已保存' : '暂无监控记录';
  return <section class="stack report" aria-label="运行诊断">
    <div class="section-head"><h4>运行诊断</h4><FTag color={event && recovered ? 'success' : event || incomplete ? 'danger' : 'muted'}>{label}</FTag></div>
    {event && incomplete && <p>{incompleteMessage}</p>}
    {active.has(run.status) && monitor?.kind === 'windows_monitor_recovered' && <p>Windows 事件读取已恢复；此前的不完整记录仍保留。</p>}
    {event ? <>
      <FAlert tone={unavailable || !['training_exception', 'process_exit'].includes(event.kind) ? 'warning' : 'danger'}>
        {event.kind === 'windows_driver_event' && !unavailable ?
          <p class="inline-facts" translate="no"><span>{event.provider}</span><span>Event {event.event_id}</span></p> :
          <p>{unavailable ? '监控不可用或不完整' : event.kind === 'process_exit' ? '训练进程异常退出' :
            event.kind === 'training_exception' ? event.exception_type || '训练异常' : progressLabels[event.kind] || event.kind}</p>}
        {event.message_status === 'unavailable' && <p>无法读取事件正文。可在原始诊断记录查看 XML。</p>}
        {(event.message || event.raw_event_data || event.attribution) && <p>{event.message || event.raw_event_data || event.attribution}</p>}
      </FAlert>
      {(progressLabels[event.kind] !== progressLabel || secondsWithoutProgress !== undefined) && <p class="inline-facts">
        <span>{progressLabel}</span>{secondsWithoutProgress !== undefined && <span>{Math.round(secondsWithoutProgress)} 秒未到达新进度边界</span>}
      </p>}
      <dl class="grid-2">{fields.map(([name, value])=><div key={String(name)}><dt>{name}</dt><dd>{value ?? '未知'}</dd></div>)}</dl>
      {event.kind === 'windows_driver_event' && <p>这是同期的驱动事件，训练异常原因仍待确认。</p>}
      <TrainerDisclosure summary="原始诊断记录"><pre>{JSON.stringify(event,null,2)}</pre></TrainerDisclosure>
    </> : <p>
      {incomplete && incompleteMessage}
    </p>}
  </section>;
}
