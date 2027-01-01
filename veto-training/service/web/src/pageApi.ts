import { readActionResponse } from './api';

export type PageQuery = {
  kind: string; cursor?: string; owner?: string; archived?: boolean; q?: string; page?: number; selected?: string;
};
export type RecordPage<T> = {
  cursor?: string | null; items: T[]; total: number; count: number; page: number; size: number;
  selected?: T | null; selectedPage?: number | null; latestReportId?: string; defaultDataset?: T | null;
};

// Only a completed response can advance a list. A change of scope or an
// arbitrary jump uses the numbered endpoint without the previous boundary.
export function pageNavigation() {
  let last: {scope: string; page: number; cursor: string} | undefined;
  return {
    cursor(scope: string, page: number) {
      return last?.scope === scope && Math.abs(last.page - page) <= 1 ? last.cursor : undefined;
    },
    accept(scope: string, page: number, cursor?: string | null) {
      last = cursor ? {scope, page, cursor} : undefined;
    },
  };
}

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
