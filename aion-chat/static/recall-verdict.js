/* 系统日志和记忆库共用本轮召回的展示口径。 */
const RecallVerdict = (() => {
  const num = value => Number(value) || 0;
  const esc = value => String(value ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
  const labels = {
    injected:'已送入', backfilled:'补位', session_deduped:'跳过重复', rewoken:'再次提醒',
    cap_cut:'本轮没有位置', dropoff_cut:'分差较大', salience_filtered:'不够突出',
    content_deduped:'内容重复', low_score:'相关度不足',
  };
  function summary(verdict) {
    const counts = verdict.counts || {};
    const sent = num(verdict.sent_count ?? (num(counts.injected) + num(counts.backfilled) + num(counts.rewoken)));
    const skipped = num(counts.session_deduped);
    const cut = ['cap_cut','dropoff_cut','salience_filtered','content_deduped','low_score'].reduce((sum, k) => sum + num(counts[k]), 0);
    const parts = [`送入 ${sent} 条`, `跳过重复 ${skipped} 条`, `补位 ${num(verdict.backfilled_count ?? counts.backfilled)} 条`];
    if (num(counts.rewoken)) parts.push(`再次提醒 ${num(counts.rewoken)} 条`);
    parts.push(`落选 ${cut} 条`);
    return parts.join(' · ');
  }
  const items = verdict => Array.isArray(verdict.entries) ? verdict.entries : [];
  const description = item => {
    const score = Number.isFinite(item.score) ? ` · 得分 ${item.score.toFixed(4)}` : '';
    return `${labels[item.final_state] || '未入选'}${score} · ${item.reason || ''}`;
  };
  function html(verdict, {title = '本轮召回详情', link = false} = {}) {
    if (!verdict) return '';
    const rows = items(verdict).map(item => {
      const text = `<small>${esc(description(item))}</small><div class="content">${esc(item.preview)}</div>`;
      return link && item.id
        ? `<button class="related" data-id="${esc(item.id)}">${text}</button>`
        : `<div class="debug-mem-item">${text}</div>`;
    }).join('');
    return `<details class="syslog-section recall-verdict"><summary class="syslog-section-summary">${esc(title)} · ${esc(summary(verdict))}</summary><div class="syslog-section-body">${rows || '没有可展开的记忆条目'}</div></details>`;
  }
  function copy(verdict) {
    return [`本轮召回详情：${summary(verdict)}`, ...items(verdict).map(item => `- ${description(item)}：${item.preview || ''}`)].join('\n');
  }
  return {html, copy};
})();
