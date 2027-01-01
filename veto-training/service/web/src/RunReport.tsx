import { FAlert, FLink, FTag } from '@focess/ui';
import { recordCollection } from './recordList';
import type { QualityMetric, Run, TrainingReport } from './api';

const Validations = recordCollection<TrainingReport['validations'][number]>('验证记录', '搜索轮次或训练步',
  (row, term) => [row.epoch, row.step].some(value => String(value).includes(term)));
const Metrics = recordCollection<QualityMetric>('评估指标', '搜索指标名称',
  (metric, term) => metric.label.toLowerCase().includes(term));

const decimal = new Intl.NumberFormat('zh-CN', { maximumFractionDigits: 4 });
const percent = new Intl.NumberFormat('zh-CN', { style: 'percent', maximumFractionDigits: 1 });

function measurement(metric: QualityMetric) {
  return (metric.unit === 'rate' ? percent : decimal).format(metric.value);
}

export default function RunReport({ run, onOpenEvaluations }: { run: Run; onOpenEvaluations?: (event: MouseEvent) => void }) {
  const training = run.trainingReport;
  const report = run.qualityReport;
  const quality = report && 'model' in report ? report : null;
  const { exported, baseline } = quality ?? {};
  const comparison = new Map(baseline?.map(metric => [metric.label, metric]));
  return (
    <>
      <section class="stack report"><h4>训练报告</h4>
        {training?.earlyStopped && <p>验证损失连续未改善，训练已提前结束。</p>}
        {training?.validations.length ? (
          <Validations items={training.validations} render={shown => <div class="table-scroll" role="region" aria-label="各轮验证" tabindex={0}>
            <table aria-label="各轮验证损失">
              <thead><tr>
                <th scope="col">轮次</th>
                <th scope="col">训练步</th>
                <th scope="col">验证损失</th>
                <th scope="col">用途</th>
              </tr></thead>
              <tbody>{shown.map(row => (
                <tr key={row.step} class={{chosen:training.bestCheckpoint === `checkpoint-${row.step}`}}>
                  <th scope="row">{decimal.format(row.epoch)}</th>
                  <td>{decimal.format(row.step)}</td>
                  <td>{decimal.format(row.loss)}</td>
                  <td>{training.bestCheckpoint === `checkpoint-${row.step}` ? '选中导出' : '—'}</td>
                </tr>
              ))}</tbody>
            </table>
          </div>}/>
        ) : <p>
          {run.progress.eval_loss === undefined ? '没有可用的逐轮验证记录。' :
            `最后一次验证损失 ${decimal.format(run.progress.eval_loss)}。逐轮记录不可用。`}
        </p>}
        {training?.bestCheckpoint && <p>导出保存点 <strong>{training.bestCheckpoint}</strong></p>}
      </section>
      <section class="stack report"><div class="section-head">
        <h4>模型评测</h4>
        <FLink href="/?page=evaluations" variant="ghost" size="sm" onClick={onOpenEvaluations}>查看评测报告</FLink>
      </div>
        {run.unavailableArtifacts?.length ? (
          <FAlert tone="warning">
            无法读取这些导出文件：{run.unavailableArtifacts.join('、')}。
          </FAlert>
        ) : null}
        {quality && <p>
          评估文件 <strong>{quality.model}</strong>
        </p>}
        <p>
          {report?.status === 'invalid' ? '无法读取评估报告，请检查文件格式和指标。' :
            report?.status === 'unavailable' ? '评估报告对应的模型不可用，已隐藏评估指标。' :
            quality?.status === 'completed' ? `在同一组 ${quality.total / 2} 条独立样本上比较导出模型与基座模型。` :
            quality?.status === 'running' ? <span class="inline-facts"><span>独立样本评估进行中</span>
              <span>{quality.completed} / {quality.total} 次（含基座对照）</span></span> :
              quality?.status === 'failed' ? (exported ? '导出模型评估已完成，基座对照中断。' : '独立样本评估中断，暂时没有完整结果。') :
                '本次运行没有可用的独立评估报告。'}
        </p>
        {exported && (
          <Metrics items={exported} render={shown => <div class="table-scroll" role="region" aria-label="模型效果对比" tabindex={0}>
            <table aria-label="独立样本评估指标">
              <thead><tr>
                <th scope="col">指标</th>
                <th scope="col">导出模型</th>
                {baseline && <th scope="col">基座模型</th>}
              </tr></thead>
              <tbody>{shown.map(item => {
                const other = comparison.get(item.label);
                return (
                <tr key={item.label}>
                  <th scope="row">{item.label}</th>
                  <td>{measurement(item)}{item.warning && <> <FTag color="danger">预警</FTag></>}</td>
                  {baseline && <td>{other ? measurement(other) : '—'}</td>}
                </tr>
              );})}</tbody>
            </table>
          </div>}/>
        )}
      </section>
    </>
  );
}
