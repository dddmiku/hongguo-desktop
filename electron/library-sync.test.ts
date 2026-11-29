import {afterEach,beforeEach,describe,expect,it,vi} from 'vitest';
import {LibrarySyncController,type SyncContext,type SyncResult} from './library-sync';
const library={history:[],favorites:[]};

describe('event-driven library synchronization',()=>{
  beforeEach(()=>{vi.useFakeTimers();vi.setSystemTime(1700000000000);});
  afterEach(()=>vi.useRealTimers());
  const setup=()=>{
    const load=vi.fn(async(_context:SyncContext):Promise<SyncResult>=>({library,warnings:[]})),publish=vi.fn();
    const sync=new LibrarySyncController({load,publish,library:()=>library});
    sync.setAccount('a');return {sync,load,publish};
  };
  it('account and online state changes never schedule a cloud request',async()=>{
    const {sync,load}=setup();
    await vi.advanceTimersByTimeAsync(600000);expect(load).not.toHaveBeenCalled();
    sync.setOnline(false);sync.setOnline(true);sync.setAccount('b');
    await vi.advanceTimersByTimeAsync(600000);expect(load).not.toHaveBeenCalled();expect(vi.getTimerCount()).toBe(0);
    sync.dispose();
  });
  it('every completed explicit navigation request refreshes, including the same tab without a cooldown',async()=>{
    const {sync,load}=setup();
    await sync.request();await sync.request();await sync.request();expect(load).toHaveBeenCalledTimes(3);
    await vi.advanceTimersByTimeAsync(600000);expect(load).toHaveBeenCalledTimes(3);sync.dispose();
  });
  it('coalesces overlapping navigation and manual triggers into the in-flight request',async()=>{
    const {sync,load,publish}=setup();let release!:(result:SyncResult)=>void;
    load.mockImplementationOnce(()=>new Promise(resolve=>{release=resolve;}));
    const first=sync.request(),second=sync.request(true),third=sync.request();await Promise.resolve();
    expect(load).toHaveBeenCalledTimes(1);release({library,warnings:[]});
    await Promise.all([first,second,third]);expect(publish).toHaveBeenCalledTimes(1);sync.dispose();
  });
  it('keeps partial results and never retries until a new explicit request',async()=>{
    const {sync,load}=setup();load.mockResolvedValueOnce({library,warnings:['云端暂时不可用，已保留本机记录']});
    expect((await sync.request()).library).toBe(library);await vi.advanceTimersByTimeAsync(600000);
    expect(load).toHaveBeenCalledTimes(1);await sync.request();expect(load).toHaveBeenCalledTimes(2);sync.dispose();
  });
  it('rejected work does not create a delayed retry',async()=>{
    const {sync,load}=setup();load.mockRejectedValueOnce(new Error('offline'));
    await expect(sync.request(true)).rejects.toThrow('offline');await vi.advanceTimersByTimeAsync(600000);
    expect(load).toHaveBeenCalledTimes(1);expect(vi.getTimerCount()).toBe(0);await sync.request();expect(load).toHaveBeenCalledTimes(2);sync.dispose();
  });
  it('reconnect alone never refreshes and explicit offline refresh explains how to retry',async()=>{
    const {sync,load}=setup();sync.setOnline(false);await sync.request();
    await expect(sync.request(true)).rejects.toThrow('请联网后点击刷新');expect(load).not.toHaveBeenCalled();
    sync.setOnline(true);await vi.advanceTimersByTimeAsync(600000);expect(load).not.toHaveBeenCalled();
    await sync.request();expect(load).toHaveBeenCalledTimes(1);sync.dispose();
  });
  it('discards stale work across logout and login to the same uid without an unsolicited replacement request',async()=>{
    const {sync,load,publish}=setup();let release!:(result:SyncResult)=>void;
    load.mockImplementationOnce(()=>new Promise(resolve=>{release=resolve;}));
    const pending=sync.request();await Promise.resolve();sync.setAccount('local');sync.setAccount('a');
    release({library,warnings:[]});await pending;await vi.advanceTimersByTimeAsync(600000);
    expect(publish).not.toHaveBeenCalled();expect(load).toHaveBeenCalledTimes(1);sync.dispose();
  });
  it('one explicitly requested new account sync waits for old work and preserves account isolation',async()=>{
    const {sync,load,publish}=setup();let release!:(result:SyncResult)=>void;
    load.mockImplementationOnce(()=>new Promise(resolve=>{release=resolve;}));
    const old=sync.request();await Promise.resolve();sync.setAccount('b');const next=sync.request();
    release({library,warnings:[]});await Promise.all([old,next]);
    expect(load).toHaveBeenCalledTimes(2);expect(load.mock.calls.map(call=>call[0].uid)).toEqual(['a','b']);
    expect(publish).toHaveBeenCalledTimes(1);sync.dispose();
  });
  it('drops a queued trigger if its account changes again before the old request finishes',async()=>{
    const {sync,load}=setup();let release!:(result:SyncResult)=>void;
    load.mockImplementationOnce(()=>new Promise(resolve=>{release=resolve;}));
    const old=sync.request();await Promise.resolve();sync.setAccount('b');const queued=sync.request();sync.setAccount('c');
    release({library,warnings:[]});await Promise.all([old,queued]);expect(load).toHaveBeenCalledTimes(1);sync.dispose();
  });
  it('logout and disposal suppress work and late publication',async()=>{
    const {sync,load,publish}=setup();let release!:(result:SyncResult)=>void;
    load.mockImplementationOnce(()=>new Promise(resolve=>{release=resolve;}));const pending=sync.request();await Promise.resolve();
    sync.dispose();release({library,warnings:[]});await pending;await sync.request(true);
    expect(load).toHaveBeenCalledTimes(1);expect(publish).not.toHaveBeenCalled();
  });
});
