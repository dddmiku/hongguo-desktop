import { SlidersHorizontal, X } from 'lucide-react';
import type { KeyboardEvent as ReactKeyboardEvent } from 'react';
import type { CatalogFilterGroup } from '../catalog-cache';
import { categoryKeys, categorySelected } from '../catalog-filters';
import type { CatalogSelection, CategoryKey } from '../catalog-filters';

interface Props {
  groups: CatalogFilterGroup[];
  selected: CatalogSelection;
  loading: boolean;
  error: string;
  onChange: (patch: Partial<CatalogSelection>) => void;
  onRetry: () => void;
}

function moveOptionFocus(event: ReactKeyboardEvent<HTMLDivElement>) {
  if (!['ArrowLeft', 'ArrowRight', 'ArrowUp', 'ArrowDown', 'Home', 'End'].includes(event.key)) return;
  const buttons = Array.from(event.currentTarget.querySelectorAll<HTMLButtonElement>('button'));
  const index = buttons.indexOf(event.target as HTMLButtonElement);
  if (index < 0 || !buttons.length) return;
  event.preventDefault();
  let next = index;
  if (event.key === 'ArrowUp' || event.key === 'ArrowDown') {
    const current = buttons[index].getBoundingClientRect(), down = event.key === 'ArrowDown';
    const candidates = buttons.map((button, position) => ({ position, rect: button.getBoundingClientRect() }))
      .filter(({ rect }) => down ? rect.top > current.top + 1 : rect.top < current.top - 1);
    candidates.sort((a, b) => Math.abs(a.rect.top - current.top) - Math.abs(b.rect.top - current.top) ||
      Math.abs(a.rect.left + a.rect.width / 2 - current.left - current.width / 2) - Math.abs(b.rect.left + b.rect.width / 2 - current.left - current.width / 2));
    if (candidates.length) next = candidates[0].position;
  } else {
    next = event.key === 'Home' ? 0 : event.key === 'End' ? buttons.length - 1 :
      (index + (event.key === 'ArrowRight' ? 1 : -1) + buttons.length) % buttons.length;
  }
  buttons[next].focus();
}

export default function CatalogCategories({ groups, selected, loading, error, onChange, onRetry }: Props) {
  const selectedFilters = groups.flatMap(group => {
    const key = categoryKeys[group.type], option = group.items.find(item => item.id === selected[key]);
    return option ? [{ key, group: group.name, name: option.name }] : [];
  });
  const reset = () => {
    const patch: Partial<CatalogSelection> = {};
    for (const key of Object.values(categoryKeys)) patch[key] = '';
    onChange(patch);
  };
  const pick = (key: CategoryKey, value: string) => onChange({ [key]: value });
  // Classification stays visible even when an older saved preference was collapsed.
  // Keep the upstream order stable so selecting a category never moves the user's target.
  return <section className="category-shelf expanded" aria-label="剧集分类">
    <div className="category-shelf-heading">
      <span className="category-shelf-title"><SlidersHorizontal size={15} />按分类找剧</span>
      <div className="category-summary" aria-label="已选分类">
        {selectedFilters.length ? selectedFilters.map(option => <button type="button" key={option.key} title={option.group + '：' + option.name} onClick={() => pick(option.key, '')} aria-label={'移除' + option.name + '筛选'}><span>{option.name}</span><X size={11} /></button>) : <span>{categorySelected(selected) ? '筛选已保存' : '全部条件'}</span>}
      </div>
      {categorySelected(selected) && <button type="button" className="category-reset" onClick={reset}>重置筛选</button>}
    </div>
    <div className="category-rows">
      {groups.map(group => {
        const key = categoryKeys[group.type], hasCurrent = group.items.some(option => option.id === selected[key]);
        return <div className={'category-row category-' + key} key={group.type} role="group" aria-label={group.name}>
          <span className="category-row-label">{group.name}</span>
          <div className="category-options" onKeyDown={moveOptionFocus}>
            <button type="button" tabIndex={hasCurrent ? -1 : 0} className={!selected[key] ? 'active' : ''} aria-pressed={!selected[key]} onClick={() => pick(key, '')}>全部</button>
            {group.items.map(option => <button type="button" key={option.id} tabIndex={selected[key] === option.id ? 0 : -1} className={selected[key] === option.id ? 'active' : ''} aria-pressed={selected[key] === option.id} onClick={() => pick(key, option.id)}>{option.name}</button>)}
          </div>
        </div>;
      })}
      {!groups.length && <div className="category-loading" role="status">{loading ? '正在读取剧集分类…' : error ? '分类暂时未能加载' : '当前类型暂未提供分类'}</div>}
    </div>
    {error && <div className="category-error"><span>{groups.length ? '已保留最近分类。' : ''}{error}</span><button type="button" onClick={onRetry}>重试</button></div>}
  </section>;
}

