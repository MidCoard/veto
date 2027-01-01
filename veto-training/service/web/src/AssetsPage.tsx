import { FAlert, FButton, FDialog, FDisclosure, FTag } from '@focess/ui';
import { defineComponent, shallowRef, ref, type PropType } from 'vue';
import ModelSources from './ModelSources';
import { action, type Asset, type Snapshot } from './api';
import { storageSize } from './storageSize';

const formatLabels: Record<string, string> = {
  huggingface: 'Hugging Face', gguf: 'GGUF', unknown: '未识别',
};

export default defineComponent({
  props: {
    snapshot: { type: Object as PropType<Snapshot>, required: true },
    disabled: { type: Boolean, required: true },
    onRefresh: { type: Function as PropType<() => Promise<void>>, required: true },
  },
  setup(props) {
    const error = ref('');
    const pending = ref(false);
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
      return (
        <section key={asset.id} class="panel stack">
          <div class="section-head item-head">
            <h3 class="grow" translate="no">{asset.name}</h3>
            <FButton size="sm" variant="ghost" class="danger-text" disabled={props.disabled || pending.value} onClick={() => {
              error.value = '';
              removal.value = { asset, revision: props.snapshot.revision };
            }}>移除模型</FButton>
          </div>
          <small class="resource-path" translate="no">{asset.path}</small>
          <div class="row">
            <FTag color="primary">{formatLabels[asset.format] || asset.format}</FTag>
            {asset.available && <FTag color={asset.trainable ? 'success' : 'muted'}>{asset.trainable ? '可训练' : '仅推理'}</FTag>}
            {asset.bytes !== null && <small class="muted">{storageSize(asset.bytes)}</small>}
            {!asset.available && <FTag color="danger">路径不可用</FTag>}
          </div>
          {(asset.tasks.length > 0 || asset.runs.length > 0) &&
            <FDisclosure summary={`${asset.tasks.length} 个任务 · ${asset.runs.length} 次运行`}>
              <ul>
                {asset.tasks.map((name, index) => <li key={`task-${index}`}>任务：{name}</li>)}
                {asset.runs.map(id => <li key={`run-${id}`}>运行：{id}</li>)}
              </ul>
            </FDisclosure>}
        </section>
      );
    }

    return () => {
      const entries = props.snapshot.assets.filter(asset => asset.kind === 'model');
      const selected = removal.value?.asset;
      return (
        <>
          <ModelSources snapshot={props.snapshot} disabled={props.disabled} onRefresh={props.onRefresh} />
          {entries.length ? entries.map(modelRow) : <p class="panel empty">暂无已登记模型</p>}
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
