import { FDisclosure, FIcon } from '@focess/ui';
import { defineComponent, type HTMLAttributes, type PropType } from 'vue';

export default defineComponent({
  inheritAttrs: false,
  props: {
    open: { type: Boolean, default: undefined },
    onToggle: Function as PropType<(event: Event) => void>,
    summary: String,
    summaryAttrs: Object as PropType<HTMLAttributes>,
  },
  setup(props, { attrs, slots }) {
    return () => <FDisclosure {...attrs} open={props.open} onToggle={props.onToggle} summaryAttrs={props.summaryAttrs} v-slots={{
      summary: () => <>
        {slots.summary ? <span class="disclosure-label">{slots.summary()}</span> : props.summary}
        <FIcon name="down" class="disclosure-chevron" aria-hidden="true"/>
      </>,
      default: slots.default,
    }}/>;
  },
});
