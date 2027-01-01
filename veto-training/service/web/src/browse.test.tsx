import { defineComponent } from 'vue';
import { afterEach, expect, test, vi } from 'vitest';
import { cleanup, fireEvent, render, screen, waitFor } from './test-utils';
import { usePage } from './browse';

const List = defineComponent({
  setup() {
    const list = usePage<string>('记录', () => ({kind: 'paths'}));
    return () => <>{list.toolbar('查找路径')}{list.data.value?.items.map(item => <p>{item}</p>)}</>;
  },
});

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

test('only the server page is displayed and superseded searches cannot replace it', async () => {
  let finish: ((value: Response) => void) | undefined;
  let pending: AbortSignal | undefined;
  const result = (name: string, page = 1) => new Response(JSON.stringify({
    count: 10001, total: 10001, page, size: 6, items: [name],
  }));
  const fetchPage = vi.fn((path: string, options: RequestInit) => {
    const query = new URL(path, 'http://localhost').searchParams;
    if (query.get('q') === '早') {
      pending = options.signal ?? undefined;
      return new Promise<Response>(resolve => {finish = resolve;});
    }
    return Promise.resolve(result(query.get('q') ? '服务端命中' : '当前记录', Number(query.get('page'))));
  });
  vi.stubGlobal('fetch', fetchPage);
  render(<List/>);
  const jump = await screen.findByRole('textbox', {name: '记录页码'});
  await fireEvent.input(jump, {target: {value: '1667'}});
  await fireEvent.keyDown(jump, {key: 'Enter'});
  await waitFor(() => expect(fetchPage.mock.calls.at(-1)?.[0]).toBe('/api/records?kind=paths&page=1667'));
  const search = screen.getByRole('searchbox', {name: '查找记录'});
  await fireEvent.input(search, {target: {value: '早'}});
  await waitFor(() => expect(pending).toBeDefined());
  await fireEvent.input(search, {target: {value: 'a&b'}});
  expect(await screen.findByText('服务端命中')).toBeVisible();
  expect(fetchPage.mock.calls.at(-1)?.[0]).toBe('/api/records?kind=paths&page=1&q=a%26b');
  expect(pending?.aborted).toBe(true);
  finish?.(result('过期响应'));
  await new Promise(resolve => setTimeout(resolve, 0));
  expect(screen.queryByText('过期响应')).not.toBeInTheDocument();
  expect(screen.getByText('服务端命中')).toBeVisible();
});
