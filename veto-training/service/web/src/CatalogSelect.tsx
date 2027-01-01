import { FButton, FIcon, FPopover, FSelect } from '@focess/ui';
import { defineComponent, useId, watch, type PropType } from 'vue';
import { readPage } from './pageApi';
import { usePage, type Loader, type PageQuery } from './browse';

export type Choice = { value: string; label: string; path?: string; duplicateName?: boolean };
type List = ReturnType<typeof usePage<unknown>>;

export default defineComponent({
  inheritAttrs: false,
  props: {
    id: String, label: {type: String, required: true}, srOnlyLabel: Boolean,
    name: String, placeholder: String, disabled: Boolean,
    modelValue: {type: String, required: true},
    list: Object as PropType<List>,
    format: Function as PropType<{map(item: unknown): Choice}['map']>,
    source: Object as PropType<PageQuery>,
    loader: Function as PropType<Loader<Choice>>,
    reloadKey: String,
  },
  emits: {'update:modelValue': (_value: string) => true},
  setup(props, {attrs, slots, emit}) {
    const labelId = useId();
    const valueId = useId();
    const list = props.list ?? usePage<Choice>(props.label, () => props.source && {
      ...props.source, selected: props.modelValue || props.source.selected,
    }, (request, signal) => (props.loader ?? readPage<Choice>)(request, signal));
    watch(() => props.reloadKey, () => {list.reset(); void list.reload();});
    function display(option: Choice, compact: boolean) {
      const render = compact ? slots.value : slots.option;
      const detail = option.duplicateName ? option.path ?? option.value : '';
      const text = render ? render({option}) : option.label;
      return detail && (compact || !option.path || !render)
        ? <span class="choice-details">{text}<small class="resource-path" translate="no">{detail}</small></span>
        : text;
    }
    const select = (value: string) => emit('update:modelValue', value);
    return () => {
      const data = list.data.value;
      if (list.error.value) return <div>{props.label}{list.toolbar('搜索'+props.label)}</div>;
      const format = props.format ?? ((value: unknown) => value as Choice);
      const options = data?.items.map(format) ?? [];
      const selected = data?.selected ? format(data.selected) : undefined;
      const current = options.find(option => option.value === props.modelValue)
        ?? (selected?.value === props.modelValue ? selected : undefined);
      if (!data || (data.count <= data.size && !list.query.value)) return <FSelect
        label={props.label} srOnlyLabel={props.srOnlyLabel} id={props.id} name={props.name}
        disabled={props.disabled || !data} placeholder={props.placeholder} modelValue={props.modelValue}
        options={options} {...attrs} onUpdate:modelValue={select}
        v-slots={{value: ({option}: {option: Choice}) => display(option, true),
          option: ({option}: {option: Choice}) => display(option, false)}}/>;
      return <div class="catalog-choice">
        <span id={labelId} class={props.srOnlyLabel ? 'sr-only' : undefined}>{props.label}</span>
        <FPopover label={props.label} consumeOutsidePress v-slots={{
          trigger: () => <FButton {...attrs} variant="secondary" type="button" id={props.id}
            class="choice-trigger" disabled={props.disabled} aria-labelledby={labelId}
            aria-describedby={[valueId, attrs['aria-describedby']].filter(Boolean).join(' ')}>
            <span id={valueId}>{current ? display(current, true) : props.placeholder ?? '请选择'}</span>
            <FIcon name="down" aria-hidden="true"/>
          </FButton>,
          default: ({close}: {close: () => void}) => <ChoiceList label={props.label} list={list} options={options}
            modelValue={props.modelValue} onSelect={value => { if (!props.disabled) select(value); close(); }}
            v-slots={{default: (option: Choice) => display(option, false)}}/>,
        }}/>
      </div>;
    };
  },
});

const ChoiceList = defineComponent({
  props: {
    list: {type: Object as PropType<List>, required: true},
    label: {type: String, required: true},
    modelValue: {type: String, required: true},
    options: {type: Array as PropType<Choice[]>, required: true},
    onSelect: {type: Function as PropType<(value: string) => void>, required: true},
  },
  setup(props, {slots}) {
    props.list.reset(props.list.data.value?.selectedPage ?? 1);
    return () => {
      const {toolbar, empty} = props.list.view('搜索'+props.label);
      const shown = props.options;
      return <div class="choice-list">
        {toolbar}
        {shown.length ? shown.map(option => <FButton key={option.value} variant="ghost" type="button" disabled={props.list.loading.value}
          aria-pressed={option.value === props.modelValue} onClick={() => props.onSelect(option.value)}>
          {slots.default?.(option)}
        </FButton>) : empty && <p class="empty" role="status">{empty}</p>}
      </div>;
    };
  },
});
