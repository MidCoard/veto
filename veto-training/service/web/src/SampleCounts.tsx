type Counts = {
  train?: number | null;
  validation?: number | null;
  test?: number;
  disabled?: number;
};

export default function SampleCounts({ train, validation, test, disabled }: Counts) {
  const item = (label: string, value?: number | null) => <span class="sample-count">
    <span>{label}</span>{' '}<span class="fact-count">{value == null ? '—' : value.toLocaleString('zh-CN') + ' 条'}</span>
  </span>;
  return <>
    {item('训练集', train)}
    {item('验证集', validation)}
    {test !== undefined && item('测试集', test)}
    {!!disabled && item('已停用', disabled)}
  </>;
}
