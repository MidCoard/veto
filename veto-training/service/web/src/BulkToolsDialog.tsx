import CatalogSelect from './CatalogSelect';
import {FAlert, FButton, FDialog, FInput, FProgress} from '@focess/ui';
import {computed, defineComponent, onUnmounted, ref, watch} from 'vue';
import {action, type Snapshot} from './api';
import type {Sample} from './SampleRecord';
import {optionFacts} from './optionFacts';

type Group = {signature: string; function: Sample; count: number};
type Job = {id: string; status: string; processed: number; total: number; updated: number; error?: string};
type Props = {
  snapshot: Snapshot;
  datasetId: string;
  revision: number;
  disabled: boolean;
  create?: boolean;
  onClose: () => void;
  onComplete: () => Promise<void>;
};

export default defineComponent((props: Props) => {
  const opener = document.activeElement;
  onUnmounted(() => {
    if (opener instanceof HTMLElement && opener.isConnected) opener.focus();
  });
  const groups = ref<Group[]>([]);
  const signature = ref('');
  const fn = ref<Sample>({});
  const parameters = ref('{}');
  const job = ref<Job>();
  const pending = ref(false);
  const error = ref('');
  const saved = ref(false);
  const running = computed(() => job.value?.status === 'running');
  const blocked = computed(() => props.disabled || pending.value || running.value);
  let completed = '';

  watch(() => [props.datasetId, props.create] as const, async ([datasetId, create], _, onCleanup) => {
    let active = true;
    onCleanup(() => { active = false; });
    error.value = '';
    saved.value = false;
    job.value = undefined;
    if (create) {
      const schema = {type: 'object', properties: {}, additionalProperties: false};
      groups.value = [];
      signature.value = 'new';
      fn.value = {name: '', description: '', parameters: schema};
      parameters.value = JSON.stringify(schema, null, 2);
      return;
    }

    pending.value = true;
    try {
      const result = await action(props.snapshot, `datasets/${datasetId}/tool_groups`);
      if (!active) return;
      groups.value = result.groups;
      signature.value = result.activeJob?.signature || result.groups[0]?.signature || '';
      job.value = result.activeJob;
    } catch (cause) {
      if (active) error.value = (cause as Error).message;
    } finally {
      if (active) pending.value = false;
    }
  }, {immediate: true});

  watch([signature, groups], () => {
    const group = groups.value.find(item => item.signature === signature.value);
    if (group) {
      fn.value = group.function;
      parameters.value = JSON.stringify(group.function.parameters ?? {}, null, 2);
    }
  });

  async function finish(next: Job) {
    if (next.status === 'completed' && completed !== next.id) {
      completed = next.id;
      await props.onComplete();
    }
  }

  watch(job, (current, _, onCleanup) => {
    if (current?.status !== 'running') return;
    let active = true;
    const timer = window.setTimeout(async () => {
      try {
        const next = await action(props.snapshot, `datasets/${props.datasetId}/bulk_status`, {job: current.id});
        if (active) {
          job.value = next;
          await finish(next);
        }
      } catch (cause) {
        if (active) error.value = (cause as Error).message;
      }
    }, 400);
    onCleanup(() => {
      active = false;
      window.clearTimeout(timer);
    });
  });

  async function start() {
    if (blocked.value) return;
    pending.value = true;
    error.value = '';
    try {
      const parsed: unknown = JSON.parse(parameters.value);
      if (!parsed || Array.isArray(parsed) || typeof parsed !== 'object') {
        throw new Error('参数结构必须是 JSON 对象。');
      }
      const values = {datasetRevision: props.revision, function: {...fn.value, parameters: parsed}};
      if (props.create) {
        await action(props.snapshot, `datasets/${props.datasetId}/add_tool`, values);
        await props.onComplete();
        saved.value = true;
      } else {
        const next = await action(props.snapshot, `datasets/${props.datasetId}/bulk_tools`, {...values, signature: signature.value});
        job.value = next;
        await finish(next);
      }
    } catch (cause) {
      error.value = (cause as Error).message;
    } finally {
      pending.value = false;
    }
  }

  return () => (
    <FDialog
      title={props.create ? '新建工具定义' : groups.value.length === 1 ? '编辑共享工具定义' : '编辑工具定义'}
      closeLabel="关闭窗口"
      modelValue={true}
      onUpdate:modelValue={open => { if (!open) props.onClose(); }}
      v-slots={{
        actions: () => <>
          <FButton variant="secondary" onClick={props.onClose}>关闭</FButton>
          <FButton
            variant="primary"
            loading={pending.value}
            disabled={blocked.value || (!props.create && !signature.value) || !String(fn.value.name || '').trim()}
            onClick={() => void start()}
          >{props.create ? '添加定义' : '保存定义'}</FButton>
        </>,
      }}
    >
      <div class="stack">
        {error.value && <FAlert tone="danger">{error.value}</FAlert>}
        {saved.value && <FAlert tone="success">已添加工具定义，现在可以在样本中引用。</FAlert>}
        {job.value?.status === 'completed' && <FAlert tone="success">已更新 {job.value.updated} 个工具定义。</FAlert>}
        {job.value?.status === 'failed' && <FAlert tone="danger">{job.value.error || '批量更新失败'}</FAlert>}
        {!props.create && groups.value.length > 1 && <CatalogSelect
          label="相同定义分组"
          modelValue={signature.value}
          options={groups.value.map(group => {
            const title = String(group.function.name);
            const detail = `${group.count.toLocaleString('zh-CN')} 个定义`;
            return {value: group.signature, label: `${title} ${detail}`, title, detail};
          })}
          v-slots={{option: optionFacts, value: optionFacts}}
          disabled={blocked.value}
          onUpdate:modelValue={value => { signature.value = value; }}
        />}
        <FInput
          label="工具名称"
          modelValue={String(fn.value.name ?? '')}
          disabled={!props.create || blocked.value}
          hint={props.create ? undefined : '工具名称用于样本引用，不能修改'}
          onUpdate:modelValue={name => { fn.value = {...fn.value, name}; }}
        />
        <FInput
          label="工具说明"
          type="textarea"
          rows={2}
          modelValue={String(fn.value.description ?? '')}
          disabled={blocked.value}
          onUpdate:modelValue={description => { fn.value = {...fn.value, description}; }}
        />
        <FInput
          class="dataset-schema-input"
          label="参数结构"
          aria-label="参数结构（JSON 对象）"
          type="textarea"
          autoGrow
          minRows={8}
          maxRows={16}
          spellcheck={false}
          modelValue={parameters.value}
          disabled={blocked.value}
          onUpdate:modelValue={value => { parameters.value = value; }}
        />
        {job.value && <div role="status">
          <FProgress aria-label="工具定义更新进度" value={job.value.processed} max={job.value.total || 1}/>
          <div class="muted inline-facts"><span>已处理 {job.value.processed} / {job.value.total} 项</span>
            <span>已更新 {job.value.updated} 个定义</span></div>
        </div>}
      </div>
    </FDialog>
  );
}, {name: 'BulkToolsDialog', props: ['snapshot', 'datasetId', 'revision', 'disabled', 'create', 'onClose', 'onComplete']});
