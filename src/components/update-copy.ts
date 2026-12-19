import type { UpdateInfo, UpdateTask } from '../../shared/contracts';

export type UpdateMode = 'hot' | 'full-required' | 'full';

function size(value?: number) {
  if (!value || value <= 0) return '';
  return value >= 1024 ** 3 ? `${(value / 1024 ** 3).toFixed(1)} GB` : `${(value / 1024 ** 2).toFixed(1)} MB`;
}

export function updateMode(info: UpdateInfo): UpdateMode {
  if (info.hot) return 'hot';
  return info.fullRequired ? 'full-required' : 'full';
}

export function updateSummary(info: UpdateInfo): string {
  const mode = updateMode(info);
  if (mode === 'hot' && info.hot) {
    return `可热更新：只需下载约 ${size(info.hot.size)} 的变更文件，下载后重启即可生效。`;
  }
  if (mode === 'full-required') {
    const reason = info.fullReason || '本次更新无法热更新，必须下载完整安装包进行更新。';
    return `${reason}${info.size ? `完整安装包约 ${size(info.size)}。` : ''}`;
  }
  return `有新版本可供下载${info.size ? `（约 ${size(info.size)}）` : ''}。`;
}

export function updateFullButtonLabel(info: UpdateInfo) {
  if (updateMode(info) === 'hot') {
    const total = size(info.size);
    return total ? `下载完整安装包（约 ${total}）` : '下载完整安装包';
  }
  return '下载完整安装包';
}

export function updateProgressLabel(task: UpdateTask) {
  if (task.hot) {
    if (task.phase === 'done') return '热更新已准备好，重启后生效';
    if (task.phase === 'error') return '热更新失败';
    return '正在下载热更新';
  }
  if (task.phase === 'done') return '下载完成';
  if (task.phase === 'error') return '下载失败';
  return '正在下载更新';
}

export function fullUpdateRequest(info: UpdateInfo): UpdateInfo {
  if (!info.hot) return info;
  return { ...info, hot: undefined };
}
