import { readActionResponse } from './api';

export type PageQuery = {
  kind: string; owner?: string; archived?: boolean; q?: string; page?: number; selected?: string;
};
export type RecordPage<T> = {
  items: T[]; total: number; count: number; page: number; size: number;
  selected?: T | null; selectedPage?: number | null; latestReportId?: string; defaultDataset?: T | null;
};

export async function readPage<T>(query: PageQuery, signal: AbortSignal): Promise<RecordPage<T>> {
  const params = new URLSearchParams();
  for (const [key, value] of Object.entries(query)) {
    if (value !== undefined && value !== '') params.set(key, String(value));
  }
  const response = await fetch('/api/records?' + params, {
    signal: AbortSignal.any([signal, AbortSignal.timeout(45000)]),
  });
  return readActionResponse(response, '列表读取失败');
}
