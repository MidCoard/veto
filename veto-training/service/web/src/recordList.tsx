import { FInput, FPageControls } from '@focess/ui';
import { defineComponent, ref, watch, type PropType, type VNodeChild } from 'vue';

export const pageSize = 6;
const count = new Intl.NumberFormat('zh-CN');

export const RecordPager = defineComponent({
  props: {
    label: {type: String, required: true},
    page: {type: Number, required: true},
    size: {type: Number, required: true},
    total: {type: Number, required: true},
    disabled: Boolean,
    onPage: {type: Function as PropType<(page: number) => void>, required: true},
  },
  setup(props) {
    const draft = ref<string>();
    watch(() => props.page, () => { draft.value = undefined; });
    return () => {
      const pages = Math.ceil(props.total / props.size);
      if (pages <= 1) return null;
      const start = (props.page - 1) * props.size;
      const end = Math.min(start + props.size, props.total);
      const range = start + 1 === end ? count.format(end) : count.format(start + 1) + '–' + count.format(end);
      return <div class="record-pager">
        <span class="muted" role="status">{range} / {count.format(props.total)}</span>
        <FPageControls label={props.label+'分页'} previousLabel="上一页" nextLabel="下一页"
          hasPrevious={!props.disabled && props.page > 1} hasNext={!props.disabled && props.page < pages}
          onPrevious={() => props.onPage(props.page - 1)} onNext={() => props.onPage(props.page + 1)}>
          {pages > 2 && <span class="page-number">
            <FInput label={props.label+'页码'} srOnlyLabel type="text" inputmode="numeric" enterkeyhint="go"
              size="sm" autocomplete="off" title={'输入页码，按回车跳转（1–'+pages+'）'} disabled={props.disabled}
              modelValue={draft.value ?? String(props.page)}
              onFocus={event => (event.target as HTMLInputElement).select()}
              onUpdate:modelValue={value => { draft.value = value; }}
              onBlur={() => { draft.value = undefined; }}
              onKeydown={event => {
                if (event.key !== 'Enter' || event.isComposing) return;
                event.preventDefault();
                const target = Number(draft.value?.trim());
                if (Number.isSafeInteger(target) && target >= 1 && target <= pages) props.onPage(target);
                draft.value = undefined;
                (event.target as HTMLInputElement).select();
              }}/>
            <span class="muted">/ {count.format(pages)}</span>
          </span>}
        </FPageControls>
      </div>;
    };
  },
});

export function useRecordList<T>(label: string, placeholder: string, matches: (item: T, needle: string) => boolean) {
  const query = ref('');
  const page = ref(0);

  function showIndex(index: number) {
    query.value = '';
    page.value = Math.max(0, Math.floor(index / pageSize));
  }

  function showLast(items: T[]) {
    showIndex(items.length - 1);
  }

  function view(items: readonly T[]) {
    const needle = query.value.trim().toLowerCase();
    const filtered = needle ? items.filter(item => matches(item, needle)) : items;
    const current = Math.min(page.value, Math.max(0, Math.ceil(filtered.length / pageSize) - 1));
    const start = current * pageSize;
    const shown = filtered.slice(start, start + pageSize);
    const toolbar = (items.length > pageSize || query.value) && <div class="list-bar section-head">
      <FInput type="search" label={'查找' + label} srOnlyLabel placeholder={placeholder} size="sm" modelValue={query.value}
        onKeydown={event => { if (event.key === 'Enter' && !event.isComposing) event.preventDefault(); }}
        onUpdate:modelValue={value => {query.value = value; page.value = 0;}}/>
      {filtered.length > pageSize
        ? <RecordPager label={label} page={current + 1} size={pageSize} total={filtered.length} onPage={value => {page.value = value - 1;}}/>
        : filtered.length > 0 && <span class="muted" role="status">{filtered.length} 项</span>}
    </div>;
    return { shown, toolbar, empty: needle ? '没有匹配的' + label : '暂无' + label };
  }
  return {view, showLast, showIndex};
}

export function recordCollection<T>(label: string, placeholder: string, matches: (item: T, term: string) => boolean) {
  return defineComponent({
    props: {
      items: {type: Array as PropType<readonly T[]>, required: true},
      render: {type: Function as PropType<(items: readonly T[]) => VNodeChild>, required: true},
    },
    setup(props) {
      const list = useRecordList(label, placeholder, matches);
      return () => {
        const {toolbar, shown, empty} = list.view(props.items);
        return <>{toolbar}{shown.length ? props.render(shown) : <p class="empty">{empty}</p>}</>;
      };
    },
  });
}

const names = new Intl.Collator('zh-CN', {numeric: true});
type NamedEntry = {name: string; id: string};

export function byName(a: NamedEntry, b: NamedEntry) {
  return names.compare(a.name, b.name) || a.id.localeCompare(b.id);
}

export const textMatches = (value: string, term: string) => value.toLowerCase().includes(term);
