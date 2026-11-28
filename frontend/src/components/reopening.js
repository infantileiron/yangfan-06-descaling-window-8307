import { api } from '../api/workspace.js';
import { table } from './common/table.js';
import { observationKinds } from '../constants/enums.js';
import { bindForm, notice } from '../hooks/forms.js';
import { escapeHtml as e, timeText } from '../utils/format.js';

const reportColumns = [
  { key: 'point_id', label: '饮水点' },
  { key: 'idle_minutes', label: '已停用（分）' },
  { key: 'at_risk', label: '风险集（次）' },
  { key: 'remaining_minutes', label: '预计剩余（分）' },
  { key: 'reason', label: '口径 / 人工判断' },
];

function reportCell(row, column, value) {
  if (column.key === 'remaining_minutes') {
    return value === null ? '<strong>待人工判断</strong>' : e(value);
  }
  return e(value);
}

function reportBlock(report) {
  if (!report) return '<p class="muted">还没有剩余时间估计。填入交班时刻后生成。</p>';
  return `
    <p class="muted">交班时刻 ${e(timeText(report.handoff_at))} · 拟合样本 ${report.sample_size} 次
      （开放 ${report.events} · 右删失 ${report.censored}）· 仅使用交班前收到的观测</p>
    ${table(reportColumns, report.rows, reportCell)}`;
}

export async function reopeningSection(account) {
  const [observations, reports] = await Promise.all([
    api.reopeningObservations(),
    api.reopeningReports(),
  ]);
  const latest = reports[0] || null;
  const preview = observations.slice(-8).reverse();
  const canSeed = account.role === 'analyst';

  const html = `
    <section class="reopening" aria-labelledby="reopening-title">
      <h2 id="reopening-title">未开放点位 · 剩余停用时间中位数</h2>
      <p class="muted">按现场时刻还原每次除垢；只采纳交班时刻之前收到的记录。最后巡检仍未开放的点位按右删失处理，
        已知停用分钟仅作下限。风险集不足或生存曲线降不到中位线时不给数字，留待人工判断。</p>
      <form id="reopening-form">
        <label>交班时刻（ISO 8601）
          <input name="handoff_at" type="text" required placeholder="2026-11-25T18:00"
            value="${latest ? e(latest.handoff_at) : ''}">
        </label>
        <label>仅估计这些点位（留空则取全部未开放，逗号分隔）
          <input name="point_ids" type="text" placeholder="QL-P01, QL-P02">
        </label>
        <div class="form-error" data-error role="alert"></div>
        <button type="submit">按已停用时长估算</button>
        ${canSeed ? '<button type="button" class="quiet" id="reopening-seed">灌入演示现场记录</button>' : ''}
      </form>
      <h3>本次结论</h3>
      ${reportBlock(latest)}
      <h3>历史交班估计（重跑可复现）</h3>
      ${reports.length ? table([
        { key: 'handoff_at', label: '交班时刻' },
        { key: 'sample_size', label: '样本' },
        { key: 'events', label: '开放' },
        { key: 'censored', label: '删失' },
        { key: 'actor', label: '操作者' },
      ], reports, (row, column, value) =>
        column.key === 'handoff_at' ? e(timeText(value)) : e(value)) : '<p class="muted">暂无历史估计。</p>'}
      <h3>最近同步的现场记录（按接收时刻）</h3>
      ${observations.length ? table([
        { key: 'point_id', label: '饮水点' },
        { key: 'kind', label: '类型' },
        { key: 'recorded_at', label: '现场时刻' },
        { key: 'received_at', label: '接收时刻' },
      ], preview, (row, column, value) => {
        if (column.key === 'kind') return e(observationKinds[value] || value);
        if (column.key.endsWith('_at')) return e(timeText(value));
        return e(value);
      }) : '<p class="muted">暂无现场记录。</p>'}
    </section>`;

  function mount(root, refresh) {
    bindForm(root, 'reopening-form', async data => {
      const raw = (data.get('point_ids') || '').toString();
      const point_ids = raw.split(',').map(s => s.trim()).filter(Boolean);
      await api.createReopeningReport({
        handoff_at: data.get('handoff_at'),
        point_ids: point_ids.length ? point_ids : null,
      });
      notice('已按交班前的观测生成剩余时间估计。');
      refresh();
    });
    const seed = root.querySelector('#reopening-seed');
    if (seed) seed.onclick = async () => {
      const result = await api.seedReopening();
      notice(result.ingested ? `已灌入 ${result.ingested} 条演示现场记录。` : '演示记录已存在，未重复写入。');
      refresh();
    };
  }

  return { html, mount };
}
