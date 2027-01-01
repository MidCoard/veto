import { FButton, FIcon } from '@focess/ui';
import { defineComponent, ref, type PropType, type VNode } from 'vue';
import { active, status, type Run } from './api';

import { useRecordList } from './recordList';
const time = new Intl.DateTimeFormat('zh-CN', {
  year:'numeric', month:'2-digit', day:'2-digit', hour:'2-digit', minute:'2-digit', second:'2-digit', hour12:false,
});

export default defineComponent({
  props: {
    runs: { type: Array as PropType<Run[]>, required: true },
    detail: { type: Function as PropType<(run: Run) => VNode>, required: true },
    expandFirst: Boolean,
  },
  setup(props) {
    const list = useRecordList<Run>('运行记录', '搜索任务、状态或运行编号', (run, needle) =>
      [run.name, run.profile, run.id, run.status, status[run.status]].some(value => value?.toLowerCase().includes(needle)));
    const selected = ref<string | null>();

    return () => {
      const { shown, toolbar, empty } = list.view(props.runs);
      const opened = selected.value === undefined && props.expandFirst ? shown[0]?.id : selected.value;
      return <div class="history">
        {toolbar}
        {!shown.length && <p class="empty">{empty}</p>}
        {shown.map(run => {
          const name = run.name || run.profile;
          const open = run.id === opened;
          const stamp = Date.parse(run.updated);
          const color = active.has(run.status) ? 'active' : run.status === 'completed' ? 'success' :
            run.status === 'failed' || run.status === 'interrupted' ? 'danger' : 'muted';
          const steps = run.progress.completed_step;
          return <article class="run-row" key={run.id}>
            <h3 aria-label={name}>
              <FButton variant="ghost" class="run-toggle" aria-expanded={open}
                onClick={() => {selected.value = open ? null : run.id;}}>
                <span class="run-summary">
                  <strong class="run-name" translate="no">{name}</strong>
                  <span class="run-state" data-tone={color}>
                    <span>{status[run.status] || run.status}</span>{run.archived && <span class="muted">已归档</span>}
                  </span>
                  <span class="run-steps">{steps != null && steps.toLocaleString('zh-CN')+' 步'}</span>
                  <span class="run-date">{Number.isNaN(stamp) ? '时间未知' : time.format(stamp)}</span>
                  <FIcon name="down" class="run-chevron disclosure-chevron" aria-hidden="true"/>
                </span>
              </FButton>
            </h3>
            {open && props.detail(run)}
          </article>;
        })}
      </div>;
    };
  },
});
