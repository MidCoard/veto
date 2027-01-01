import { FAlert, FButton, FDialog, FIcon } from '@focess/ui';
import { defineComponent, shallowRef, ref, type PropType, type VNode } from 'vue';
import { recordCollection, textMatches, useRecordList } from './recordList';
import RunHistory from './RunHistory';
import ModelSources from './ModelSources';
import { action, type Asset, type Run, type Snapshot } from './api';
import { storageSize } from './storageSize';

const Tasks = recordCollection('关联任务', '搜索任务名称', textMatches);
const formatLabels: Record<string, string> = {
  huggingface: 'Hugging Face', gguf: 'GGUF', unknown: '未识别',
};

export default defineComponent({
  props: {
    detail: { type: Function as PropType<(run: Run) => VNode>, required: true },
    snapshot: { type: Object as PropType<Snapshot>, required: true },
    disabled: { type: Boolean, required: true },
    onRefresh: { type: Function as PropType<() => Promise<void>>, required: true },
  },
  setup(props) {
    const list = useRecordList<Asset>('模型', '搜索模型名称或路径', (asset, needle) =>
      asset.name.toLowerCase().includes(needle) || asset.path.toLowerCase().includes(needle));
    const error = ref('');
    const pending = ref(false);
    const expanded = ref<{id:string; section:'path'|'tasks'|'runs'}>();
    const removal = shallowRef<{ asset: Asset; revision: number }>();

    async function removeEntry() {
      if (!removal.value || pending.value || props.disabled) return;
      const { asset, revision } = removal.value;
      pending.value = true;
      error.value = '';
      try {
        await action({ ...props.snapshot, revision }, `assets/${asset.id}/remove`, { confirmed: true });
        await props.onRefresh();
        removal.value = undefined;
      } catch (cause) {
        error.value = cause instanceof Error ? cause.message : '移除失败';
      } finally {
        pending.value = false;
      }
    }

    function close() {
      if (!pending.value) removal.value = undefined;
    }

    function modelRow(asset: Asset) {
      const associated = new Set(asset.runs);
      const runs = props.snapshot.runs.filter(run => associated.has(run.id));
      const current = expanded.value?.id === asset.id ? expanded.value.section : undefined;
      const toggle = (section: 'path'|'tasks'|'runs', label: string, count?: number) =>
        <FButton size="sm" variant={current === section ? 'secondary' : 'ghost'}
          aria-expanded={current === section}
          onClick={() => { expanded.value = current === section ? undefined : {id:asset.id, section}; }}>
          <span>{label}</span>{count !== undefined && <>{' '}<span class="fact-count">{count.toLocaleString('zh-CN')}</span></>}
          <FIcon name="down" class="disclosure-chevron" aria-hidden="true"/>
        </FButton>;
      return (
        <section key={asset.id} class="record model-record">
          <div class="section-head item-head">
            <div class="grow">
              <h3 translate="no">{asset.name}</h3>
              <p class="metadata">
                <span>{formatLabels[asset.format] || asset.format}</span>
                <span class={!asset.available ? 'unavailable' : undefined}>
                  {!asset.available ? '路径不可用' : asset.trainable ? '可训练' : '仅推理'}
                </span>
                {asset.bytes != null && <span>{storageSize(asset.bytes)}</span>}
              </p>
            </div>
            <FButton size="sm" variant="ghost" class="danger-text" disabled={props.disabled || pending.value} onClick={() => {
              error.value = '';
              removal.value = { asset, revision: props.snapshot.revision };
            }}>移除模型</FButton>
          </div>
          <div class="row model-actions">
            {toggle('path','模型路径')}
            {!!asset.tasks.length && toggle('tasks','关联任务',asset.tasks.length)}
            {!!runs.length && toggle('runs','运行记录',runs.length)}
          </div>
          {current === 'path' && <code class="resource-path" translate="no">{asset.path}</code>}
          {current === 'tasks' && <Tasks items={asset.tasks} render={names =>
            <ul class="task-names">{names.map((name, index) => <li key={index} translate="no">{name}</li>)}</ul>}/>}
          {current === 'runs' && <RunHistory runs={runs} detail={props.detail}/>}
        </section>
      );
    }

    return () => {
      const entries = props.snapshot.assets.filter(asset => asset.kind === 'model');
      const {shown, toolbar, empty} = list.view(entries);
      const selected = removal.value?.asset;
      return (
        <>
          <ModelSources snapshot={props.snapshot} disabled={props.disabled} onRefresh={props.onRefresh}>
            <div class="panel flush record-list">
              {toolbar}
              {shown.length ? shown.map(modelRow) : <p class="empty">{entries.length ? empty : '暂无已登记模型'}</p>}
            </div>
          </ModelSources>
          <FDialog title="永久移除模型？" closeLabel="关闭" modelValue={!!selected} dismissible={!pending.value}
            onUpdate:modelValue={open => { if (!open) close(); }}
            v-slots={{ actions: () => <>
              <FButton variant="secondary" autofocus disabled={pending.value} onClick={close}>取消</FButton>
              <FButton variant="danger" loading={pending.value} disabled={props.disabled} onClick={() => void removeEntry()}>
                {pending.value ? '处理中…' : '永久移除模型'}
              </FButton>
            </> }}>
            <div class="stack">
              <strong>{selected?.name}</strong>
              <small class="resource-path" translate="no">{selected?.path}</small>
              <FAlert tone="warning">永久删除本地模型文件。已有运行记录会保留。</FAlert>
              {!!selected?.tasks.length && <p>以下任务需要重新选择模型：{selected.tasks.join('、')}。</p>}
              {error.value && <FAlert tone="danger">{error.value}</FAlert>}
            </div>
          </FDialog>
        </>
      );
    };
  },
});
