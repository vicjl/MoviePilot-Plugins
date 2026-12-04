/** Quoted UTF-8 CSV, including complete datasets rather than mounted rows. */
export function saveCsv(headers, rows, name) {
  const cell = value => {
    let text = String(value ?? '');
    if (/^\s*[=+@-]/.test(text) && text !== '-' && !/^-?\d+(?:\.\d+)?$/.test(text)) text = "'" + text;
    return '"' + text.replaceAll('"', '""') + '"';
  };
  const csv = '\ufeff' + [headers, ...rows].map(row => row.map(cell).join(',')).join('\r\n') + '\r\n';
  const url = URL.createObjectURL(new Blob([csv], {type: 'text/csv;charset=utf-8'}));
  const link = document.createElement('a');
  link.href = url; link.download = name.replace(/[\\/:*?"<>|]/g, '_') + '.csv';
  document.body.appendChild(link); link.click(); link.remove();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}

export function exportMembers(members, name, grouped = false) {
  const headers = ['站点名称', '用户名', '等级', '邮箱', '状态', '分享率', '上传量', '下载量', '做种数', '做种体积', '魔力/积分', '最后活动/查看', '注册日期', '健康度'];
  if (grouped) headers.push('筛选分类');
  saveCsv(headers, members.map(row => [row.site_name, row.username, row.level, row.email, row.status_label, row.ratio,
    row.uploaded, row.downloaded, row.seeding, row.seeding_size, row.seed_bonus || row.bonus,
    row.last_seed_report || row.last_seen, row.join_date, row.ratio_health, ...(grouped ? [row.group_status] : [])]), name);
  window.NexusLive?.notify(`已导出 ${members.length} 条成员记录`);
}
