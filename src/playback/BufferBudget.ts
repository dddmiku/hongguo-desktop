import {knownDuration} from './timeline';

const rateLimit=(rate:number)=>Number.isFinite(rate)?Math.max(.75,Math.min(3,rate)):1;
type BufferTimeline={duration?:number;position?:number;generatedEnd?:number;fragmentDuration?:number;wholeEpisode?:boolean};

export function playbackBufferConfig(rate:number,warming:boolean,paused=false,timeline:BufferTimeline={}){
  const speed=rateLimit(rate);
  const end=Math.max(knownDuration(timeline.duration),knownDuration(timeline.generatedEnd));
  const position=Number.isFinite(timeline.position)?Math.max(0,timeline.position!):0;
  // EVENT manifests may still be growing. Use the source duration when known,
  // otherwise follow the produced edge until the next playlist update arrives.
  const remaining=Math.max(0,end-position)+(knownDuration(timeline.fragmentDuration)||2);
  const forward=paused&&end?Math.max(18,remaining):Math.max(18,speed*8);
  return warming?{
    maxBufferLength:timeline.wholeEpisode&&end?Math.max(0,remaining):Math.max(6,speed*4),
    maxMaxBufferLength:timeline.wholeEpisode&&end?Math.max(0,remaining):Math.max(12,speed*6),
    maxBufferSize:timeline.wholeEpisode&&end?Math.max(32*1024*1024,Math.min(256*1024*1024,Math.ceil(remaining*2*1024*1024))):8*1024*1024,backBufferLength:3,
  }:{
    maxBufferLength:forward,maxMaxBufferLength:paused&&end?forward:Math.max(30,speed*10),maxBufferSize:12*1024*1024,backBufferLength:8,
  };
}

type BufferConfig=ReturnType<typeof playbackBufferConfig>;
/** Preserve hls.js capacity reductions instead of undoing them on every UI update. */
export class PlaybackBufferBudget {
  private ceilings=new WeakMap<BufferConfig,number>();
  capacityLimited(config:BufferConfig){
    // HLS also reduces maxMaxBufferLength for fragment-tracker repairs. Only an
    // explicit BUFFER_FULL_ERROR is evidence of capacity pressure worth retaining.
    if(Number.isFinite(config.maxMaxBufferLength))this.ceilings.set(config,Math.min(this.ceilings.get(config)??Infinity,Math.max(0,config.maxMaxBufferLength)));
  }
  apply(config:BufferConfig,rate:number,paused:boolean,timeline:BufferTimeline){
    const next=playbackBufferConfig(rate,false,paused,timeline);
    next.maxMaxBufferLength=Math.min(next.maxMaxBufferLength,this.ceilings.get(config)??Infinity);
    next.maxBufferLength=Math.min(next.maxBufferLength,next.maxMaxBufferLength);
    Object.assign(config,next);
  }
}
