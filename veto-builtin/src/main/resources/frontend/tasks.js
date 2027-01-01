// Plugin-owned task Inspector. No feature state or styles are imported from the host.
const words = {
  en: {
    title: 'Background tasks',
    loading: 'Loading background tasks…',
    empty: 'No background tasks for this session.',
    unavailable: 'Background task status is temporarily unavailable.',
    offline: 'Disconnected — showing the last known task state.',
    stale: 'Task status is awaiting an update.',
    failed: 'The action could not be completed. Refreshing task status.',
    retry: 'Refresh',
    more: 'Load more',
    output: 'Output',
    live: 'Live output buffer; refreshing restarts reading from the current buffer.',
    noOutput: 'No output yet.',
    command: 'Full command',
    cwd: 'Full directory',
    running: 'Running',
    exit: 'Exited',
    stop: 'Stop',
    remove: 'Remove',
    confirmStop: 'Confirm stop',
    confirmRemove: 'Confirm removal',
    stopPrompt: 'Stop this task?',
    removePrompt: 'Remove this task and its retained output?',
    keep: 'Keep task',
    stopping: 'Stopping…',
    removing: 'Removing…',
  },
  zh: {
    title: '后台任务',
    loading: '正在加载后台任务…',
    empty: '此会话暂无后台任务。',
    unavailable: '后台任务状态暂时不可用。',
    offline: '连接已断开 — 当前显示上次已知任务状态。',
    stale: '正在等待任务状态更新。',
    failed: '操作未能完成，正在刷新任务状态。',
    retry: '刷新',
    more: '加载更多',
    output: '输出',
    live: '实时输出缓冲区；刷新后从当前缓冲区重新读取。',
    noOutput: '暂无输出。',
    command: '完整命令',
    cwd: '完整目录',
    running: '运行中',
    exit: '已退出',
    stop: '停止',
    remove: '移除',
    confirmStop: '确认停止',
    confirmRemove: '确认移除',
    stopPrompt: '停止此任务？',
    removePrompt: '移除此任务及其保留的输出？',
    keep: '保留任务',
    stopping: '正在停止…',
    removing: '正在移除…',
  },
};
const css = `.veto-tasks{padding:12px;min-height:100%;font-size:12px;color:rgb(var(--paper));overflow-wrap:anywhere}.veto-tasks ul{list-style:none;padding:0;margin:0;display:grid;gap:8px}.veto-tasks li{border:1px solid rgb(var(--rule));border-radius:6px;padding:8px;display:grid;gap:5px;min-width:0}.veto-tasks .row{display:flex;flex-wrap:wrap;align-items:center;gap:8px}.veto-tasks .dim{color:rgb(var(--dim))}.veto-tasks .mono{font-family:"IBM Plex Mono",monospace;font-size:11px}.veto-tasks .uptime{margin-left:auto}.veto-tasks .badge{border:1px solid rgb(var(--rule));border-radius:4px;padding:2px 6px}.veto-tasks .alive{color:rgb(var(--pass));border-color:rgb(var(--pass)/.4)}.veto-tasks pre{white-space:pre-wrap;overflow-wrap:anywhere;max-height:160px;overflow:auto;padding:6px 8px;margin:0;border:1px solid rgb(var(--rule));border-radius:6px;background:rgb(var(--codebg));font-size:11px;line-height:1.6}.veto-tasks summary{cursor:pointer;padding:4px 0}.veto-tasks button{border:1px solid rgb(var(--rule));border-radius:6px;padding:3px 9px;background:transparent;color:inherit;font:inherit;cursor:pointer}.veto-tasks button:disabled{opacity:.5;cursor:default}.veto-tasks button:focus-visible{outline:2px solid rgb(var(--paper));outline-offset:2px}.veto-tasks .stop,.veto-tasks [role=alert]{color:rgb(var(--verdict))}.veto-tasks .notice{margin:0 0 8px;line-height:1.5}.veto-tasks .actions{justify-content:space-between}`;
function uptime(value) {
  const seconds = Math.max(0, Math.floor(Number(value) || 0));
  const h = Math.floor(seconds / 3600),
    m = Math.floor((seconds % 3600) / 60),
    s = seconds % 60;
  return h ? `${h}h ${m}m` : m ? `${m}m ${s}s` : `${s}s`;
}
export function activate(host) {
  const {
    Vue: { h, defineComponent, shallowRef, nextTick },
    useSubscription,
  } = host;
  const TextPage = defineComponent(
    (_, { attrs }) => {
      const pageState = shallowRef(null);
      const errorState = shallowRef(false);
      const loadingState = shallowRef(false);
      const active = { current: null };
      const disposed = { current: false };
      const subscribe1 = useSubscription();
      return () => {
        const { context, task, field } = attrs;

        const t = context.locale.startsWith('zh') ? words.zh : words.en;
        const page = pageState.value,
          error = errorState.value,
          loading = loadingState.value;

        const read = async (offset = 0) => {
          if (!context.connected) return;
          active.current?.abort();
          const controller = new AbortController();
          active.current = controller;
          loadingState.value = true;
          errorState.value = false;
          try {
            const data = await context.invoke(
              field ? 'detail' : 'output',
              {
                taskId: task.taskId,
                taskInstanceId: task.taskInstanceId,
                ...(field ? { field } : {}),
                offset,
                limit: 8192,
              },
              controller.signal,
            );
            if (disposed.current || controller.signal.aborted) return;
            if (typeof data?.text !== 'string') throw new Error('Invalid text page');
            pageState.value = ((previous) => ({
              ...data,
              text: offset ? (previous?.text ?? '') + data.text : data.text,
            }))(pageState.value);
          } catch (failure) {
            if (!disposed.current && !controller.signal.aborted && failure?.name !== 'AbortError')
              errorState.value = true;
          } finally {
            if (!disposed.current && !controller.signal.aborted) loadingState.value = false;
          }
        };
        subscribe1(() => {
          disposed.current = false;
          if (!context.connected) loadingState.value = false;
          else void read();
          return () => {
            disposed.current = true;
            active.current?.abort();
          };
        }, [context.connected]);
        return h(
          'div',
          null,
          !field && h('p', { class: 'dim' }, t.live),
          error && h('p', { role: 'alert' }, t.unavailable),
          loading && h('p', { role: 'status' }, t.loading),
          page && h('pre', null, page.text || t.noOutput),
          h(
            'div',
            { class: 'row' },
            h(
              host.components.Button,
              { variant: 'secondary', size: 'sm', disabled: loading || !context.connected, onClick: () => void read() },
              () => t.retry,
            ),
            page &&
              typeof page.nextOffset === 'number' &&
              page.nextOffset < page.total &&
              h(
                host.components.Button,
                {
                  variant: 'secondary', size: 'sm',
                  disabled: loading || !context.connected,
                  onClick: () => void read(page.nextOffset),
                },
                () => t.more,
              ),
          ),
        );
      };
    },
    { name: 'TextPage', inheritAttrs: false },
  );
  const Disclosure = defineComponent(
    (_, { attrs }) => {
      const openState = shallowRef(false);
      return () => {
        const { context, task, field, revision } = attrs;

        const open = openState.value,
          t = context.locale.startsWith('zh') ? words.zh : words.en;
        return h(
          host.components.Disclosure,
          { summary: field ? t[field] : t.output, onToggle: (event) => (openState.value = event.currentTarget.open) },
          () => (open ? h(TextPage, { key: revision, context, task, field }) : null),
        );
      };
    },
    { name: 'Disclosure', inheritAttrs: false },
  );
  const Tasks = defineComponent(
    (_, { attrs }) => {
      const itemsState = shallowRef(null);
      const staleState = shallowRef(true);
      const errorState = shallowRef(false);
      const actionErrorState = shallowRef(false);
      const busyState = shallowRef(null);
      const confirmationState = shallowRef(null);
      const totalState = shallowRef(null);
      const nextState = shallowRef(null);
      const revisionState = shallowRef(0);
      const refresh = { current: () => {} };
      const receive = { current: () => {} };
      const action = { current: null };
      const lock = { current: false };
      const subscribe1 = useSubscription();
      const subscribe2 = useSubscription();
      return () => {
        const { context, onCount } = attrs;

        const t = context.locale.startsWith('zh') ? words.zh : words.en;
        const items = itemsState.value,
          stale = staleState.value,
          error = errorState.value,
          actionError = actionErrorState.value,
          busy = busyState.value,
          total = totalState.value,
          next = nextState.value,
          revision = revisionState.value;
        const confirmation = confirmationState.value;

        subscribe1(() => {
          onCount?.(!context.connected || stale || error ? null : total);
        }, [onCount, context.connected, stale, error, total]);
        subscribe2(() => {
          let disposed = false,
            request = null,
            version = 0,
            visible = null,
            continuation = null;
          const removedInstances = new Set();
          const load = async (offset = 0) => {
            if (disposed || !context.connected) return;
            confirmationState.value = null;
            const current = ++version;
            request?.abort();
            request = new AbortController();
            staleState.value = true;
            try {
              const result = await context.invoke('list', { offset, limit: 20 }, request.signal);
              if (disposed || current !== version) return;
              if (
                !Array.isArray(result?.items) ||
                result.items.some(
                  (item) => typeof item.taskId !== 'string' || typeof item.taskInstanceId !== 'string',
                )
              )
                throw new Error('Invalid task list');
              visible = offset ? [...(visible ?? []), ...result.items] : result.items;
              continuation =
                typeof result.nextOffset === 'number' && result.nextOffset < result.total
                  ? result.nextOffset
                  : null;
              itemsState.value = visible;
              totalState.value = result.total;
              nextState.value = continuation;
              if (!offset) revisionState.value = ((value) => value + 1)(revisionState.value);
              errorState.value = false;
              staleState.value = false;
            } catch (failure) {
              if (!disposed && current === version && failure?.name !== 'AbortError') errorState.value = true;
            }
          };
          refresh.current = load;
          const update = (topic, data) => {
            if (disposed || !context.connected || data.agentId !== context.agent) return;
            const task = data.task;
            if (typeof task?.taskId !== 'string' || typeof task.taskInstanceId !== 'string') return;
            if (removedInstances.has(task.taskInstanceId)) return;
            if (
              visible?.some((item) => item.taskId === task.taskId && item.taskInstanceId !== task.taskInstanceId)
            )
              return;
            const previous = visible?.find((item) => item.taskInstanceId === task.taskInstanceId);
            if (previous && previous.taskId !== task.taskId) return;
            // A delayed start cannot turn an already exited instance back into a running task.
            if (previous && !previous.alive && task.alive) return;
            if (topic === 'task_removed') removedInstances.add(task.taskInstanceId);
            ++version;
            request?.abort();
            if (visible === null) {
              void load();
              return;
            }
            const removed = topic === 'task_removed';
            const selected = confirmationState.value;
            if (selected?.instance === task.taskInstanceId && (removed || selected.alive !== task.alive))
              confirmationState.value = null;
            if (removed) visible = visible.filter((item) => item.taskInstanceId !== task.taskInstanceId);
            else if (previous)
              visible = visible.map((item) =>
                item.taskInstanceId === task.taskInstanceId ? { ...item, ...task } : item,
              );
            else if (continuation === null) visible = [...visible, task];
            visible.sort(
              (left, right) =>
                Number(right.alive) - Number(left.alive) ||
                String(left.startedAt).localeCompare(String(right.startedAt)) ||
                left.taskId.localeCompare(right.taskId),
            );
            itemsState.value = [...visible];
            errorState.value = false;
            if (topic === 'task_exited' && previous?.alive)
              revisionState.value = ((value) => value + 1)(revisionState.value);
            // Offset pages can move when membership or alive-first ordering changes.
            // Reconcile that bounded page through this plugin's controller, after applying visible data.
            if (continuation !== null) {
              void load();
              return;
            }
            totalState.value = visible.length;
            nextState.value = null;
            staleState.value = false;
          };
          receive.current = update;
          const subscriptions = ['task_started', 'task_exited', 'task_removed'].map((topic) =>
            context.subscribeAction(topic, (data) => update(topic, data)),
          );
          const recover = context.subscribeRecovery(() => void load());
          if (context.connected) void load();
          else staleState.value = true;

          return () => {
            disposed = true;
            confirmationState.value = null;
            ++version;
            request?.abort();
            action.current?.abort();
            lock.current = false;
            busyState.value = null;
            subscriptions.forEach((unsubscribe) => unsubscribe());
            recover();
          };
        }, [
          context.session,
          context.agent,
          context.connected,
          context.invoke,
          context.subscribeAction,
          context.subscribeRecovery,
        ]);
        const control = async (task) => {
          if (lock.current || !context.connected || staleState.value || errorState.value) return;
          lock.current = true;
          busyState.value = task.taskInstanceId;
          actionErrorState.value = false;
          const controller = new AbortController();
          action.current = controller;
          try {
            const result = await context.invoke(
              'stopOrRemove',
              { taskId: task.taskId, taskInstanceId: task.taskInstanceId },
              controller.signal,
            );
            if (!controller.signal.aborted)
              receive.current(result.status === 'removed' ? 'task_removed' : 'task_exited', {
                agentId: context.agent,
                task: result.task,
              });
          } catch (failure) {
            if (!controller.signal.aborted && failure?.name !== 'AbortError') {
              actionErrorState.value = true;
              void refresh.current();
            }
          } finally {
            if (!controller.signal.aborted) {
              lock.current = false;
              busyState.value = null;
            }
          }
        };
        function dismissConfirmation() {
          const trigger = confirmationState.value?.trigger;
          confirmationState.value = null;
          trigger?.focus();
        }
        return h(
          'div',
          { class: 'veto-tasks' },
          h('style', null, css),
          !context.connected && h('p', { class: 'notice dim', role: 'status' }, t.offline),
          context.connected &&
            stale &&
            items !== null &&
            !error &&
            h('p', { class: 'notice dim', role: 'status' }, t.stale),
          error &&
            h(
              'p',
              { class: 'notice', role: 'alert' },
              t.unavailable,
              ' ',
              h(
                host.components.Button,
                { variant: 'secondary', size: 'sm', disabled: !context.connected, onClick: () => void refresh.current() },
                () => t.retry,
              ),
            ),
          actionError && h('p', { class: 'notice', role: 'alert' }, t.failed),
          items === null && !error && context.connected && h('p', { role: 'status' }, t.loading),
          items?.length === 0 && !stale && !error && h('p', { class: 'dim' }, t.empty),
          items !== null &&
            h(
              host.components.Button,
              { variant: 'secondary', size: 'sm', disabled: stale || !context.connected, onClick: () => void refresh.current() },
              () => t.retry,
            ),
          items &&
            h(
              'ul',
              null,
              items.map((task) =>
                h(
                  'li',
                  { key: task.taskInstanceId },
                  h(
                    'div',
                    { class: 'row' },
                    h(
                      'span',
                      { class: `badge mono ${task.alive ? 'alive' : 'dim'}` },
                      task.alive ? t.running : `${t.exit} ${task.exitCode ?? '?'}`,
                    ),
                    h('span', { class: 'mono dim' }, task.taskId),
                    h('span', { class: 'mono dim uptime' }, uptime(task.uptimeSeconds)),
                  ),
                  h('div', { class: 'mono' }, task.command),
                  h('div', { class: 'mono dim' }, task.cwd),
                  task.recentOutput && h('pre', { class: 'mono' }, task.recentOutput),
                  h(Disclosure, { context, task, revision }),
                  task.commandTruncated && h(Disclosure, { context, task, revision, field: 'command' }),
                  task.cwdTruncated && h(Disclosure, { context, task, revision, field: 'cwd' }),
                  h(
                    'div',
                    { class: 'row actions' },
                    h('span', { class: 'mono dim' }, `pid ${task.pid}`),
                    h(
                      host.components.Button,
                      {
                        variant: 'secondary', size: 'sm',
                        class: task.alive ? 'stop' : 'dim',
                        disabled: !!busy || !context.connected || stale || error,
                        'aria-expanded': confirmation?.instance === task.taskInstanceId,
                        onClick: (event) => {
                          const trigger = event.currentTarget;
                          confirmationState.value = { instance: task.taskInstanceId, alive: task.alive, trigger };
                          void nextTick(() =>
                            trigger.closest('li')?.querySelector('[data-keep-task]')?.focus(),
                          );
                        },
                      },
                      () => busy === task.taskInstanceId
                        ? task.alive
                          ? t.stopping
                          : t.removing
                        : task.alive
                          ? t.stop
                          : t.remove,
                    ),
                  ),
                  confirmation?.instance === task.taskInstanceId &&
                    h(
                      'div',
                      {
                        role: 'group',
                        'aria-label': task.alive ? t.stopPrompt : t.removePrompt,
                        class: 'row',
                        onKeydown: (event) => {
                          if (event.key === 'Escape') {
                            event.stopPropagation();
                            dismissConfirmation();
                          }
                        },
                      },
                      h('span', null, task.alive ? t.stopPrompt : t.removePrompt),
                      h(
                        host.components.Button,
                        { variant: 'secondary', size: 'sm', 'data-keep-task': '', onClick: dismissConfirmation },
                        () => t.keep,
                      ),
                      h(
                        host.components.Button,
                        {
                          variant: 'secondary',
                          size: 'sm',
                          disabled: !!busy || !context.connected || stale || error,
                          onClick: () => {
                            const selected = confirmationState.value;
                            const current = itemsState.value?.find(
                              (item) => item.taskInstanceId === task.taskInstanceId && item.taskId === task.taskId,
                            );
                            if (selected?.instance !== task.taskInstanceId || !current || current.alive !== selected.alive)
                              return;
                            dismissConfirmation();
                            void control(current);
                          },
                        },
                        () => task.alive ? t.confirmStop : t.confirmRemove,
                      ),
                    ),
                ),
              ),
            ),
          next !== null &&
            h(
              host.components.Button,
              { variant: 'secondary', size: 'sm', disabled: stale || !context.connected, onClick: () => void refresh.current(next) },
              () => t.more,
            ),
        );
      };
    },
    { name: 'Tasks', inheritAttrs: false },
  );
  host.registerInspector('tasks', { en: words.en.title, 'zh-CN': words.zh.title }, (props) =>
    h(Tasks, { ...props, key: JSON.stringify([props.context.session, props.context.agent]) }),
  );
}
