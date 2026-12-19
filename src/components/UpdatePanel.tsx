import { Download } from 'lucide-react';
import type { UpdateInfo, UpdateTask } from '../../shared/contracts';
import { bytes } from './ui';
import { updateFullButtonLabel, updateProgressLabel, updateSummary } from './update-copy';

export function UpdateCard({ update, downloadMode, onDownload }: {
  update: UpdateInfo;
  downloadMode: 'hot' | 'full' | null;
  onDownload: (hot: boolean) => void;
}) {
  return <div className="update-card">
    <div>
      <h3>红果桌面 {update.version}</h3>
      <p>{update.notes || '有新版本可供下载。'}</p>
      <p className="update-summary">{updateSummary(update)}</p>
    </div>
    <div className="update-actions">
      {update.hot && <button className="btn primary" onClick={() => onDownload(true)} disabled={downloadMode !== null}>
        <Download size={16} />{downloadMode === 'hot' ? '正在下载…' : '下载热更新'}
      </button>}
      <button className={update.hot ? 'btn secondary' : 'btn primary'} onClick={() => onDownload(false)} disabled={downloadMode !== null}>
        <Download size={16} />{downloadMode === 'full' ? '正在下载…' : updateFullButtonLabel(update)}
      </button>
    </div>
  </div>;
}

export function UpdateProgress({ task }: { task: UpdateTask }) {
  return <div className="update-progress" role="status">
    <div>
      <span>{updateProgressLabel(task)}</span>
      <span>{bytes(task.downloaded)}{task.total ? ` / ${bytes(task.total)}` : ''}</span>
    </div>
    <progress max={task.total || 1} value={task.downloaded} />
    {task.error && <p className="inline-error">{task.error}</p>}
  </div>;
}
