import { FButton, FInput, FSpinner } from '@focess/ui';
import { computed, defineComponent, inject, onScopeDispose, ref, shallowRef, watch,
  type InjectionKey, type PropType, type Ref, type VNodeChild } from 'vue';
import { pageNavigation, readPage, type PageQuery, type RecordPage } from './pageApi';
import { RecordPager } from './recordList';

export type { PageQuery, RecordPage };
export const refreshPages: InjectionKey<Ref<number>> = Symbol('refreshPages');
export type Loader<T> = (query: PageQuery, signal: AbortSignal) => Promise<RecordPage<T>>;

export function usePage<T>(label: string, source: () => PageQuery | undefined, load: Loader<T> = readPage,
                           refresh = inject(refreshPages, ref(0))) {
  const navigation = pageNavigation();
  const data = shallowRef<RecordPage<T>>();
  const loading = ref(false), error = ref('');
  const page = ref(1), query = ref('');
  const params = computed(() => {
    const base = source();
    return base && {...base, page: page.value, q: query.value.trim()};
  });
  let controller: AbortController | undefined;
  let timer: ReturnType<typeof setTimeout> | undefined;
  let scope: string | undefined;
  let previous: PageQuery | undefined;
  function cancel() {
    clearTimeout(timer);
    timer = undefined;
    controller?.abort();
  }
  onScopeDispose(cancel);
  async function reload() {
    cancel();
    const request = params.value;
    previous = request;
    if (!request) {
      data.value = undefined;
      loading.value = false;
      error.value = '';
      return;
    }
    controller = new AbortController();
    const {signal} = controller;
    loading.value = true;
    error.value = '';
    try {
      const key = JSON.stringify({...request, page: undefined});
      const cursor = navigation.cursor(key, request.page);
      const result = await load(cursor ? {...request, cursor} : request, signal);
      if (!signal.aborted) {
        navigation.accept(key, result.page, result.cursor);
        previous = {...request, page: result.page};
        page.value = result.page;
        data.value = result;
      }
    } catch (e) {
      if (!signal.aborted) {
        error.value = e instanceof Error ? e.message : '读取失败';
        data.value = undefined;
      }
    } finally {
      if (!signal.aborted) loading.value = false;
    }
  }
  function reset(target = 1) {
    query.value = '';
    page.value = target;
  }
  watch(query, () => { page.value = 1; }, {flush: 'sync'});
  watch([() => JSON.stringify(params.value), refresh], ([, tick], [, last]) => {
    const next = params.value;
    if (next && tick === last && !timer && JSON.stringify(next) === JSON.stringify(previous)) return;
    cancel();
    if (next) {
      const key = JSON.stringify([next.kind, next.owner, next.archived]);
      if (scope && scope !== key) {
        data.value = undefined;
        reset();
      }
      scope = key;
    }
    if (next && next.q && previous?.q !== next.q) {
      loading.value = true;
      timer = setTimeout(reload, 180);
    } else void reload();
  }, {immediate: true});
  function toolbar(placeholder: string) {
    const result = data.value;
    return <>
      {((result && result.count > result.size) || query.value) && <div class="list-bar section-head">
        <FInput type="search" label={'查找' + label} srOnlyLabel placeholder={placeholder} size="sm"
          modelValue={query.value} onUpdate:modelValue={value => {query.value = value;}}
          onKeydown={event => { if (event.key === 'Enter' && !event.isComposing) event.preventDefault(); }}/>
        {result && (result.total > result.size
          ? <RecordPager label={label} page={result.page} size={result.size} total={result.total}
              disabled={loading.value} onPage={value => {page.value = value;}}/>
          : result.total > 0 && <span class="muted" role="status">{result.total} 项</span>)}
      </div>}
      {error.value && <div class="row list-error" role="alert">{error.value} <FButton type="button" size="sm" onClick={reload}>重试</FButton></div>}
      {loading.value && !result && <div class="list-loading"><FSpinner size="sm" label={'正在加载' + label + '…'}/></div>}
    </>;
  }
  function view(placeholder: string) {
    return {shown: data.value?.items ?? [], toolbar: toolbar(placeholder),
      empty: !data.value || loading.value ? '' : query.value.trim() ? '没有匹配的' + label : '暂无' + label};
  }
  return {data, query, page, loading, error, reload, toolbar, reset, view};
}

export function recordCollection<T>(kind: string, label: string, placeholder: string) {
  return defineComponent({
    props: {
      owner: {type: String, required: true},
      render: {type: Function as PropType<(items: readonly T[]) => VNodeChild>, required: true},
    },
    setup(props) {
      const list = usePage<T>(label, () => ({kind, owner: props.owner}));
      return () => {
        const {toolbar, shown, empty} = list.view(placeholder);
        return <>{toolbar}{shown.length ? props.render(shown) : empty && <p class="empty">{empty}</p>}</>;
      };
    },
  });
}
