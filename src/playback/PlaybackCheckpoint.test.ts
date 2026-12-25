/**
 * 断线、换流及手动重试的播放断点测试；参考 PlaybackCheckpoint、HlsDeck。
 * 模拟进度、跳转与临时不可用时间轴，校验断点和有限插值。依赖 Vitest，运行 npm test -- PlaybackCheckpoint。
 */
import {describe,it,expect} from 'vitest';
import {PlaybackCheckpoint} from './PlaybackCheckpoint';

describe('progress through HLS media reloads',()=>{
  it('keeps the last valid position while a ready element reports invalid time during a reset',()=>{
    const video={readyState:4,currentTime:13.25,paused:true,ended:false,playbackRate:1};
    const checkpoint=new PlaybackCheckpoint(video,0,()=>0);checkpoint.capture();
    for(const time of [NaN,Infinity,-1]){video.currentTime=time;expect(checkpoint.read()).toBe(13.25);}
    video.currentTime=0;expect(checkpoint.read()).toBe(0);
  });
  it('retains the displayed progress when reload resets currentTime to zero',()=>{
    let clock=0;const video={readyState:4,currentTime:12,paused:false,ended:false,playbackRate:1.5};
    const checkpoint=new PlaybackCheckpoint(video,0,()=>clock);checkpoint.capture();
    video.readyState=0;video.currentTime=0;clock=200;checkpoint.capture();
    expect(checkpoint.read()).toBeCloseTo(12.3);
  });
  it('does not advance a user-paused video during a disconnected reload',()=>{
    let clock=0;const video={readyState:4,currentTime:12,paused:true,ended:false,playbackRate:1};
    const checkpoint=new PlaybackCheckpoint(video,0,()=>clock);checkpoint.capture();
    video.readyState=0;video.currentTime=0;clock=5000;
    expect(checkpoint.read()).toBe(12);
  });
  it('retains a backwards seek instead of restoring the previous higher position',()=>{
    const video={readyState:4,currentTime:12,paused:true,ended:false,playbackRate:1};
    const checkpoint=new PlaybackCheckpoint(video,0,()=>0);checkpoint.capture();video.currentTime=2;checkpoint.capture();
    video.readyState=0;video.currentTime=0;expect(checkpoint.read()).toBe(2);
  });
  it('does not turn a long disconnected wait into skipped content',()=>{
    let clock=0;const video={readyState:4,currentTime:12,paused:false,ended:false,playbackRate:1};
    const checkpoint=new PlaybackCheckpoint(video,0,()=>clock);checkpoint.capture();video.readyState=0;video.currentTime=0;clock=20000;
    expect(checkpoint.read()).toBe(12.25);
  });
});
