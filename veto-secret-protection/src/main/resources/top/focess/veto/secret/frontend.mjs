/** A revealed value belongs only to this mounted reference and its current owner. */
export function activate(host) {
  const { defineComponent, h, onBeforeUnmount, shallowRef, watch } = host.Vue;
  const { Button } = host.components;

  const SecretReference = defineComponent({
    name: 'SecretReference',
    props: ['reference', 'context'],
    setup(props) {
      const value = shallowRef(null);
      const pending = shallowRef(null);
      const failure = shallowRef(null);
      const copyStatus = shallowRef(null);
      let expiry;
      let copyTimer;
      let copyGeneration = 0;

      async function copyReference() {
        const marker = '[SECRET_REF:' + props.reference + ']';
        const generation = ++copyGeneration;
        let copied;
        try {
          await navigator.clipboard.writeText(marker);
          copied = true;
        } catch {
          copied = false;
        }
        if (host.signal.aborted || generation !== copyGeneration) return;
        clearTimeout(copyTimer);
        copyStatus.value = copied ? 'copied' : marker;
        copyTimer = setTimeout(() => { copyStatus.value = null; }, copied ? 2000 : 30000);
      }

      function reset() {
        copyGeneration++;
        clearTimeout(expiry);
        clearTimeout(copyTimer);
        copyStatus.value = null;
        pending.value?.abort();
        pending.value = null;
        value.value = null;
        failure.value = null;
      }

      function hideWhenHidden() {
        if (document.visibilityState === 'hidden') reset();
      }

      watch(
        [() => props.reference, () => props.context.session, () => props.context.agent],
        reset,
        { flush: 'sync' },
      );
      document.addEventListener('visibilitychange', hideWhenHidden);
      host.signal.addEventListener('abort', reset);
      onBeforeUnmount(() => {
        reset();
        document.removeEventListener('visibilitychange', hideWhenHidden);
        host.signal.removeEventListener('abort', reset);
      });

      async function show() {
        if (pending.value || host.signal.aborted || document.visibilityState === 'hidden') return;
        const request = new AbortController();
        pending.value = request;
        failure.value = null;
        try {
          const result = await props.context.invoke('show', { reference: props.reference }, request.signal);
          if (request.signal.aborted || document.visibilityState === 'hidden') return;
          if (typeof result === 'string') {
            value.value = result;
            expiry = setTimeout(reset, 30000);
          } else {
            failure.value = 'expired';
          }
        } catch {
          if (!request.signal.aborted) failure.value = 'unavailable';
        } finally {
          if (pending.value === request) pending.value = null;
        }
      }

      return () => {
        const zh = props.context.locale === 'zh-CN';
        const busy = pending.value !== null;
        const masked = value.value === null;
        const label = busy
          ? (zh ? '取消' : 'Cancel')
          : masked ? (zh ? '显示' : 'Show') : (zh ? '隐藏' : 'Hide');
        const message = failure.value === 'expired'
          ? (zh ? '已过期或不可用' : 'Expired or unavailable')
          : (zh ? '无法加载，请重试。' : 'Could not load. Try again.');
        return h('span', {
          'aria-busy': busy,
          'data-plugin-view': 'secret-reference',
          class: 'veto-plugin-inline',
          onKeydown: event => { if (event.key === 'Escape') reset(); },
        }, [
          h('span', { class: 'veto-plugin-text' }, value.value ?? '••••••••'),
          h(Button, { variant: 'ghost', size: 'sm', onClick: busy || !masked ? reset : show }, () => label),
          /^cred_[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}$/.test(props.reference)
            && h(Button, { variant: 'ghost', size: 'sm', onClick: copyReference }, () => zh ? '复制引用' : 'Copy reference'),
          copyStatus.value && h('span', { role: 'status', style: { overflowWrap: 'anywhere' } },
            copyStatus.value === 'copied' ? (zh ? '引用已复制' : 'Reference copied') : copyStatus.value),
          busy && h('span', { role: 'status', class: 'sr-only' }, zh ? '加载中…' : 'Loading…'),
          failure.value && h('span', { role: 'alert', class: 'text-verdict' }, message),
        ]);
      };
    },
  });
  host.registerReferenceRenderer('SECRET_REF', SecretReference);
}
