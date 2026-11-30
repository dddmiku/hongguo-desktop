import {describe,expect,it} from 'vitest';
import {PlaybackBufferBudget,playbackBufferConfig} from './BufferBudget';

describe('倍速适配的播放器前向缓冲',()=>{
  it('三倍速时预热保留4秒现实播放量，活动槽保留8秒',()=>{
    expect(playbackBufferConfig(3,true)).toMatchObject({maxBufferLength:12,maxMaxBufferLength:18});
    expect(playbackBufferConfig(3,false)).toMatchObject({maxBufferLength:24,maxMaxBufferLength:30});
  });
  it('整集预热把前向容量设为从起点到片尾，避免切集只交付一小段',()=>{
    expect(playbackBufferConfig(3,true,false,{duration:80,position:0,wholeEpisode:true})).toMatchObject({maxBufferLength:82,maxMaxBufferLength:82});
  });
  it('正常倍速保留当前基线且异常速率回退到1倍速',()=>{
    expect(playbackBufferConfig(1,true)).toMatchObject({maxBufferLength:6,maxMaxBufferLength:12});
    expect(playbackBufferConfig(1,false)).toMatchObject({maxBufferLength:18,maxMaxBufferLength:30});
    expect(playbackBufferConfig(Number.NaN,true)).toEqual(playbackBufferConfig(1,true));
  });
  it('暂停目标是当前集片尾，163秒片源不会在60秒后停读',()=>{
    for(const rate of [.75,1,3,Number.NaN]){
      const paused=playbackBufferConfig(rate,false,true,{duration:163,position:4});
      expect(paused.maxBufferLength).toBeGreaterThanOrEqual(159);
      expect(paused.maxMaxBufferLength).toBeGreaterThanOrEqual(159);
      expect(paused.backBufferLength).toBe(playbackBufferConfig(rate,false).backBufferLength);
    }
  });
  it('暂停预缓冲不扩大下一集预热预算，恢复播放使用正常预算',()=>{
    expect(playbackBufferConfig(3,true,true)).toEqual(playbackBufferConfig(3,true));
    expect(playbackBufferConfig(3,false,false)).toEqual(playbackBufferConfig(3,false));
  });
  it('原地快退重算剩余时长，未知时长EVENT跟随生成终点',()=>{
    const late=playbackBufferConfig(3,false,true,{duration:163,position:100});
    const earlier=playbackBufferConfig(3,false,true,{duration:163,position:4});
    expect(earlier.maxBufferLength-late.maxBufferLength).toBe(96);
    expect(playbackBufferConfig(3,false,true,{generatedEnd:90,position:4}).maxMaxBufferLength).toBeGreaterThanOrEqual(86);
    expect(playbackBufferConfig(3,false,true,{generatedEnd:163,position:4}).maxMaxBufferLength).toBeGreaterThanOrEqual(159);
    const unknown=playbackBufferConfig(3,false,true,{duration:Infinity,position:NaN,generatedEnd:NaN});
    expect(unknown).toEqual(playbackBufferConfig(3,false));
  });
  it('设置刷新、恢复窗口和重新暂停不撤销HLS的容量降级',()=>{
    const budget=new PlaybackBufferBudget(),config=playbackBufferConfig(3,true);
    const timeline={duration:163,position:4};
    budget.apply(config,3,true,timeline);
    config.maxMaxBufferLength=42; // hls.js reduced this after a SourceBuffer quota error.
    budget.capacityLimited(config);
    budget.apply(config,1,true,timeline);
    expect(config.maxMaxBufferLength).toBe(42);
    expect(config.maxBufferLength).toBe(42);
    budget.apply(config,3,false,timeline);
    expect(config.maxMaxBufferLength).toBe(30);
    budget.apply(config,3,true,{duration:300,position:0});
    expect(config.maxMaxBufferLength).toBe(42);
    const nextEngine=playbackBufferConfig(3,true);
    budget.apply(nextEngine,3,true,timeline);
    expect(nextEngine.maxMaxBufferLength).toBeGreaterThanOrEqual(159);
  });
  it('正常播放恢复基线，随后再次暂停可以重新缓到片尾',()=>{
    const budget=new PlaybackBufferBudget(),config=playbackBufferConfig(3,true),timeline={duration:163,position:4};
    budget.apply(config,3,true,timeline);budget.apply(config,3,false,timeline);
    expect(config).toEqual(playbackBufferConfig(3,false));
    budget.apply(config,3,true,timeline);
    expect(config.maxMaxBufferLength).toBeGreaterThanOrEqual(159);
  });
  it('暖槽尚未提交时已发生的容量降级也保留',()=>{
    const budget=new PlaybackBufferBudget(),config=playbackBufferConfig(3,true);
    config.maxMaxBufferLength=10;budget.capacityLimited(config);
    budget.apply(config,3,true,{duration:163,position:4});
    expect(config.maxMaxBufferLength).toBe(10);
  });
  it('分片跟踪器修复造成的临时减容不误判为内存配额上限',()=>{
    const budget=new PlaybackBufferBudget(),config=playbackBufferConfig(3,true),timeline={duration:163,position:4};
    budget.apply(config,3,false,timeline);config.maxMaxBufferLength=15;
    budget.apply(config,3,true,timeline);
    expect(config.maxMaxBufferLength).toBeGreaterThanOrEqual(159);
  });
});
