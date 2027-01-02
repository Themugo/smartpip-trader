import { act, renderHook, waitFor } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';

const mock=vi.hoisted(()=>{
  let finishInitial:(value:unknown)=>void=()=>{};
  let event:((name:string,session:unknown)=>void)|undefined;
  const getSession=vi.fn(()=>new Promise(resolve=>{finishInitial=resolve}));
  return {getSession,finishInitial:(value:unknown)=>finishInitial(value),
    emit:(name:string,session:unknown)=>event?.(name,session),
    onAuthStateChange:vi.fn((callback:typeof event)=>{event=callback;return {data:{subscription:{unsubscribe:vi.fn()}}}}),
    signOut:vi.fn(async()=>({error:null})),
    profile:vi.fn(async()=>({data:{onboarding_completed:true},error:null}))};
});
vi.mock('../lib/supabase',()=>({
  supabaseConfigured:true,AUTH_TIMEOUT_MS:5000,
  supabase:{auth:{getSession:mock.getSession,onAuthStateChange:mock.onAuthStateChange,signOut:mock.signOut},
    from:()=>({select:()=>({eq:()=>({maybeSingle:mock.profile})})})}
}));
import { useAuth } from '../hooks/useAuth';

describe('auth principal isolation',()=>{
  it('does not restore a signed-out principal from pending initial or late auth events',async()=>{
    const {result}=renderHook(()=>useAuth());
    await act(async()=>{mock.emit('SIGNED_IN',{user:{id:'fixture-user'}})});
    await waitFor(()=>expect(result.current.user?.id).toBe('fixture-user'));
    await act(async()=>{await result.current.signOut()});
    await act(async()=>{
      mock.finishInitial({data:{session:{user:{id:'fixture-old'}}},error:null});
      mock.emit('TOKEN_REFRESHED',{user:{id:'fixture-user'}});
      await new Promise(resolve=>setTimeout(resolve,10));
    });
    expect(result.current.user).toBeNull();
    expect(result.current.loading).toBe(false);
  });
});
