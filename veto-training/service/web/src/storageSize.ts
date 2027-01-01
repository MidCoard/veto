const decimal = new Intl.NumberFormat('zh-CN', {maximumFractionDigits: 2});

export function storageSize(bytes?: number | null) {
  if (bytes == null) return '未知';
  if (bytes < 1e6) return `${decimal.format(bytes)} B`;
  return bytes < 1e9 ? `${decimal.format(bytes / 1e6)} MB` : `${decimal.format(bytes / 1e9)} GB`;
}
