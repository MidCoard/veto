import { FInput, FPageControls, FPagination } from '@focess/ui';
import { defineComponent, ref, watch, type PropType } from 'vue';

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
        <span class="muted" role="status">{range}，共 {count.format(props.total)} 条</span>
        {pages <= 5
          ? <FPagination aria-label={props.label+'分页'} pages={pages} modelValue={props.page}
              previousLabel="上一页" nextLabel="下一页" aria-disabled={props.disabled}
              onUpdate:modelValue={value => { if (!props.disabled) props.onPage(value); }}/>
          : <FPageControls label={props.label+'分页'} previousLabel="上一页" nextLabel="下一页"
          hasPrevious={!props.disabled && props.page > 1} hasNext={!props.disabled && props.page < pages}
          onPrevious={() => props.onPage(props.page - 1)} onNext={() => props.onPage(props.page + 1)}>
          <span class={['page-number', {'long-number': pages >= 10000}]}>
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
          </span>
        </FPageControls>}
      </div>;
    };
  },
});
