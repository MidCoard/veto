import {FAlert, FButton, FCheckbox, FCombobox, FDialog, FInput, FProgress, FSelect, FTag} from '@focess/ui';
import SampleCounts from './SampleCounts';
import TrainerDisclosure from './TrainerDisclosure';
import {computed, defineComponent, nextTick, onMounted, onUnmounted, ref, shallowRef, useId, watch} from 'vue';
import {pageNavigation} from './pageApi';
import {RecordPager} from './recordList';
import {action, formats, readActionResponse, type Dataset, type Snapshot} from './api';
import {RecordEditor, RecordView, type Sample} from './SampleRecord';
import BulkToolsDialog, {loadToolGroups, type ToolGroup, type ToolGroupPage} from './BulkToolsDialog';
import {usePage, type PageQuery, type RecordPage as BrowsePage} from './browse';
import type {Choice} from './CatalogSelect';
import DeriveDatasetDialog from './DeriveDatasetDialog';
import './dataset.css';

const splitOptions = [
  {value: 'train', label: '训练'},
  {value: 'validation', label: '验证'},
  {value: 'test', label: '测试'},
];
const allSplits = 'all';
const filterOptions = [{value: allSplits, label: '全部'}, ...splitOptions];
const formatOptions = (['instruction', 'native_tools'] as const).map(value => ({value, label: formats[value]}));
const count = new Intl.NumberFormat('zh-CN');
const pageSize = 20;
const noPaths: readonly string[] = [];
type Row = {id: string; name: string; split: string; enabled: boolean; records: number};
type Page = {cursor?: string | null; rows: Row[]; total: number; counts: Record<string, number>; disabled: number; revision: number};
type RecordPage = {name: string; record: Sample; index: number; total: number; split: string; enabled: boolean};
type DatasetEntry = Dataset & {duplicateName?: boolean};
const titles = {
  create: '新建数据集', edit: '新增样本', import: '导入 JSONL 文件', record: '样本', delete: '永久删除此文件？',
  rename: '重命名数据集', archive: '归档此数据集？', restore_dataset: '恢复此数据集？', purge: '永久删除数据集？',
};
type View = keyof typeof titles;
type Props = {snapshot: Snapshot; disabled: boolean; onRefresh: () => Promise<void>};

export default defineComponent((props: Props) => {
  const selected = ref('');
  const archived = ref(false);
  const upload = shallowRef<File>();
  const data = shallowRef<Page>();
  const fileNavigation = pageNavigation();
  const query = ref('');
  const filter = ref('');
  const page = ref(0);
  const loading = ref(false);
  const pending = ref(false);
  const error = ref('');
  const dialog = ref<View>();
  const purgeTarget = shallowRef<{id: string; name: string; revision: number; serviceRevision: number}>();
  const cleanupNotice = ref('');

  const name = ref('');
  const format = ref('instruction');
  const recordPage = shallowRef<RecordPage>();
  const recordRow = shallowRef<Row>();
  const sample = ref('');
  const fileIdPrefix = useId();
  const split = ref('train');
  const path = ref('');
  const draft = shallowRef<Sample>({});
  const originalDraft = shallowRef<Sample>({});
  const draftValid = ref(true);
  const useAllTools = ref(false);
  const editing = ref(false);
  const recordNumber = ref('');
  const saved = ref(false);
  const dirty = ref(false);
  const discard = ref<'close' | 'view'>();
  const bulkMode = ref<'edit' | 'create'>();
  const deriveSource = shallowRef<{id: string; name: string; trigger: HTMLElement | null}>();
  const activeList = usePage<DatasetEntry>('数据集', () => archived.value ? undefined : {kind: 'datasets', selected: selected.value});
  const archivedList = usePage<DatasetEntry>('归档数据集', () => archived.value ? {kind: 'datasets', archived: true, selected: selected.value} : undefined);
  const catalog = computed(() => archived.value ? archivedList : activeList);
  const dataset = computed(() => {
    const result = catalog.value.data.value;
    if (!selected.value || !result) return undefined;
    return result.selected?.id === selected.value ? result.selected : result.items.find(item => item.id === selected.value);
  });
  const importPaths = usePage<string>('已登记的文件路径', () => dialog.value === 'import' && !upload.value ? {kind: 'paths'} : undefined);
  const toolSource = computed(() => dataset.value?.format === 'native_tools'
    ? {kind: 'tool-groups', owner: selected.value} : undefined);
  const toolReferenceSource = computed(() => toolSource.value && {kind: 'tool-references', owner: selected.value});
  const definitions = usePage<ToolGroup>('工具定义', () => toolSource.value,
    (request, signal) => loadToolGroups(props.snapshot, request, signal));
  const overview = ref<HTMLElement>();
  const datasetHeading = ref<HTMLElement>();
  const busy = computed(() => pending.value || loading.value);
  const blocked = computed(() => props.disabled || busy.value);
  const fileToDelete = computed(() => data.value?.rows.find(item => item.id === sample.value));
  let fileRequest: AbortController | undefined;

  function loadToolReferences(request: PageQuery, signal: AbortSignal, exclude: readonly string[]): Promise<BrowsePage<Choice>> {
    const {owner, q, page, selected, cursor} = request;
    return action(props.snapshot, `datasets/${owner}/tool_groups`, {q, page, selected, cursor, mode: 'references', exclude}, signal);
  }

  async function selectDataset(id: string) {
    error.value = '';
    selected.value = id;
    filter.value = '';
    page.value = 0;
    query.value = '';
    await nextTick();
    if (!id) overview.value?.focus();
  }

  watch(() => dataset.value?.id, async id => {
    if (!id) return;
    await nextTick();
    if (id === selected.value) datasetHeading.value?.focus();
  });

  async function toggleArchive() {
    archived.value = !archived.value;
    await selectDataset('');
  }

  function closeDerivation() {
    const trigger = deriveSource.value?.trigger;
    deriveSource.value = undefined;
    void nextTick(() => { if (trigger?.isConnected) trigger.focus({preventScroll: true}); });
  }

  async function selectDerivedDataset(id: string) {
    deriveSource.value = undefined;
    pending.value = true;
    try {
      await props.onRefresh();
      archived.value = false;
      filter.value = '';
      await selectDataset(id);
    } finally {
      pending.value = false;
    }
  }

  async function load() {
    const id = selected.value;
    fileRequest?.abort();
    loading.value = !!id;
    if (!id) return;
    const request = new AbortController();
    fileRequest = request;
    error.value = '';
    try {
      const scope = JSON.stringify([id, query.value.trim(), filter.value]);
      const target = page.value;
      const cursor = fileNavigation.cursor(scope, target);
      const result = await action(props.snapshot, `datasets/${id}/browse`,
        {query: query.value.trim(), split: filter.value, page: target, cursor}, request.signal);
      if (request.signal.aborted) return;
      const lastPage = Math.max(0, Math.ceil(result.total / pageSize) - 1);
      if (page.value > lastPage) {
        page.value = lastPage;
      } else {
        fileNavigation.accept(scope, target, result.cursor);
        data.value = result;
      }
    } catch (cause) {
      if (!request.signal.aborted) {
        data.value = undefined;
        error.value = (cause as Error).message;
      }
    } finally {
      if (!request.signal.aborted) loading.value = false;
    }
  }

  watch(selected, () => {
    data.value = undefined;
    definitions.reset();
    recordRow.value = undefined;
    recordPage.value = undefined;
  }, {flush: 'sync'});
  watch([selected, query, filter, page], ([id, text, split], [priorId, priorText, priorSplit], cleanup) => {
    if (id && id === priorId && split === priorSplit && text !== priorText) {
      fileRequest?.abort();
      loading.value = true;
      const timer = window.setTimeout(load, 180);
      cleanup(() => window.clearTimeout(timer));
    } else void load();
  });

  function warn(event: BeforeUnloadEvent) {
    if (dirty.value) {
      event.preventDefault();
      event.returnValue = '';
    }
  }

  onMounted(() => window.addEventListener('beforeunload', warn));
  onUnmounted(() => {
    fileRequest?.abort();
    window.removeEventListener('beforeunload', warn);
  });

  function open(view: View) {
    dirty.value = false;
    error.value = '';
    discard.value = undefined;
    dialog.value = view;
  }

  function close() {
    if (pending.value) return;
    if (dirty.value) discard.value = 'close';
    else dialog.value = undefined;
  }

  function backToView() {
    if (dirty.value) discard.value = 'view';
    else editing.value = false;
  }

  function confirmDiscard() {
    const target = discard.value;
    discard.value = undefined;
    dirty.value = false;
    if (target === 'close') {
      dialog.value = undefined;
    } else {
      draft.value = recordPage.value?.record ?? {};
      draftValid.value = true;
      error.value = '';
      editing.value = false;
    }
  }

  async function uploadFile(file: File, revision: number) {
    if (file.size > 300_000_000) throw new Error('文件需要在 300 MB 以内。');
    const params = new URLSearchParams({split: split.value, datasetRevision: String(revision), name: file.name});
    const response = await fetch(`/api/datasets/${selected.value}/upload?${params}`, {
      method: 'POST', headers: {'X-Veto-CSRF': props.snapshot.csrf}, body: file, signal: AbortSignal.timeout(600000),
    });
    return readActionResponse(response, '上传失败');
  }

  function setRecord(record: RecordPage) {
    recordPage.value = record;
    draft.value = record.record;
    originalDraft.value = record.record;
    recordNumber.value = String(record.index + 1);
    draftValid.value = true;
    editing.value = false;
    dirty.value = false;
  }

  async function showRecord(row: Row, index: number, trigger?: HTMLButtonElement) {
    if (busy.value) return;
    pending.value = true;
    error.value = '';
    try {
      const record = await action(props.snapshot, `datasets/${selected.value}/record`, {sample: row.id, index});
      recordRow.value = row;
      sample.value = row.id;
      saved.value = false;
      setRecord(record);
    } catch (cause) {
      error.value = (cause as Error).message;
      return;
    } finally {
      pending.value = false;
    }
    if (trigger) {
      await nextTick();
      // The button was disabled during the request. Let FDialog see it as the active trigger.
      trigger.focus({preventScroll: true});
    }
    dialog.value = 'record';
  }

  function jumpToRecord(fromBlur = false) {
    const row = recordRow.value;
    const record = recordPage.value;
    if (!row || !record || recordNumber.value === String(record.index + 1)) return;
    const value = Number(recordNumber.value);
    if (/^\d+$/.test(recordNumber.value) && value >= 1 && value <= record.total) {
      void showRecord(row, value - 1);
    } else if (fromBlur) {
      recordNumber.value = String(record.index + 1);
      error.value = '';
    } else {
      error.value = `请输入 1 到 ${record.total} 的样本序号。`;
    }
  }

  async function purge() {
    const target = purgeTarget.value;
    if (!target || blocked.value) return;
    pending.value = true;
    error.value = '';
    try {
      const result = await action({...props.snapshot, revision: target.serviceRevision}, 'datasets/'+target.id+'/purge',
        {datasetRevision: target.revision, confirmed: true});
      if (result.deleted !== true && result.cleanupPending !== true) throw new Error('无法确认删除结果，请刷新列表。');
      cleanupNotice.value = result.cleanupPending ? result.message : '';
      dialog.value = undefined;
      purgeTarget.value = undefined;
      await selectDataset('');
      await props.onRefresh();
    } catch (cause) {
      error.value = (cause as Error).message;
    } finally {
      pending.value = false;
    }
  }

  async function mutate(operation: string, values: Record<string, unknown> = {}) {
    if (blocked.value || (operation !== 'create' && !data.value)) return;
    pending.value = true;
    error.value = '';
    try {
      const result = operation === 'import' && upload.value && data.value
        ? await uploadFile(upload.value, data.value.revision)
        : await action(props.snapshot, operation === 'create' ? 'datasets/create' : `datasets/${selected.value}/${operation}`,
          {datasetRevision: data.value?.revision, ...values});
      dirty.value = false;
      if (operation === 'update_record' && recordRow.value && recordPage.value) {
        const updated = await action(props.snapshot, `datasets/${selected.value}/record`,
          {sample: recordRow.value.id, index: recordPage.value.index});
        setRecord(updated);
        saved.value = true;
        await props.onRefresh();
        await load();
        return;
      }
      dialog.value = undefined;
      await props.onRefresh();
      if (operation === 'create') {
        archived.value = false;
        await selectDataset(result.id);
      } else if (operation === 'archive' || operation === 'restore_dataset') {
        await selectDataset('');
      } else {
        await load();
      }
    } catch (cause) {
      error.value = (cause as Error).message;
    } finally {
      pending.value = false;
    }
  }

  function submit() {
    const view = dialog.value;
    if (!view || (view === 'delete' && !fileToDelete.value)) return;
    switch (view) {
      case 'create': return void mutate(view, {name: name.value, format: format.value});
      case 'rename': return void mutate(view, {name: name.value});
      case 'import': return void mutate(view, {path: path.value, split: split.value});
      case 'edit': return void mutate('save', {record: draft.value, split: split.value, ...(useAllTools.value && {useAllTools: true})});
      case 'record': return void mutate('update_record', {sample: sample.value, index: recordPage.value?.index, record: draft.value});
      case 'delete': return void mutate(view, {sample: sample.value});
      case 'purge': return void purge();
      case 'archive':
      case 'restore_dataset': return void mutate(view);
    }
  }

  function fileRow(item: Row) {
    const nameId = `${fileIdPrefix}-file-${item.id}`;
    return <tr key={item.id} role="row">
      <th class="dataset-file" id={nameId} role="rowheader" scope="row" translate="no" title={item.name}>{item.name}</th>
      <td class="dataset-file-meta dataset-numeric" role="cell">
        <span class="dataset-column-label" aria-hidden="true">样本数</span>
        {count.format(item.records)}
      </td>
      <td class="dataset-file-meta" role="cell">
        <span class="dataset-column-label" aria-hidden="true">划分</span>
        <FSelect label={`${item.name} 的划分`} srOnlyLabel size="sm" modelValue={item.split} options={splitOptions} disabled={blocked.value || archived.value}
          onUpdate:modelValue={value => void mutate('split', {sample: item.id, split: value})}/>
      </td>
      <td class="dataset-file-meta" role="cell">
        <span class="dataset-column-label" aria-hidden="true">状态</span>
        <FTag color={item.enabled ? 'success' : 'muted'}>{item.enabled ? '已启用' : '已停用'}</FTag>
      </td>
      <td class="dataset-file-actions" role="cell"><div class="row">
        <FButton size="sm" variant="secondary" aria-describedby={nameId} disabled={busy.value} onClick={event => {
          if (event.currentTarget instanceof HTMLButtonElement) void showRecord(item, 0, event.currentTarget);
        }}>样本</FButton>
        <FButton size="sm" variant="ghost" aria-describedby={nameId} disabled={blocked.value || archived.value}
          onClick={() => void mutate('toggle', {sample: item.id, enabled: !item.enabled})}>{item.enabled ? '停用' : '启用'}</FButton>
        <FButton size="sm" variant="ghost" class="danger-text" aria-describedby={nameId} disabled={blocked.value || archived.value}
          onClick={() => { sample.value = item.id; open('delete'); }}>删除</FButton>
      </div></td>
    </tr>;
  }

  function changeDraft(value: Sample, valid: boolean) {
    draft.value = value;
    draftValid.value = valid;
    dirty.value = !valid || JSON.stringify(value) !== JSON.stringify(originalDraft.value)
      || (dialog.value === 'edit' && (split.value !== 'train' || (dataset.value?.format === 'native_tools' && !useAllTools.value)));
  }

  function newSample() {
    useAllTools.value = dataset.value?.format === 'native_tools';
    draft.value = useAllTools.value
      ? {messages: [{role: 'user', content: ''}, {role: 'assistant', content: ''}], tool_refs: []}
      : {instruction: '', output: ''};
    originalDraft.value = draft.value;
    draftValid.value = true;
    split.value = 'train';
    open('edit');
  }

  async function refreshBulk() {
    await props.onRefresh();
    await load();
  }

  const changeName = (value: string) => { name.value = value; dirty.value = true; };
  function changePath(value: string) {
    if (value === path.value) return;
    path.value = value;
    importPaths.query.value = value;
    dirty.value = true;
  }
  const takeFile = (event: Event) => {
    upload.value = (event.currentTarget as HTMLInputElement).files?.[0];
    changePath('');
    dirty.value = true;
  };

  return () => {
    const current = dataset.value;
    const browse = data.value;
    const list = catalog.value.view(archived.value ? '搜索归档数据集名称或编号' : '搜索数据集名称或编号');
    const tools = definitions.data.value as ToolGroupPage | undefined;
    const paths = importPaths.data.value;
    const record = recordPage.value;
    const row = recordRow.value;
    const view = dialog.value;
    const datasetFormat = current?.format || 'instruction';
    const source = deriveSource.value;
    const sourceRevision = source && current && current.id === source.id && !current.archived && !archived.value &&
      current.format === 'native_tools' ? current.revision : undefined;
    return (
      <section class="stack">
        <div class="section-head page-head">
          <h2>数据集</h2>
          <div class="row">
            <FButton variant="secondary" disabled={pending.value} onClick={() => void toggleArchive()}>
              {archived.value ? '返回数据集' : '查看归档'}
            </FButton>
            <FButton variant="primary" disabled={blocked.value} onClick={() => { name.value = ''; format.value = 'instruction'; open('create'); }}>
              新建数据集
            </FButton>
          </div>
        </div>
        {cleanupNotice.value && <FAlert tone="warning">{cleanupNotice.value}</FAlert>}
        {error.value && !view && <FAlert tone="danger" v-slots={{actions: () => current && !browse &&
          <FButton size="sm" variant="secondary" disabled={busy.value} onClick={() => void load()}>重试</FButton>}}>{error.value}</FAlert>}
        {!current && <section class="panel flush dataset-overview" aria-busy={catalog.value.loading.value}>
          <h3 ref={overview} tabindex={-1}>{archived.value ? '已归档数据集' : '可用数据集'}</h3>
          {list.toolbar}
          {list.shown.length ? <ul class="dataset-catalog">
            {list.shown.map(item => <li key={item.id}>
              <FButton variant="ghost" disabled={pending.value} aria-label={item.name}
                aria-describedby={`dataset-info-${item.id}`} onClick={() => void selectDataset(item.id)}>
                <strong translate="no">{item.name}</strong>
                <span class="muted" id={`dataset-info-${item.id}`}>
                  {item.duplicateName &&
                    <small class="dataset-id" translate="no">{item.id}</small>}
                  {formatOptions.find(option => option.value === item.format)?.label ?? item.format}
                </span>
              </FButton>
            </li>)}
          </ul> : list.empty && <p class="empty" role="status">{list.empty}</p>}
        </section>}
        {current && <>
          <div class="panel stack">
            <div class="section-head">
              <div class="grow">
                <h3 ref={datasetHeading} tabindex={-1} translate="no">{current.name}</h3>
                <p class="muted">{formatOptions.find(option => option.value === current.format)?.label ?? current.format}</p>
              </div>
              <FButton variant="secondary" disabled={pending.value} onClick={() => void selectDataset('')}>返回列表</FButton>
            </div>
            {archived.value ? <div class="row">
              <FButton variant="secondary" disabled={blocked.value || !browse} onClick={() => open('restore_dataset')}>恢复数据集</FButton>
              <FButton variant="ghost" class="danger-text" disabled={blocked.value || !browse || !current.archived}
                onClick={() => {
                  if (!browse) return;
                  purgeTarget.value = {id: current.id, name: current.name, revision: browse.revision, serviceRevision: props.snapshot.revision};
                  open('purge');
                }}>永久删除</FButton>
            </div> : <div class="row">
              <FButton variant="primary" disabled={blocked.value || !browse} onClick={newSample}>新增样本</FButton>
              <FButton variant="secondary" disabled={blocked.value || !browse}
                onClick={() => { upload.value = undefined; changePath(''); importPaths.reset(); split.value = 'train'; open('import'); }}>导入 JSONL</FButton>
              {current.format === 'native_tools' && !archived.value && !current.archived && <FButton variant="secondary"
                disabled={blocked.value || !browse} onClick={event => {
                  deriveSource.value = {id: current.id, name: current.name,
                    trigger: event.currentTarget instanceof HTMLElement ? event.currentTarget : null};
                }}>创建数据集副本</FButton>}
              <FButton variant="ghost" disabled={blocked.value || !browse} onClick={() => { name.value = current.name; open('rename'); }}>重命名</FButton>
              <FButton variant="ghost" disabled={blocked.value || !browse} onClick={() => open('archive')}>归档数据集</FButton>
            </div>}
          </div>
          {current.format === 'native_tools' && browse && <div class="panel dataset-tools stack">
            <div class="row">
              <div class="grow">
                <h3>工具定义</h3>
                {tools && <div class="muted inline-facts"><span>{count.format(tools.count)} 个定义</span>
                  <span>{count.format(tools.referenceCount)} 条引用</span></div>}
              </div>
              <FButton variant="secondary" disabled={blocked.value || archived.value} onClick={() => { bulkMode.value = 'create'; }}>添加定义</FButton>
              {!!tools?.count && <FButton variant="secondary" disabled={blocked.value || archived.value} onClick={() => { bulkMode.value = 'edit'; }}>编辑定义</FButton>}
            </div>
            {definitions.toolbar('搜索工具名称')}
            <div class="dataset-definitions" aria-busy={definitions.loading.value}>
              {!definitions.loading.value && tools?.total === 0 && <p class="empty" role="status">{definitions.query.value.trim() ? '没有匹配的工具定义' : '暂无工具定义'}</p>}
              {tools?.items.map(group => <TrainerDisclosure key={group.signature} summary={String(group.function.name || '未知工具')}>
                <pre translate="no">{JSON.stringify(group.function, null, 2)}</pre>
              </TrainerDisclosure>)}
            </div>
          </div>}
          <div class="grid-2">
            <FInput type="search" name="filename" autocomplete="off" spellcheck={false} label="搜索文件名" modelValue={query.value} disabled={pending.value}
              onUpdate:modelValue={value => { query.value = value; page.value = 0; }}/>
            <FSelect label="划分" modelValue={filter.value || allSplits} options={filterOptions} disabled={pending.value}
              onUpdate:modelValue={value => { filter.value = value === allSplits ? '' : value; page.value = 0; }}/>
          </div>
          {browse && <div class="muted inline-facts"><SampleCounts {...browse.counts} disabled={browse.disabled}/></div>}
          {busy.value && <FProgress aria-label="正在处理数据集"/>}
          <div class="panel stack" aria-busy={loading.value}>
            <div class="dataset-table-scroll" tabindex={0} role="region" aria-label="数据集文件表格">
              <table class="dataset-table" role="table" aria-label="数据集文件">
                <thead role="rowgroup"><tr role="row">
                  <th role="columnheader" scope="col">文件</th><th role="columnheader" scope="col">样本数</th>
                  <th role="columnheader" scope="col">划分</th><th role="columnheader" scope="col">状态</th><th role="columnheader" scope="col">操作</th>
                </tr></thead>
                <tbody role="rowgroup">{browse?.rows.map(fileRow)}</tbody>
              </table>
            </div>
            {browse && !browse.rows.length && !loading.value && <div class="muted">{query.value || filter.value ? '没有匹配的文件' : '暂无文件'}</div>}
            {browse && <RecordPager label="数据集文件" page={page.value + 1} size={pageSize}
              total={browse.total} disabled={busy.value} onPage={value => { page.value = value - 1; }}/>}
          </div>
        </>}
        <FDialog modelValue={!!view} title={view ? view === 'record' && editing.value ? '编辑样本' : titles[view] : undefined}
          closeLabel="关闭窗口" dismissible={!pending.value} class={view === 'record' || view === 'edit' ? 'dataset-dialog dataset-dialog-wide' : 'dataset-dialog'}
          {...{onCancel: (event: Event) => {
            event.preventDefault();
            if (discard.value) discard.value = undefined;
            else close();
          }}}
          onUpdate:modelValue={value => { if (!value) close(); }}
          v-slots={{
            actions: () => discard.value ? <>
              <FButton onClick={() => { discard.value = undefined; }}>继续编辑</FButton>
              <FButton variant="danger" onClick={confirmDiscard}>{discard.value === 'view' ? '放弃并返回查看' : '放弃并关闭'}</FButton>
            </> : view === 'record' ? <>
              {editing.value && <FButton disabled={pending.value} onClick={backToView}>返回</FButton>}
              <FButton disabled={pending.value} onClick={close}>关闭</FButton>
              {editing.value
                ? <FButton variant="primary" loading={pending.value} disabled={blocked.value || !draftValid.value} onClick={submit}>保存</FButton>
                : <FButton variant="primary" disabled={blocked.value || archived.value} onClick={() => {
                    draft.value = record?.record ?? {};
                    draftValid.value = true;
                    dirty.value = false;
                    saved.value = false;
                    editing.value = true;
                  }}>编辑</FButton>}
            </> : <>
              <FButton variant="secondary" autofocus={view === 'delete' || view === 'purge'} disabled={pending.value} onClick={close}>取消</FButton>
              <FButton variant={view === 'delete' || view === 'purge' ? 'danger' : 'primary'} loading={pending.value}
                disabled={blocked.value || ((view === 'create' || view === 'rename') && !name.value.trim())
                  || (view === 'import' && !path.value && !upload.value) || (view === 'edit' && !draftValid.value)
                  || (view === 'delete' && !fileToDelete.value)}
                onClick={submit}>{view === 'delete' || view === 'purge' ? '永久删除' : view === 'import' ? '导入' :
                  view === 'archive' ? '归档' : view === 'restore_dataset' ? '恢复' : '保存'}</FButton>
            </>,
          }}
        >
          <div class="stack">
            {view && error.value && <FAlert tone="danger">{error.value}</FAlert>}
            {discard.value && <FAlert tone="warning">放弃未保存的修改？</FAlert>}
            <div class="stack" hidden={!!discard.value}>
              {view === 'record' && record && row && <>
                <div class="row dataset-record-nav">
                  <strong class="grow dataset-file" translate="no">{record.name}</strong>
                  <FButton disabled={busy.value || editing.value || record.index === 0} onClick={() => void showRecord(row, record.index - 1)}>上一条</FButton>
                  <FInput class="dataset-record-number" type="number" min={1} max={record.total} step={1} aria-label="样本序号"
                    modelValue={recordNumber.value} disabled={busy.value || editing.value}
                    onUpdate:modelValue={value => { recordNumber.value = value; error.value = ''; }}
                    onKeydown={event => { if (event.key === 'Enter') jumpToRecord(); }}
                    onBlur={() => jumpToRecord(true)}/>
                  <span class="muted dataset-numeric">/ {record.total}</span>
                  <FButton disabled={busy.value || editing.value || record.index + 1 >= record.total} onClick={() => void showRecord(row, record.index + 1)}>下一条</FButton>
                </div>
                {saved.value && <FAlert tone="success">已保存到 {record.name}</FAlert>}
                {editing.value
                  ? <RecordEditor key={`${row.id}-${record.index}`} record={draft.value} format={datasetFormat}
                    toolSource={toolReferenceSource.value} loadToolReferences={loadToolReferences} onChange={changeDraft}/>
                  : <RecordView record={record.record} format={datasetFormat}/>}
              </>}
              {(view === 'rename' || view === 'create') && <FInput label="名称" modelValue={name.value} onUpdate:modelValue={changeName} disabled={pending.value || props.disabled}/>}
              {view === 'create' && <FSelect label="样本结构" modelValue={format.value} options={formatOptions} disabled={pending.value || props.disabled}
                onUpdate:modelValue={value => { format.value = value; dirty.value = true; }}/>}
              {view === 'import' && <label class="stack dataset-file">选择 JSONL 文件
                <input type="file" accept=".jsonl,.json" disabled={pending.value || props.disabled} onChange={takeFile}/>
              </label>}
              {view === 'import' && !upload.value && <FCombobox label="JSONL 文件路径" visibleLabel modelValue={path.value}
                options={importPaths.loading.value ? noPaths : paths?.items ?? noPaths}
                optionText={value => value} optionKey={value => value} onSelect={changePath} onUpdate:modelValue={changePath}
                clearLabel="清除文件路径" emptyLabel="没有匹配的文件" loadingLabel="正在读取文件…" disabled={pending.value || props.disabled}
                v-slots={{
                  empty: () => <p class="muted" role="status">{importPaths.loading.value ? '正在读取文件…'
                    : importPaths.error.value || '没有匹配的文件'}</p>,
                  footer: () => paths && <RecordPager label="已登记的文件路径" page={paths.page} size={paths.size}
                    total={paths.total} onPage={value => { importPaths.page.value = value; }}/>,
                }}
              />}
              {(view === 'edit' || view === 'import') && <FSelect label="数据划分" modelValue={split.value} options={splitOptions} disabled={pending.value || props.disabled}
                onUpdate:modelValue={value => {
                  split.value = value;
                  if (view === 'edit') changeDraft(draft.value, draftValid.value);
                  else dirty.value = true;
                }}/>}
              {view === 'edit' && <>
                {datasetFormat === 'native_tools' && <FCheckbox label="引用数据集中的所有工具" modelValue={useAllTools.value}
                  disabled={blocked.value} onUpdate:modelValue={value => {
                    useAllTools.value = value;
                    changeDraft(draft.value, draftValid.value);
                  }}/>}
                <RecordEditor record={draft.value} format={datasetFormat} useAllTools={useAllTools.value}
                  toolSource={toolReferenceSource.value} loadToolReferences={loadToolReferences} onChange={changeDraft}/>
              </>}
              {view === 'delete' && <>
                <strong class="dataset-file" translate="no">{fileToDelete.value?.name}</strong>
                <p>永久删除此文件及其中的样本。已有训练快照会保留。</p>
              </>}
              {view === 'archive' && <p>归档后，新任务无法选择此数据集。文件保留，可随时恢复。</p>}
              {view === 'restore_dataset' && <p>恢复后可继续编辑和使用「{current?.name}」。</p>}
              {view === 'purge' && <>
                <strong class="dataset-file" translate="no">{purgeTarget.value?.name}</strong>
                <code class="muted" translate="no">数据集编号 {purgeTarget.value?.id}</code>
                <p>将永久删除此数据集的样本、工具定义和导出快照。删除后无法恢复。</p>
                <p class="muted">外部导入源文件和独立保存的报告不受影响。</p>
              </>}
            </div>
          </div>
        </FDialog>
        {current && browse && bulkMode.value && <BulkToolsDialog key={`${selected.value}-${bulkMode.value}`}
          snapshot={props.snapshot} datasetId={selected.value} revision={browse.revision} disabled={props.disabled || archived.value}
          create={bulkMode.value === 'create'} onClose={() => { bulkMode.value = undefined; }} onComplete={refreshBulk}/>}
        {source && <DeriveDatasetDialog snapshot={props.snapshot} datasetId={source.id} datasetName={source.name} revision={sourceRevision}
          disabled={props.disabled} onClose={closeDerivation} onCreated={id => { void selectDerivedDataset(id); }}/>}
      </section>
    );
  };
}, {name: 'DatasetPage', props: ['snapshot', 'disabled', 'onRefresh']});
