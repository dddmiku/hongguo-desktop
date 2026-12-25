/**
 * 记录 PC 播放断点，参考 HlsDeck 换流时媒体元素暂时清空的生命周期。
 * 捕获可用进度 → 断流时短时插值 → 手动重试、兼容切换或重连读取。
 * 依赖 HTMLVideoElement 的只读状态、起点秒数和可选单调毫秒时钟；不访问网络。
 */
type VideoState=Pick<HTMLVideoElement,'readyState'|'currentTime'|'paused'|'ended'|'playbackRate'>;

/** Keep the last displayed position when an HLS reload empties the media element. */
export class PlaybackCheckpoint {
  private position:number;
  private sampledAt:number;
  private playing=false;
  private rate=1;
  constructor(private video:VideoState,start:number,private now=()=>performance.now()){
    this.position=Number.isFinite(start)?Math.max(0,start):0;this.sampledAt=now();
  }
  capture(){
    const {readyState,currentTime,playbackRate}=this.video;
    if(readyState<2||!Number.isFinite(currentTime)||currentTime<0)return false;
    this.position=currentTime;this.sampledAt=this.now();
    this.playing=!this.video.paused&&!this.video.ended;
    this.rate=Number.isFinite(playbackRate)&&playbackRate>0?playbackRate:1;
    return true;
  }
  read(){
    if(this.capture())return this.position;
    // Interpolate at most one normal timeupdate interval; waiting for a network
    // timeout must never skip seconds that were not actually displayed.
    return Math.max(0,this.position+(this.playing?Math.min(250,Math.max(0,this.now()-this.sampledAt))*this.rate/1000:0));
  }
}
