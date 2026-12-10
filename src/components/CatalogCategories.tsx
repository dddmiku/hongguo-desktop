import { ChevronDown, ChevronUp, Search, SlidersHorizontal, X } from 'lucide-react';
import { useEffect, useId, useRef, useState } from 'react';
import type { KeyboardEvent as ReactKeyboardEvent } from 'react';
import type { CatalogFilterGroup } from '../catalog-cache';
import { categoryKeys, categorySelected, prioritizeCategoryOptions } from '../catalog-filters';
import type { CatalogSelection, CategoryKey } from '../catalog-filters';

interface Props {
  groups: CatalogFilterGroup[];
  selected: CatalogSelection;
  scopeKey: string;
  loading: boolean;
  error: string;
  onChange: (patch: Partial<CatalogSelection>) => void;
  onRetry: () => void;
}

function moveOptionFocus(event: ReactKeyboardEvent<HTMLDivElement>) {
  if (!['ArrowLeft', 'ArrowRight', 'Home', 'End'].includes(event.key)) return;
  const buttons = Array.from(event.currentTarget.querySelectorAll<HTMLButtonElement>('button'));
  const index = buttons.indexOf(event.target as HTMLButtonElement);
  if (index < 0 || !buttons.length) return;
  event.preventDefault();
  const next = event.key === 'Home' ? 0 : event.key === 'End' ? buttons.length - 1 :
    (index + (event.key === 'ArrowRight' ? 1 : -1) + buttons.length) % buttons.length;
  buttons[next].focus();
}

export default function CatalogCategories({ groups, selected, scopeKey, loading, error, onChange, onRetry }: Props) {
  const id = useId();
  const [open, setOpen] = useState<string | null>(null), [query, setQuery] = useState('');
  const [placement, setPlacement] = useState({ above: false, height: 320 });
  const popup = useRef<HTMLDivElement>(null), search = useRef<HTMLInputElement>(null);
  const triggers = useRef(new Map<string, HTMLButtonElement>());
  const rows = useRef(new Map<string, HTMLDivElement>());
  const selectedFilters = groups.flatMap(group => {
    const key = categoryKeys[group.type], option = group.items.find(item => item.id === selected[key]);
    return option ? [{ key, group: group.name, name: option.name }] : [];
  });
  const close = (restoreFocus = false) => {
    const trigger = open ? triggers.current.get(open) : undefined;
    setOpen(null); setQuery('');
    if (restoreFocus) trigger?.focus();
  };
  useEffect(() => { setOpen(null); setQuery(''); }, [scopeKey, selected.expanded]);
  useEffect(() => { for (const row of rows.current.values()) row.scrollLeft = 0; },
    [scopeKey, selected.expanded, selected.theme, selected.setting, selected.background, selected.gender, selected.days, selected.status, selected.style]);
  useEffect(() => {
    if (!open) return;
    search.current?.focus();
    const outside = (event: Event) => {
      const target = event.target as Node | null;
      if (target && !popup.current?.contains(target) && !triggers.current.get(open)?.contains(target)) close();
    };
    const keyboard = (event: KeyboardEvent) => {
      if (event.key === 'Escape') { event.preventDefault(); close(true); }
    };
    const resize = () => close();
    document.addEventListener('pointerdown', outside);
    document.addEventListener('focusin', outside);
    document.addEventListener('keydown', keyboard);
    window.addEventListener('resize', resize);
    return () => { document.removeEventListener('pointerdown', outside); document.removeEventListener('focusin', outside); document.removeEventListener('keydown', keyboard); window.removeEventListener('resize', resize); };
  }, [open]);
  const reset = () => {
    const patch: Partial<CatalogSelection> = {};
    for (const key of Object.values(categoryKeys)) patch[key] = '';
    onChange(patch); close();
  };
  const pick = (key: CategoryKey, value: string, restoreFocus = false) => {
    onChange({ [key]: value }); close(restoreFocus);
  };
  return <section className={'category-shelf ' + (selected.expanded ? 'expanded' : 'collapsed')} aria-label="剧集分类">
    <div className="category-shelf-heading">
      <span className="category-shelf-title"><SlidersHorizontal size={15} />筛选</span>
      <div className="category-summary" aria-label="已选分类">
        {selectedFilters.length ? selectedFilters.map(option => <button type="button" key={option.key} title={option.group + '：' + option.name} onClick={() => pick(option.key, '')} aria-label={'移除' + option.name + '筛选'}><span>{option.name}</span><X size={11} /></button>) : <span>{categorySelected(selected) ? '筛选已保存' : '全部条件'}</span>}
      </div>
      {categorySelected(selected) && <button type="button" className="category-reset" onClick={reset}>重置筛选</button>}
      <button type="button" className="category-expand" aria-expanded={selected.expanded} aria-controls={id} onClick={() => onChange({ expanded: !selected.expanded })}>{selected.expanded ? '收起筛选' : '展开筛选'}{selected.expanded ? <ChevronUp size={14} /> : <ChevronDown size={14} />}</button>
    </div>
    {selected.expanded ? <div id={id} className="category-rows">
      {groups.map(group => {
        const key = categoryKeys[group.type], options = prioritizeCategoryOptions(group.items, selected[key]);
        const expanded = open === group.type, hasCurrent = options.some(option => option.id === selected[key]);
        const found = options.filter(option => option.name.toLocaleLowerCase().includes(query.trim().toLocaleLowerCase()));
        return <div className={'category-row category-' + key} key={group.type} role="group" aria-label={group.name}>
          <span className="category-row-label" title={group.name}>{group.name}</span>
          <div className="category-options" ref={element => { if (element) rows.current.set(group.type, element); else rows.current.delete(group.type); }} onKeyDown={moveOptionFocus}>
            <button type="button" tabIndex={hasCurrent ? -1 : 0} className={!selected[key] ? 'active' : ''} aria-pressed={!selected[key]} onClick={() => pick(key, '')}>全部</button>
            {options.map(option => <button type="button" key={option.id} tabIndex={selected[key] === option.id ? 0 : -1} className={selected[key] === option.id ? 'active' : ''} aria-pressed={selected[key] === option.id} onClick={() => pick(key, option.id)}>{option.name}</button>)}
          </div>
          <button type="button" className="category-more" ref={element => { if (element) triggers.current.set(group.type, element); else triggers.current.delete(group.type); }} aria-label={'更多' + group.name + '筛选'} aria-haspopup="dialog" aria-expanded={expanded} onClick={event => {
            const rect = event.currentTarget.getBoundingClientRect(), below = window.innerHeight - rect.bottom - 20, above = below < 220;
            setPlacement({ above, height: Math.max(140, Math.min(320, above ? rect.top - 20 : below)) });
            setOpen(expanded ? null : group.type); setQuery('');
          }}>更多<ChevronDown size={12} /></button>
          {expanded && <div ref={popup} className={'category-popover' + (placement.above ? ' above' : '')} style={{ maxHeight: placement.height }} role="dialog" aria-label={'更多' + group.name + '筛选'}>
            <div className="category-popover-heading"><strong>{group.name}</strong><button type="button" aria-label="关闭筛选选项" onClick={() => close(true)}><X size={15} /></button></div>
            <label className="category-search"><Search size={14} /><input ref={search} type="search" aria-label={'搜索' + group.name + '筛选'} placeholder="搜索分类" value={query} onChange={event => setQuery(event.target.value)} /></label>
            <div className="category-popover-options"><button type="button" className={!selected[key] ? 'active' : ''} aria-pressed={!selected[key]} onClick={() => pick(key, '', true)}>全部</button>{found.map(option => <button type="button" key={option.id} className={selected[key] === option.id ? 'active' : ''} aria-pressed={selected[key] === option.id} onClick={() => pick(key, option.id, true)}>{option.name}</button>)}</div>
            {!found.length && <p className="category-no-results" role="status">没有匹配的分类</p>}
          </div>}
        </div>;
      })}
      {!groups.length && <div className="category-loading" role="status">{loading ? '正在读取剧集分类…' : error ? '分类暂时未能加载' : '当前类型暂未提供分类'}</div>}
    </div> : <div id={id} hidden />}
    {error && <div className="category-error"><span>{groups.length ? '已保留最近分类。' : ''}{error}</span><button type="button" onClick={onRetry}>重试</button></div>}
  </section>;
}

