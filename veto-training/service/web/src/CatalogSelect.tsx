import { FButton, FIcon, FPopover, FSelect } from '@focess/ui';
import { computed, defineComponent, useId, type PropType } from 'vue';
import { pageSize, useRecordList } from './recordList';

type Choice = { value: string; label: string; path?: string };

export default defineComponent({
  inheritAttrs: false,
  props: {
    id: String, label: {type: String, required: true}, srOnlyLabel: Boolean,
    name: String, placeholder: String, disabled: Boolean,
    modelValue: {type: String, required: true},
    options: {type: Array as PropType<Choice[]>, required: true},
  },
  emits: {'update:modelValue': (_value: string) => true},
  setup(props, {attrs, slots, emit}) {
    const labelId = useId();
    const valueId = useId();
    const duplicates = computed(() => {
      const seen = new Set<string>(), repeated = new Set<string>();
      for (const {label} of props.options) {
        if (seen.has(label)) repeated.add(label);
        seen.add(label);
      }
      return repeated;
    });
    function display(option: Choice, compact: boolean) {
      const render = compact ? slots.value : slots.option;
      const detail = duplicates.value.has(option.label) ? option.path ?? option.value : '';
      const text = render ? render({option}) : option.label;
      return detail && (compact || !option.path || !render)
        ? <span class="choice-details">{text}<small class="resource-path" translate="no">{detail}</small></span>
        : text;
    }
    const select = (value: string) => emit('update:modelValue', value);
    return () => {
      if (props.options.length <= pageSize) return <FSelect {...props} {...attrs} onUpdate:modelValue={select}
        v-slots={{value: ({option}: {option: Choice}) => display(option, true),
          option: ({option}: {option: Choice}) => display(option, false)}}/>;
      const current = props.options.find(item => item.value === props.modelValue);
      return <div class="catalog-choice">
        <span id={labelId} class={props.srOnlyLabel ? 'sr-only' : undefined}>{props.label}</span>
        <FPopover label={props.label} consumeOutsidePress v-slots={{
          trigger: () => <FButton {...attrs} variant="secondary" type="button" id={props.id}
            class="choice-trigger" disabled={props.disabled} aria-labelledby={labelId}
            aria-describedby={[valueId, attrs['aria-describedby']].filter(Boolean).join(' ')}>
            <span id={valueId}>{current ? display(current, true) : props.placeholder ?? '请选择'}</span>
            <FIcon name="down" aria-hidden="true"/>
          </FButton>,
          default: ({close}: {close: () => void}) => <ChoiceList label={props.label} options={props.options}
            modelValue={props.modelValue} onSelect={value => { if (!props.disabled) select(value); close(); }}
            v-slots={{default: (option: Choice) => display(option, false)}}/>,
        }}/>
      </div>;
    };
  },
});

const ChoiceList = defineComponent({
  props: {
    label: {type: String, required: true},
    modelValue: {type: String, required: true},
    options: {type: Array as PropType<Choice[]>, required: true},
    onSelect: {type: Function as PropType<(value: string) => void>, required: true},
  },
  setup(props, {slots}) {
    const list = useRecordList<Choice>(props.label, '搜索'+props.label, (item, term) =>
      [item.label, item.value, item.path].some(field => field?.toLowerCase().includes(term)));
    list.showIndex(props.options.findIndex(item => item.value === props.modelValue));
    return () => {
      const {toolbar, shown, empty} = list.view(props.options);
      return <div class="choice-list">
        {toolbar}
        {shown.length ? shown.map(option => <FButton key={option.value} variant="ghost" type="button"
          aria-pressed={option.value === props.modelValue} onClick={() => props.onSelect(option.value)}>
          {slots.default?.(option)}
        </FButton>) : <p class="empty" role="status">{empty}</p>}
      </div>;
    };
  },
});
