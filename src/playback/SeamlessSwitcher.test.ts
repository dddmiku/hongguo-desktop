/**
 * 红果 PC 双槽切集及退出回归。参考 SeamlessSwitcher、Player.nextPaint 的交接顺序。
 * 用可控 prepare、展示、绘制与释放回调模拟接管、同集改定位、重入、取消、晚到及异常，核实归属、重试和回收。
 * 依赖 Vitest；运行 node node_modules/vitest/vitest.mjs run src/playback/SeamlessSwitcher.test.ts，无需网络。
 */
import { afterEach, describe, it, expect, vi } from 'vitest';
import { SeamlessSwitcher, type PlaybackTarget, type PreparationHandoff, type PreparedDeck } from './SeamlessSwitcher';
import { MediaSessionTaskError } from './MediaSessionLease';
const target=(episode:number,start=0):PlaybackTarget=>({seriesId:'12345678',episode,quality:'1080p',start});
function fixture(afterPresent?:()=>Promise<void>){
  const events:string[]=[],requests:{index:number;target:PlaybackTarget;signal:AbortSignal;prewarm:boolean;handoff?:PreparationHandoff;resolve:(value:PreparedDeck)=>void;reject:(error:Error)=>void}[]=[],promote=vi.fn<(index:number,target:PlaybackTarget)=>void>();
  let painted!:()=>void;
  const controller=new SeamlessSwitcher({prepare:(index,wanted,signal,prewarm=false,handoff)=>new Promise<PreparedDeck>((resolve,reject)=>requests.push({index,target:wanted,signal,prewarm,handoff,resolve,reject})),promote,present:(next,previous)=>events.push(`present:${next.target.episode}:was:${previous?.target.episode||0}`),afterPresent:afterPresent??(()=>new Promise<void>(resolve=>{painted=resolve;}))});
  const resolve=(n:number)=>{const r=requests[n];const deck={index:r.index,target:r.target,release:vi.fn<() => void | Promise<void>>(()=>{events.push(`release:${r.target.episode}`);})};r.resolve(deck);return deck;};
  return {controller,requests,events,promote,resolve,paint:()=>painted()};
}
const tick=async()=>{await Promise.resolve();await Promise.resolve();};
describe('切集时的释放边界',()=>{
  afterEach(()=>vi.useRealTimers());
  it('同集重建在原准备任务中采纳最后定位，不改暖槽、其他集或已提交目标',async()=>{
    const f=fixture(),c=f.controller;
    const first=c.select(target(1));await tick();const original=f.resolve(0);await first;
    const second=target(2),warming=c.warm(second);await tick();
    expect(c.seekPending(second,6)).toBe(false);
    f.resolve(1);await warming;
    const retry=target(1,4),pending=c.select(retry,false,true);
    expect(c.seekPending(retry,5)).toBe(true);
    await vi.waitFor(()=>expect(f.requests).toHaveLength(3));
    const notify=vi.fn();f.requests[2].handoff!.onSeek=notify;
    expect(c.seekPending(second,7)).toBe(false);
    expect(c.seekPending(retry,9)).toBe(true);
    expect(notify).toHaveBeenCalledOnce();expect(original.target.start).toBe(0);
    expect(f.requests[2].target.start).toBe(9);
    f.resolve(2);await pending;
    expect(c.seekPending(retry,1)).toBe(false);
    expect(c.current?.target.start).toBe(9);expect(f.requests).toHaveLength(3);
    await c.close();
  });
  it.each(['present','afterPresent'] as const)('%s 同步重入切集，必须先等旧槽绘制和实际回收再复用',async phase=>{
    vi.useFakeTimers();
    const prepared:number[]=[],released:number[]=[],paints:(()=>void)[]=[];
    let finishRelease!:()=>void,nested!:Promise<PreparedDeck|null>;
    const controller:SeamlessSwitcher<PreparedDeck>=new SeamlessSwitcher<PreparedDeck>({
      async prepare(index,wanted){
        const ep=wanted.episode;prepared.push(ep);
        return {index,target:wanted,release(){
          released.push(ep);
          if(ep===1)return new Promise<void>(resolve=>{finishRelease=resolve;});
        }};
      },
      present(deck){if(phase==='present'&&deck.target.episode===2)nested=controller.select(target(3));},
      afterPresent(){
        if(phase==='afterPresent'&&!paints.length)nested=controller.select(target(3));
        return new Promise<void>(resolve=>paints.push(resolve));
      },
    });
    await controller.select(target(1));await controller.select(target(2));await vi.advanceTimersByTimeAsync(0);
    expect(prepared).toEqual([1,2]);expect(released).toEqual([]);
    paints[0]();await vi.advanceTimersByTimeAsync(0);
    expect(prepared).toEqual([1,2]);expect(released).toEqual([1]);
    finishRelease();await vi.advanceTimersByTimeAsync(0);
    expect(prepared).toEqual([1,2,3]);expect((await nested)?.index).toBe(0);
    paints[1]();await vi.advanceTimersByTimeAsync(0);await controller.close();
    expect(released).toEqual([1,2,3]);
  });
  it('展示回调抛错时旧槽仍回收一次，关闭可回收已接管的新槽',async()=>{
    const released:number[]=[],afterPresent=vi.fn(async()=>{});
    const controller=new SeamlessSwitcher<PreparedDeck>({
      async prepare(index,wanted){return {index,target:wanted,release(){released.push(wanted.episode);}};},
      present(deck){if(deck.target.episode===2)throw new Error('presentation interrupted');},afterPresent,
    });
    await controller.select(target(1));await expect(controller.select(target(2))).resolves.toBeNull();
    expect(afterPresent).not.toHaveBeenCalled();expect(released).toEqual([1]);
    await controller.close();expect(released).toEqual([1,2]);
  });
  it('展示期间同步退出须等待旧槽的异步回收，不再启动绘制',async()=>{
    vi.useFakeTimers();
    let finishRelease!:()=>void,closing!:Promise<void>;
    const released:number[]=[],closed=vi.fn(),afterPresent=vi.fn(async()=>{});
    const controller:SeamlessSwitcher<PreparedDeck>=new SeamlessSwitcher<PreparedDeck>({
      async prepare(index,wanted){return {index,target:wanted,release(){
        released.push(wanted.episode);
        if(wanted.episode===1)return new Promise<void>(resolve=>{finishRelease=resolve;});
      }};},
      present(deck){if(deck.target.episode===2)closing=controller.close().then(closed);},afterPresent,
    });
    await controller.select(target(1));await controller.select(target(2));await vi.advanceTimersByTimeAsync(0);
    expect(afterPresent).not.toHaveBeenCalled();expect(closed).not.toHaveBeenCalled();
    finishRelease();await closing;await controller.close();
    expect(released.sort()).toEqual([1,2]);expect(closed).toHaveBeenCalledOnce();
  });
  it.each(['warm','select'] as const)('%s 忽略 abort 时退出仍立即释放当前槽，晚到的解码槽只回收一次',async action=>{
    vi.useFakeTimers();
    const f=fixture(),first=f.controller.select(target(1));await tick();const current=f.resolve(0);await first;
    const pending=f.controller[action](target(2));await tick();
    const closed=vi.fn(),closing=f.controller.close().then(closed);await vi.advanceTimersByTimeAsync(0);
    expect(f.requests[1].signal.aborted).toBe(true);
    expect(current.release).toHaveBeenCalledOnce();expect(f.controller.current).toBeNull();expect(closed).toHaveBeenCalledOnce();
    const late=f.resolve(1);await expect(pending).resolves.toBeNull();await closing;await f.controller.close();
    expect(late.release).toHaveBeenCalledOnce();expect(current.release).toHaveBeenCalledOnce();
    expect(f.events).not.toContain('present:2:was:1');
  });
  it('退出不等待挂起的绘制，也不启动已排队的下一集；迟到绘制不得二次释放',async()=>{
    vi.useFakeTimers();
    const f=fixture(),first=f.controller.select(target(1));await tick();const previous=f.resolve(0);await first;
    const second=f.controller.select(target(2));await tick();const current=f.resolve(1);await second;
    const warm=f.controller.warm(target(3)),warmDone=vi.fn();void warm.then(warmDone);
    const closed=vi.fn(),closing=f.controller.close().then(closed);await vi.advanceTimersByTimeAsync(0);
    expect(previous.release).toHaveBeenCalledOnce();expect(current.release).toHaveBeenCalledOnce();
    expect(closed).toHaveBeenCalledOnce();expect(warmDone).toHaveBeenCalledWith(null);
    f.paint();await closing;await warm;expect(previous.release).toHaveBeenCalledOnce();expect(f.requests).toHaveLength(2);
  });
  it('已取消的暖槽返回前不阻塞退出，迟到的槽被回收且排队的手动切集不再开始',async()=>{
    vi.useFakeTimers();
    const f=fixture(),first=f.controller.select(target(1));await tick();const current=f.resolve(0);await first;
    const warm=f.controller.warm(target(2));await tick();const manual=f.controller.select(target(3));await tick();
    expect(f.requests[1].signal.aborted).toBe(true);
    const closed=vi.fn();void f.controller.close().then(closed);await vi.advanceTimersByTimeAsync(0);
    expect(current.release).toHaveBeenCalledOnce();expect(closed).toHaveBeenCalledOnce();
    const late=f.resolve(1);await expect(Promise.all([warm,manual])).resolves.toEqual([null,null]);
    expect(late.release).toHaveBeenCalledOnce();expect(f.requests).toHaveLength(2);
  });
  it.each(['warm','cancel','paint'] as const)('退出等待 %s 已取得的槽异步释放完成，不重复释放',async mode=>{
    vi.useFakeTimers();
    const f=fixture(),first=f.controller.select(target(1));await tick();const original=f.resolve(0);await first;
    const warming=f.controller.warm(target(2));await tick();const prepared=f.resolve(1);await warming;
    let finish!:()=>void;
    (mode==='paint'?original:prepared).release.mockImplementation(()=>new Promise<void>(resolve=>{finish=resolve;}));
    if(mode==='paint'){await f.controller.select(target(2));f.paint();await tick();}
    if(mode==='cancel')f.controller.cancelPending();
    const closed=vi.fn(),closing=f.controller.close().then(closed);await vi.advanceTimersByTimeAsync(0);
    expect(original.release).toHaveBeenCalledOnce();expect(prepared.release).toHaveBeenCalledOnce();
    expect(closed).not.toHaveBeenCalled();finish();await closing;expect(closed).toHaveBeenCalledOnce();
  });
  it.each(['throw','reject'] as const)('绘制回调 %s 不阻止释放旧槽或下一集预热',async mode=>{
    vi.useFakeTimers();
    const f=fixture(()=>{const error=new Error('paint unavailable');if(mode==='throw')throw error;return Promise.reject(error);});
    const first=f.controller.select(target(1));await tick();const old=f.resolve(0);await first;
    const second=f.controller.select(target(2));await tick();const current=f.resolve(1);const committed=await second;
    const warm=f.controller.warm(target(3));await vi.advanceTimersByTimeAsync(0);
    expect(committed).toBe(current);expect(old.release).toHaveBeenCalledOnce();expect(f.requests).toHaveLength(3);
    const next=f.resolve(2);await expect(warm).resolves.toBe(next);await f.controller.close();
    expect(next.release).toHaveBeenCalledOnce();expect(current.release).toHaveBeenCalledOnce();
  });
});
describe('解码后原子切集',()=>{
  it('手动选择接管同目标自动切集，旧自动提交守卫失效不能取消新选择',async()=>{
    const f=fixture(),first=f.controller.select(target(1));await tick();f.resolve(0);await first;
    let automaticAllowed=true;
    const automatic=f.controller.select(target(2),true,false,()=>automaticAllowed);await tick();
    automaticAllowed=false;
    const manual=f.controller.select(target(2),false,false,()=>true);
    const next=f.resolve(1);
    await expect(automatic).resolves.toBeNull();
    await expect(manual).resolves.toBe(next);
    expect(f.requests[1].signal.aborted).toBe(false);
    expect(f.controller.current).toBe(next);expect(next.release).not.toHaveBeenCalled();f.paint();await f.controller.close();
  });
  it('新首帧准备之前不提交或释放当前画面，提交后等待绘制才释放旧槽',async()=>{const f=fixture();const first=f.controller.select(target(1));await tick();const old=f.resolve(0);await first;const second=f.controller.select(target(2));await tick();expect(f.controller.current).toBe(old);expect(old.release).not.toHaveBeenCalled();expect(f.events).toEqual(['present:1:was:0']);const next=f.resolve(1);await second;expect(f.controller.current).toBe(next);expect(old.release).not.toHaveBeenCalled();f.paint();await tick();expect(f.events).toEqual(['present:1:was:0','present:2:was:1','release:1']);});
  it('切集时复用进行中的完整预热，且不重新申请解码槽',async()=>{const f=fixture();const first=f.controller.select(target(1));await tick();f.resolve(0);await first;const warming=f.controller.warm(target(2));await tick();expect(f.requests[1].prewarm).toBe(true);expect(f.controller.current?.target.episode).toBe(1);const switching=f.controller.select(target(2),true);await tick();expect(f.requests).toHaveLength(2);expect(f.requests[1].prewarm).toBe(true);const warm=f.resolve(1);await expect(warming).resolves.toBe(warm);await expect(switching).resolves.toBe(warm);expect(f.controller.current).toBe(warm);f.paint();});
  it('未接管暖槽不提前交接，自动切集提升时只通知适配器一次',async()=>{
    vi.useFakeTimers();
    const f=fixture(),first=f.controller.select(target(1));await tick();f.resolve(0);await first;
    const warming=f.controller.warm(target(2));await tick();
    expect(f.requests[1].prewarm).toBe(true);expect(f.requests[1].handoff?.promoted).toBe(false);expect(f.promote).not.toHaveBeenCalled();
    const switching=f.controller.select(target(2),true),duplicate=f.controller.select(target(2),true);
    expect(f.requests[1].handoff?.promoted).toBe(true);
    expect(f.promote).toHaveBeenCalledExactlyOnceWith(1,f.requests[1].target);
    const deck=f.resolve(1);
    await expect(warming).resolves.toBe(deck);
    await expect(switching).resolves.toBeNull();
    await expect(duplicate).resolves.toBe(deck);
    expect(f.controller.current).toBe(deck);f.paint();await f.controller.close();
  });
  it('快速连续切集取消过期准备，旧画面保持直到最后请求已解码',async()=>{const f=fixture();const first=f.controller.select(target(1));await tick();const old=f.resolve(0);await first;const stale=f.controller.select(target(2));await tick();const last=f.controller.select(target(3));await tick();expect(f.requests[1].signal.aborted).toBe(true);const discarded=f.resolve(1);await stale;await tick();expect(discarded.release).toHaveBeenCalledOnce();expect(f.controller.current).toBe(old);f.resolve(2);await last;expect(f.controller.current?.target.episode).toBe(3);expect(f.events).not.toContain('present:2:was:1');f.paint();});
  it('失败不会丢当前画面，原观看集数仍然可靠',async()=>{const f=fixture();const first=f.controller.select(target(8,30));await tick();const old=f.resolve(0);await first;const fail=f.controller.select(target(9));await tick();f.requests[1].reject(new Error('source unavailable'));await expect(fail).rejects.toThrow('source unavailable');expect(f.controller.current).toBe(old);expect(f.controller.current?.target.start).toBe(30);expect(old.release).not.toHaveBeenCalled();});
  it('已完成暖槽取消时会释放，关闭也释放活动槽',async()=>{const f=fixture();const first=f.controller.select(target(1));await tick();const old=f.resolve(0);await first;f.controller.warm(target(2));await tick();const warm=f.resolve(1);await tick();f.controller.cancelPending();expect(warm.release).toHaveBeenCalledOnce();await f.controller.close();expect(old.release).toHaveBeenCalledOnce();});
  it('一个后台槽，不预empt正在手动准备的集数',async()=>{const f=fixture();const first=f.controller.select(target(1));await tick();f.resolve(0);await first;const manual=f.controller.select(target(4));await tick();f.controller.warm(target(2));await tick();expect(f.requests).toHaveLength(2);f.resolve(1);await manual;f.paint();});
  it('播放源故障可以强制重建同一集零秒，不被相同目标短路',async()=>{const f=fixture();const first=f.controller.select(target(1));await tick();f.resolve(0);await first;const retry=f.controller.select(target(1),false,true);await tick();expect(f.requests).toHaveLength(2);f.resolve(1);await retry;expect(f.events).toContain('present:1:was:1');f.paint();});
  it('跨季同号首集使用另一槽预热并在原槽绘制后才释放',async()=>{const f=fixture();const first=f.controller.select(target(1));await tick();const old=f.resolve(0);await first;const next={...target(1),seriesId:'87654321'};const warm=f.controller.warm(next);await tick();expect(f.requests[1].index).toBe(1);const prepared=f.resolve(1);await warm;expect(f.controller.prepared(next)).toBe(true);await f.controller.select(next,true);expect(f.requests).toHaveLength(2);expect(f.controller.current).toBe(prepared);expect(old.release).not.toHaveBeenCalled();f.paint();await tick();expect(old.release).toHaveBeenCalledOnce();});
  it('等待首帧期间关闭自动播放或切换账号不会提交下季',async()=>{const f=fixture();const first=f.controller.select(target(1));await tick();const old=f.resolve(0);await first;let allowed=true;const next=f.controller.select({...target(1),seriesId:'87654321'},true,false,()=>allowed);await tick();allowed=false;const rejected=f.resolve(1);await expect(next).resolves.toBeNull();expect(f.controller.current).toBe(old);expect(rejected.release).toHaveBeenCalledOnce();expect(f.events).toEqual(['present:1:was:0','release:1']);});
  it('取消未完成暖槽后新请求等待旧槽清理，不并行占用第三个解码器',async()=>{const f=fixture();const first=f.controller.select(target(1));await tick();f.resolve(0);await first;const warm=f.controller.warm(target(2));await tick();const next=f.controller.select(target(3));await tick();expect(f.requests).toHaveLength(2);expect(f.requests[1].signal.aborted).toBe(true);const stale=f.resolve(1);await warm;await tick();expect(stale.release).toHaveBeenCalledOnce();expect(f.requests).toHaveLength(3);f.resolve(2);await next;f.paint();});
  it('迟到取消槽的异步释放完成之前不会启动替代解码',async()=>{const f=fixture();const first=f.controller.select(target(1));await tick();f.resolve(0);await first;const warm=f.controller.warm(target(2));await tick();const next=f.controller.select(target(3));const stale=f.resolve(1);let freed!:()=>void;stale.release=vi.fn(()=>new Promise<void>(resolve=>{freed=resolve;}));await tick();expect(f.requests).toHaveLength(2);expect(stale.release).toHaveBeenCalledOnce();freed();await warm;await tick();expect(f.requests).toHaveLength(3);f.resolve(2);await next;f.paint();});
  it('当前条件已经不允许提交时不会额外申请下一季槽',async()=>{const f=fixture();const first=f.controller.select(target(1));await tick();const old=f.resolve(0);await first;await expect(f.controller.select({...target(1),seriesId:'87654321'},true,false,()=>false)).resolves.toBeNull();expect(f.requests).toHaveLength(1);expect(f.controller.current).toBe(old);});
});

describe('下一集预热的有界网络恢复',()=>{
  afterEach(()=>vi.useRealTimers());
  const playing=async()=>{const f=fixture();const first=f.controller.select(target(1));await tick();f.resolve(0);await first;return f;};
  it.each([
    new TypeError('Failed to fetch'),
    new DOMException('Request timed out','TimeoutError'),
    new Error("Error invoking remote method 'api:request': Error: fetch failed"),
    new Error("Error invoking remote method 'api:request': TimeoutError: The operation was aborted due to timeout"),
  ])('暂时网络错误 %s 在当前集继续播放时退避重试并保留暖槽',async error=>{
    vi.useFakeTimers();const f=await playing(),old=f.controller.current;
    const warming=f.controller.warm(target(2));await tick();f.requests[1].reject(error);
    await vi.advanceTimersByTimeAsync(999);expect(f.requests).toHaveLength(2);
    await vi.advanceTimersByTimeAsync(1);expect(f.requests).toHaveLength(3);
    expect(f.requests[2].signal).toBe(f.requests[1].signal);expect(f.requests[2].prewarm).toBe(true);
    const prepared=f.resolve(2);await expect(warming).resolves.toBe(prepared);
    expect(f.controller.current).toBe(old);expect(f.controller.prepared(target(2))).toBe(true);
    await f.controller.close();
  });
  it.each([
    new Error('这一集暂不可播放'),new Error('登录态已失效'),new Error('视频转码失败'),
    new TypeError('Cannot read properties of undefined'),new DOMException('network error','AbortError'),
  ])('稳定业务或取消错误 %s 不重复预热',async error=>{
    vi.useFakeTimers();const f=await playing(),warming=f.controller.warm(target(2));
    await tick();f.requests[1].reject(error);await expect(warming).resolves.toBeNull();
    await vi.advanceTimersByTimeAsync(60000);expect(f.requests).toHaveLength(2);
    await f.controller.close();
  });
  it('同目标重复预热共享预算，原请求加两次重试后停止',async()=>{
    vi.useFakeTimers();const f=await playing(),warming=f.controller.warm(target(2));
    await tick();const duplicate=f.controller.warm(target(2));f.requests[1].reject(new TypeError('fetch failed'));
    await vi.advanceTimersByTimeAsync(1000);expect(f.requests).toHaveLength(3);
    const another=f.controller.warm(target(2));f.requests[2].reject(new Error('ECONNRESET'));
    await vi.advanceTimersByTimeAsync(2999);expect(f.requests).toHaveLength(3);
    await vi.advanceTimersByTimeAsync(1);expect(f.requests).toHaveLength(4);
    f.requests[3].reject(new DOMException('Timed out','TimeoutError'));
    await expect(Promise.all([warming,duplicate,another])).resolves.toEqual([null,null,null]);
    await vi.advanceTimersByTimeAsync(60000);expect(f.requests).toHaveLength(4);
    await f.controller.close();
  });
  it.each(['cancelPending','close'] as const)('退避期间 %s 立即终止后续预热',async action=>{
    vi.useFakeTimers();const f=await playing(),warming=f.controller.warm(target(2));
    await tick();f.requests[1].reject(new TypeError('fetch failed'));await vi.advanceTimersByTimeAsync(0);
    await f.controller[action]();await expect(warming).resolves.toBeNull();
    expect(f.requests[1].signal.aborted).toBe(true);
    await vi.advanceTimersByTimeAsync(60000);expect(f.requests).toHaveLength(2);
    await f.controller.close();
  });
  it('改集取消旧退避，新的用户请求立即开始',async()=>{
    vi.useFakeTimers();const f=await playing(),warming=f.controller.warm(target(2));
    await tick();f.requests[1].reject(new TypeError('fetch failed'));await vi.advanceTimersByTimeAsync(0);
    const switching=f.controller.select(target(3));await vi.advanceTimersByTimeAsync(0);
    expect(f.requests).toHaveLength(3);expect(f.requests[2].target.episode).toBe(3);expect(f.requests[2].prewarm).toBe(false);
    f.resolve(2);await switching;f.paint();await expect(warming).resolves.toBeNull();
    await vi.advanceTimersByTimeAsync(60000);expect(f.requests).toHaveLength(3);await f.controller.close();
  });
  it('同目标用户选择接管退避中的 operation，不等待退避或重开预算',async()=>{
    vi.useFakeTimers();const f=await playing(),warming=f.controller.warm(target(2));
    await tick();f.requests[1].reject(new TypeError('fetch failed'));
    await vi.advanceTimersByTimeAsync(1000);expect(f.requests).toHaveLength(3);
    f.requests[2].reject(new TypeError('fetch failed'));await vi.advanceTimersByTimeAsync(0);
    const switching=f.controller.select(target(2));const failed=expect(switching).rejects.toThrow('fetch failed');
    await vi.advanceTimersByTimeAsync(0);expect(f.requests).toHaveLength(4);
    expect(f.requests[3].signal).toBe(f.requests[1].signal);
    f.requests[3].reject(new TypeError('fetch failed'));await failed;await expect(warming).resolves.toBeNull();
    await vi.advanceTimersByTimeAsync(60000);expect(f.requests).toHaveLength(4);await f.controller.close();
  });
  it('显式前台选择的网络错误按原语义立即失败，不做后台退避',async()=>{
    vi.useFakeTimers();const f=await playing(),switching=f.controller.select(target(2));
    await tick();f.requests[1].reject(new TypeError('fetch failed'));
    await expect(switching).rejects.toThrow('fetch failed');await vi.advanceTimersByTimeAsync(60000);
    expect(f.requests).toHaveLength(2);await f.controller.close();
  });
  it('自动接管一秒退避仍等剩余时间，保留原operation的第三次恢复机会',async()=>{
    vi.useFakeTimers();const f=await playing(),warming=f.controller.warm(target(2));
    await tick();f.requests[1].reject(new TypeError('Failed to fetch'));await vi.advanceTimersByTimeAsync(250);
    const switching=f.controller.select(target(2),true);await vi.advanceTimersByTimeAsync(0);expect(f.requests).toHaveLength(2);
    await vi.advanceTimersByTimeAsync(749);expect(f.requests).toHaveLength(2);
    await vi.advanceTimersByTimeAsync(1);expect(f.requests).toHaveLength(3);
    f.requests[2].reject(new TypeError('Failed to fetch'));await vi.advanceTimersByTimeAsync(2999);expect(f.requests).toHaveLength(3);
    await vi.advanceTimersByTimeAsync(1);expect(f.requests).toHaveLength(4);
    expect(f.requests[3].signal).toBe(f.requests[1].signal);expect(f.requests[3].prewarm).toBe(true);
    const prepared=f.resolve(3);await expect(switching).resolves.toBe(prepared);await warming;f.paint();await f.controller.close();
  });
  it('自动接管三秒退避与重复接管不重新开三次预算',async()=>{
    vi.useFakeTimers();const f=await playing(),warming=f.controller.warm(target(2));
    await tick();f.requests[1].reject(new TypeError('Failed to fetch'));await vi.advanceTimersByTimeAsync(1000);
    f.requests[2].reject(new TypeError('Failed to fetch'));await vi.advanceTimersByTimeAsync(500);
    const first=f.controller.select(target(2),true),duplicate=f.controller.select(target(2),true);
    const failures=Promise.all([expect(first).resolves.toBeNull(),expect(duplicate).rejects.toThrow('Failed to fetch')]);
    await vi.advanceTimersByTimeAsync(2499);expect(f.requests).toHaveLength(3);
    await vi.advanceTimersByTimeAsync(1);expect(f.requests).toHaveLength(4);
    f.requests[3].reject(new TypeError('Failed to fetch'));await failures;await expect(warming).resolves.toBeNull();
    await vi.advanceTimersByTimeAsync(60000);expect(f.requests).toHaveLength(4);await f.controller.close();
  });
  it('自动接管后用户同目标选择仍立即接管，后续失败不再后台重复',async()=>{
    vi.useFakeTimers();const f=await playing(),warming=f.controller.warm(target(2));
    await tick();f.requests[1].reject(new TypeError('Failed to fetch'));await vi.advanceTimersByTimeAsync(250);
    const automatic=f.controller.select(target(2),true),manual=f.controller.select(target(2),false);
    const failures=Promise.all([expect(automatic).resolves.toBeNull(),expect(manual).rejects.toThrow('Failed to fetch')]);
    await vi.advanceTimersByTimeAsync(0);expect(f.requests).toHaveLength(3);f.requests[2].reject(new TypeError('Failed to fetch'));
    await failures;await warming;await vi.advanceTimersByTimeAsync(60000);expect(f.requests).toHaveLength(3);await f.controller.close();
  });
  it.each(['cancelPending','close'] as const)('自动接管后的退避期间 %s 立即终止且不提交新槽',async action=>{
    vi.useFakeTimers();const f=await playing(),old=f.controller.current,warming=f.controller.warm(target(2));
    await tick();f.requests[1].reject(new TypeError('Failed to fetch'));await vi.advanceTimersByTimeAsync(250);
    const switching=f.controller.select(target(2),true);await vi.advanceTimersByTimeAsync(0);
    await f.controller[action]();await expect(switching).resolves.toBeNull();await warming;
    await vi.advanceTimersByTimeAsync(60000);expect(f.requests).toHaveLength(2);
    expect(f.events).not.toContain('present:2:was:1');if(action==='cancelPending')expect(f.controller.current).toBe(old);await f.controller.close();
  });
  it('自动接管后的退避改目标立即取消，新用户目标不等待旧预算',async()=>{
    vi.useFakeTimers();const f=await playing(),warming=f.controller.warm(target(2));
    await tick();f.requests[1].reject(new TypeError('Failed to fetch'));await vi.advanceTimersByTimeAsync(250);
    const automatic=f.controller.select(target(2),true),manual=f.controller.select(target(3));await vi.advanceTimersByTimeAsync(0);
    expect(f.requests).toHaveLength(3);expect(f.requests[2].target.episode).toBe(3);expect(f.requests[1].signal.aborted).toBe(true);
    await expect(automatic).resolves.toBeNull();await warming;f.resolve(2);await manual;f.paint();
    await vi.advanceTimersByTimeAsync(60000);expect(f.requests).toHaveLength(3);await f.controller.close();
  });
  it.each([new Error('这一集暂不可播放'),new Error('登录态已失效'),new Error('视频转码失败')])('自动接管后业务错误 %s 不消耗网络重试预算',async error=>{
    vi.useFakeTimers();const f=await playing(),warming=f.controller.warm(target(2));await tick();
    const switching=f.controller.select(target(2),true),failed=expect(switching).rejects.toThrow(error.message);
    f.requests[1].reject(error);await failed;await warming;await vi.advanceTimersByTimeAsync(60000);expect(f.requests).toHaveLength(2);await f.controller.close();
  });
});

describe('下一集片源瞬态失败的有界恢复',()=>{
  afterEach(()=>vi.useRealTimers());
  const transient=()=>new MediaSessionTaskError('手机播放接口暂时不可用，请稍后重试当前集');
  const playing=async()=>{const f=fixture();const first=f.controller.select(target(1));await tick();f.resolve(0);await first;return f;};
  it('后台预热遇到会话内瞬态片源错误时退避重试并保留暖槽',async()=>{
    vi.useFakeTimers();const f=await playing(),old=f.controller.current;
    const warming=f.controller.warm(target(2));await tick();f.requests[1].reject(transient());
    await vi.advanceTimersByTimeAsync(999);expect(f.requests).toHaveLength(2);
    await vi.advanceTimersByTimeAsync(1);expect(f.requests).toHaveLength(3);
    const prepared=f.resolve(2);await expect(warming).resolves.toBe(prepared);
    expect(f.controller.current).toBe(old);expect(f.controller.prepared(target(2))).toBe(true);
    await f.controller.close();
  });
  it('本集结束后自动接管遇到瞬态片源错误会重试，不直接停在错误条',async()=>{
    vi.useFakeTimers();const f=await playing();
    const switching=f.controller.select(target(2),true);await tick();
    f.requests[1].reject(transient());
    await vi.advanceTimersByTimeAsync(999);expect(f.requests).toHaveLength(2);
    await vi.advanceTimersByTimeAsync(1);expect(f.requests).toHaveLength(3);
    const prepared=f.resolve(2);await expect(switching).resolves.toBe(prepared);
    expect(f.controller.current).toBe(prepared);f.paint();await f.controller.close();
  });
  it('用户手动选择下一集仍立即报告片源错误，不隐藏为后台重试',async()=>{
    vi.useFakeTimers();const f=await playing();
    const switching=f.controller.select(target(2));await tick();
    f.requests[1].reject(transient());
    await expect(switching).rejects.toThrow('手机播放接口暂时不可用，请稍后重试当前集');
    await vi.advanceTimersByTimeAsync(60000);expect(f.requests).toHaveLength(2);
    await f.controller.close();
  });
  it('服务端错误码优先：稳定的访问限制即使文案像网络错误也不重试',async()=>{
    vi.useFakeTimers();const f=await playing();
    const switching=f.controller.select(target(2),true);await tick();
    f.requests[1].reject(new MediaSessionTaskError('Failed to fetch','MEDIA_ACCESS_RESTRICTED'));
    await expect(switching).rejects.toThrow('Failed to fetch');
    await vi.advanceTimersByTimeAsync(60000);expect(f.requests).toHaveLength(2);
    await f.controller.close();
  });
  it('新服务端错误码 UPSTREAM_UNAVAILABLE 在自动接管时按同一有界预算重试',async()=>{
    vi.useFakeTimers();const f=await playing();
    const switching=f.controller.select(target(2),true);await tick();
    f.requests[1].reject(new MediaSessionTaskError('手机播放接口暂时不可用，请稍后重试','UPSTREAM_UNAVAILABLE'));
    await vi.advanceTimersByTimeAsync(1000);expect(f.requests).toHaveLength(3);
    const prepared=f.resolve(2);await expect(switching).resolves.toBe(prepared);
    f.paint();await f.controller.close();
  });
});
