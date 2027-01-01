import { FAlert, FButton, FDialog, FInput, FProgress, FSelect, FTag } from '@focess/ui';
import TrainerDisclosure from './TrainerDisclosure';
import { computed, defineComponent, ref, useId, type PropType } from 'vue';
import { action, type Download, type Snapshot } from './api';
import { useRecordList } from './recordList';
import { storageSize } from './storageSize';

const labels: Record<string, string> = {
  discovering: '读取模型信息', downloading: '下载中', paused: '已暂停', failed: '下载失败', completed: '已下载',
};

export default defineComponent({
  props: {
    snapshot: { type: Object as PropType<Snapshot>, required: true },
    disabled: { type: Boolean, required: true },
    onRefresh: { type: Function as PropType<() => Promise<void>>, required: true },
  },
  setup(props, {slots}) {
    const history = useRecordList<Download>('下载记录', '搜索仓库、状态或下载编号', (item, term) =>
      [item.repo, item.id, item.status, labels[item.status]].some(field => field?.toLowerCase().includes(term)));
    const activeDownload = (item: Download) => item.status === 'discovering' || item.status === 'downloading';
    const open = ref(false);
    const source = ref('hub');
    const repo = ref('');
    const revision = ref('main');
    const token = ref('');
    const name = ref('');
    const path = ref('');
    const resume = ref('');
    const error = ref('');
    const pending = ref(false);
    const pausedDownload = ref('');
    const formId = useId();
    const hub = computed(() => !!resume.value || source.value === 'hub');
    const invalid = computed(() => !resume.value && (hub.value
      ? !repo.value.trim() || !revision.value.trim()
      : !name.value.trim() || !path.value.trim()));

    function add() {
      source.value = 'hub';
      resume.value = '';
      repo.value = '';
      revision.value = 'main';
      token.value = '';
      name.value = '';
      path.value = '';
      error.value = '';
      pausedDownload.value = '';
      open.value = true;
    }

    function resumeDownload(download: Download) {
      resume.value = download.id;
      repo.value = download.repo;
      token.value = '';
      error.value = '';
      pausedDownload.value = '';
      open.value = true;
    }

    function close() {
      if (pending.value) return;
      open.value = false;
      token.value = '';
      error.value = '';
    }

    async function submit(event: Event) {
      event.preventDefault();
      if (pending.value || props.disabled || invalid.value) return;
      pending.value = true;
      error.value = '';
      try {
        if (resume.value) {
          await action(props.snapshot, `downloads/${resume.value}/resume`, { token: token.value });
        } else if (hub.value) {
          await action(props.snapshot, 'downloads/create', {
            repo: repo.value, revisionName: revision.value, token: token.value,
          });
        } else {
          await action(props.snapshot, 'assets/create', { kind: 'model', name: name.value, path: path.value });
        }
        open.value = false;
        token.value = '';
        await props.onRefresh();
      } catch (cause) {
        error.value = cause instanceof Error ? cause.message : '无法添加模型';
      } finally {
        pending.value = false;
      }
    }

    async function pauseDownload(download: Download) {
      if (pending.value || props.disabled) return;
      pending.value = true;
      error.value = '';
      pausedDownload.value = download.id;
      try {
        await action(props.snapshot, `downloads/${download.id}/pause`);
        await props.onRefresh();
      } catch (cause) {
        error.value = cause instanceof Error ? cause.message : '无法暂停下载';
      } finally {
        pending.value = false;
      }
    }

    function downloadRow(download: Download) {
      const active = activeDownload(download);
      return (
        <section key={download.id} class={active ? "panel stack" : "record stack"}>
          <div class="section-head item-head">
            <h3 class="grow" translate="no">{download.repo}</h3>
            <FTag color={download.status === 'failed' ? 'danger' : 'muted'}>{labels[download.status] || download.status}</FTag>
          </div>
          {active && <FProgress aria-label="模型下载进度" value={download.total ? download.downloaded : undefined}
            max={download.total || undefined} />}
          {!!download.total && <small class="muted">{storageSize(download.downloaded)} / {storageSize(download.total)}</small>}
          {download.message && <FAlert tone="danger">{download.message}</FAlert>}
          {error.value && !open.value && pausedDownload.value === download.id && <FAlert tone="danger">{error.value}</FAlert>}
          {active && <div class="row"><FButton variant="secondary" disabled={props.disabled || pending.value}
            onClick={() => void pauseDownload(download)}>暂停下载</FButton></div>}
          {['paused', 'failed'].includes(download.status) &&
            <div class="row"><FButton variant="secondary" disabled={props.disabled || pending.value || props.snapshot.busy}
              onClick={() => resumeDownload(download)}>继续下载</FButton></div>}
        </section>
      );
    }

    function downloads() {
      const all = props.snapshot.downloads ?? [];
      const past = all.filter(item => !activeDownload(item));
      const {shown, toolbar, empty} = history.view(past);
      return <>
        {all.filter(activeDownload).map(downloadRow)}
        {slots.default?.()}
        {!!past.length && <>
          <h3>下载记录</h3>
          <div class="panel flush">
            {toolbar}
            {shown.length ? shown.map(downloadRow) : <p class="empty">{empty}</p>}
          </div>
        </>}
      </>;
    }

    return () => (
      <>
        <div class="section-head page-head">
          <h2>模型</h2>
          <FButton variant="primary" disabled={props.disabled || props.snapshot.busy || pending.value} onClick={add}>添加模型</FButton>
        </div>
        {downloads()}
        {error.value && !open.value && !props.snapshot.downloads?.some(download => download.id === pausedDownload.value) &&
          <FAlert tone="danger">{error.value}</FAlert>}
        <FDialog title={resume.value ? '继续下载' : '添加模型'} closeLabel="关闭" modelValue={open.value}
          dismissible={!pending.value} onUpdate:modelValue={value => { if (!value) close(); }}
          v-slots={{ actions: () => <>
            <FButton variant="secondary" disabled={pending.value} onClick={close}>取消</FButton>
            <FButton type="submit" form={formId} loading={pending.value} disabled={props.disabled || invalid.value}>
              {pending.value ? '提交中…' : resume.value ? '继续下载' : hub.value ? '下载模型' : '登记模型'}
            </FButton>
          </> }}>
          <form id={formId} class="stack" novalidate onSubmit={submit}>
            {error.value && open.value && <FAlert tone="danger">{error.value}</FAlert>}
            {!resume.value && <FSelect label="来源" modelValue={source.value} disabled={pending.value}
              options={[{ value: 'hub', label: 'Hugging Face' }, { value: 'local', label: '本地已有模型' }]}
              onUpdate:modelValue={value => { source.value = value; error.value = ''; }} />}
            {hub.value ? <>
              <FInput label="模型仓库" name="repo" placeholder="组织名/模型名…" autocomplete="off" spellcheck={false}
                modelValue={repo.value} disabled={pending.value || !!resume.value} onUpdate:modelValue={value => { repo.value = value; }} />
              {!resume.value && <FInput label="版本或提交" name="revisionName" autocomplete="off" spellcheck={false}
                modelValue={revision.value} disabled={pending.value} onUpdate:modelValue={value => { revision.value = value; }} />}
              {open.value && <TrainerDisclosure summary="私有或受限仓库">
                <FInput label="访问令牌" name="token" type="password" autocomplete="off" spellcheck={false}
                  modelValue={token.value} disabled={pending.value} onUpdate:modelValue={value => { token.value = value; }} />
              </TrainerDisclosure>}
            </> : <>
              <FInput label="名称" name="name" maxlength={80} autocomplete="off" modelValue={name.value} disabled={pending.value}
                onUpdate:modelValue={value => { name.value = value; }} />
              <FInput label="模型目录或 GGUF 文件" name="path" maxlength={1024} autocomplete="off" spellcheck={false}
                modelValue={path.value} disabled={pending.value} onUpdate:modelValue={value => { path.value = value; }} />
            </>}
          </form>
        </FDialog>
      </>
    );
  },
});
