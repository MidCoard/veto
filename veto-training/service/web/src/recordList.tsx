import { FInput, FPageControls } from '@focess/ui';
import { ref } from 'vue';

const pageSize = 6;

export function useRecordList<T>(label: string, placeholder: string, matches: (item: T, needle: string) => boolean) {
  const query = ref('');
  const page = ref(0);

  function showLast(items: T[]) {
    query.value = '';
    page.value = Math.max(0, Math.ceil(items.length / pageSize) - 1);
  }

  function view(items: T[]) {
    const needle = query.value.trim().toLowerCase();
    const filtered = needle ? items.filter(item => matches(item, needle)) : items;
    const current = Math.min(page.value, Math.max(0, Math.ceil(filtered.length / pageSize) - 1));
    const start = current * pageSize;
    const shown = filtered.slice(start, start + pageSize);
    const toolbar = (items.length > pageSize || query.value) && <div class="list-bar section-head">
      <FInput type="search" label={'查找' + label} srOnlyLabel placeholder={placeholder} size="sm" modelValue={query.value}
        onUpdate:modelValue={value => {query.value = value; page.value = 0;}}/>
      {filtered.length > pageSize && <FPageControls label={label+'分页'} previousLabel="上一页" nextLabel="下一页"
        hasPrevious={current > 0} hasNext={start + pageSize < filtered.length}
        onPrevious={() => {page.value = current - 1;}} onNext={() => {page.value = current + 1;}}>
        <span class="muted">{start+1}–{start+shown.length} / {filtered.length}</span>
      </FPageControls>}
    </div>;
    return { shown, toolbar, empty: needle ? '没有匹配的' + label : '暂无' + label };
  }
  return {view, showLast};
}
