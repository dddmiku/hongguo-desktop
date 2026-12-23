/**
 * 红果桌面剧集资料。参考 详情统计和公共季数解析。
 * 从 series 提取评分、演职员和题材 → 排除已放入详情标题区的季数标签。
 * 依赖 React 和 detail-metadata，episodeCount 可选。
 */
import { genreTags } from '../season-info';
import { Bookmark, Flame, MessageSquare, Star, ThumbsUp } from 'lucide-react';
import { useState } from 'react';
import type { Series } from '../../shared/contracts';
import { compactCount, metricValue, scoreValue } from '../detail-metadata';

interface Props { series: Series; episodeCount?: number; }

function CreditAvatar({ name, avatar }: { name: string; avatar?: string }) {
  const [failed, setFailed] = useState(false), [loaded, setLoaded] = useState(false);
  const source = avatar ? avatar.replace(/^http:\/\//i, 'https://') : '';
  const showImage = !failed && /^https:\/\//i.test(source);
  return <span className="detail-credit-avatar">
    {(!showImage || !loaded) && <span className="detail-credit-placeholder">{name.slice(0, 1)}</span>}
    {showImage && <img src={source} alt="" loading="lazy" onLoad={() => setLoaded(true)} onError={() => setFailed(true)} />}
  </span>;
}

export default function DetailMetadata({ series, episodeCount = 0 }: Props) {
  const text = (value: unknown, max = 160) => typeof value === 'string' ? value.trim().slice(0, max) : '';
  const score = scoreValue(text(series.score, 30));
  const scoreCount = compactCount(series.scoreCount);
  const heat = metricValue(text(series.heatText, 80), series.hotScore);
  const favorite = metricValue(text(series.favoriteText, 80), series.followCount);
  const like = metricValue(text(series.likeText, 80), series.diggCount);
  const comments = compactCount(series.commentCount);
  const stats = [
    { id: 'score', icon: <Star size={15} />, label: '评分', value: score, note: scoreCount ? `${scoreCount}人评分` : '' },
    { id: 'heat', icon: <Flame size={15} />, label: '红果热度值', value: heat },
    { id: 'favorite', icon: <Bookmark size={15} />, label: '累计收藏量', value: favorite },
    { id: 'like', icon: <ThumbsUp size={15} />, label: '累计点赞', value: like },
  ].filter(item => !!item.value);
  const total = episodeCount > 0 ? episodeCount : series.totalEpisodes > 0 ? series.totalEpisodes : 0;
  const producer = text(series.producer, 120) || text(series.copyright, 120);
  const facts = [
    { label: '集数', value: total > 0 ? `全 ${total} 集` : '' },
    { label: '状态', value: text(series.status, 30) },
    { label: '上线时间', value: text(series.premiere, 40) },
  ].filter(item => !!item.value);
  const tags = Array.from(new Set(genreTags(series).map(value => text(value, 80)).filter(Boolean)))
    .filter(tag => !/^全\s*\d+\s*集$/u.test(tag) && !/^红果热度值/u.test(tag)).slice(0, 14);
  const cast = (Array.isArray(series.cast) ? series.cast : []).flatMap(person => {
    if (!person || typeof person.name !== 'string') return [];
    const name = text(person.name, 80);
    if (!name) return [];
    const kind = text(person.kind, 30), role = text(person.role, 80), avatar = text(person.avatar, 3000);
    return [{ name, kind, role, ...(/^https?:\/\//.test(avatar) ? { avatar } : {}) }];
  }).slice(0, 20);
  const creditPriority = (kind: string) => kind === '主演' ? 0 : kind === '配角' ? 1 : kind === '出品方' ? 2 : 3;
  const credits = [...cast];
  if (producer && !credits.some(person => person.name === producer)) credits.push({ name: producer, kind: '出品方', role: '' });
  credits.sort((a, b) => creditPriority(a.kind) - creditPriority(b.kind));
  if (!stats.length && !facts.length && !tags.length && !credits.length && !comments) return null;

  return <section className="detail-info" aria-label="剧集资料">
    {stats.length > 0 && <div className="detail-stats">{stats.map(item => <div className={`detail-stat detail-stat-${item.id}`} key={item.id}>
      <span className="detail-stat-label">{item.icon}{item.label}</span>
      <strong>{item.value}</strong>
      {item.note && <small>{item.note}</small>}
    </div>)}</div>}
    {facts.length > 0 && <div className="detail-info-block">
      <h3>基本信息</h3>
      <dl className="detail-facts">{facts.map(item => <div key={item.label}><dt>{item.label}</dt><dd>{item.value}</dd></div>)}</dl>
    </div>}
    {tags.length > 0 && <div className="detail-info-block">
      <div className="detail-tag-list" aria-label="作品标签">{tags.map(tag => <span key={tag}>{tag}</span>)}</div>
    </div>}
    {credits.length > 0 && <div className="detail-info-block">
      <h3>演职与出品</h3>
      <div className="detail-credits">{credits.slice(0, 12).map((person, index) => <div className="detail-credit" key={`${person.name}-${person.kind || 'cast'}-${index}`}>
        <CreditAvatar name={person.name} avatar={person.avatar} />
        <div><strong>{person.name}</strong><small>{[person.kind, person.role && person.role !== person.kind ? (/^饰/.test(person.role) ? person.role : `饰 ${person.role}`) : ''].filter(Boolean).join(' · ') || '演员'}</small></div>
      </div>)}</div>
    </div>}
    {comments && <div className="detail-review-count"><MessageSquare size={15} /><span>剧评</span><strong>· {comments}</strong></div>}
  </section>;
}
