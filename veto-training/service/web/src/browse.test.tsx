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

test('a short list shows icon controls without a jump field and blocks repeat requests', async () => {
  let finish!: (value: Response) => void;
  const response = (page: number) => new Response(JSON.stringify({
    count: 16, total: 16, page, size: 6, items: ['item-' + page],
  }));
  const read = vi.fn().mockResolvedValueOnce(response(1))
    .mockImplementation(() => new Promise<Response>(resolve => { finish = resolve; }));
  vi.stubGlobal('fetch', read);
  render(<List/>);
  const next = await screen.findByRole('button', {name: '下一页'});
  expect(screen.getByRole('button', {name: '上一页'})).toBeDisabled();
  expect(screen.queryByRole('textbox', {name: '记录页码'})).toBeNull();
  expect(screen.getByText('1–6，共 16 条')).toBeVisible();
  await fireEvent.click(next);
  expect(screen.getByRole('navigation', {name: '记录分页'})).toHaveAttribute('aria-disabled', 'true');
  await fireEvent.click(next);
  expect(read).toHaveBeenCalledTimes(2);
  expect(screen.getByText('item-1')).toBeVisible();
  finish(response(2));
  expect(await screen.findByText('item-2')).toBeVisible();
  expect(screen.getByText('7–12，共 16 条')).toBeVisible();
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

test('adjacent navigation uses the last completed cursor and clears it on jumps and new searches', async () => {
  const calls: URLSearchParams[] = [];
  vi.stubGlobal('fetch', async (path: string) => {
    const request = new URL(path, 'http://localhost').searchParams;
    calls.push(request);
    const page = Number(request.get('page'));
    return new Response(JSON.stringify({
      count: 1000000, total: 1000000, page, size: 6, cursor: 'key-' + page, items: ['page-' + page],
    }));
  });
  render(<List/>);
  const jump = await screen.findByRole('textbox', {name: '记录页码'});
  await fireEvent.input(jump, {target: {value: '83000'}});
  await fireEvent.keyDown(jump, {key: 'Enter'});
  await screen.findByText('page-83000');
  expect(calls.at(-1)?.has('cursor')).toBe(false);
  await fireEvent.click(screen.getByRole('button', {name: '下一页'}));
  await screen.findByText('page-83001');
  expect(calls.at(-1)?.get('cursor')).toBe('key-83000');
  await fireEvent.click(screen.getByRole('button', {name: '上一页'}));
  await screen.findByText('page-83000');
  expect(calls.at(-1)?.get('cursor')).toBe('key-83001');
  await fireEvent.input(screen.getByRole('searchbox', {name: '查找记录'}), {target: {value: '上海'}});
  await screen.findByText('page-1');
  expect(calls.at(-1)?.get('q')).toBe('上海');
  expect(calls.at(-1)?.has('cursor')).toBe(false);
});
