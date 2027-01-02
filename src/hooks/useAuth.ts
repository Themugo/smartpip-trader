import { useState, useEffect, useCallback, useRef } from 'react';
import { supabase, supabaseConfigured, AUTH_TIMEOUT_MS, type User } from '../lib/supabase';

export interface OnboardingProfile {
  name: string;
  tradingGoal: string;
  experience: 'beginner' | 'intermediate' | 'advanced';
  riskTolerance: 'conservative' | 'moderate' | 'aggressive';
  preferredMarkets: string[];
}

export interface AuthState {
  user: User | null;
  loading: boolean;
  hasCompletedOnboarding: boolean;
  authError: string | null;
  isOffline: boolean;
}

export function useAuth() {
  const [state, setState] = useState<AuthState>({
    user: null,
    loading: true,
    hasCompletedOnboarding: false,
    authError: null,
    isOffline: false,
  });

  const authEpoch=useRef(0);
  const signedOut=useRef(false);
  useEffect(() => {
    if (!supabaseConfigured) {
      setState({user:null,loading:false,hasCompletedOnboarding:true,authError:null,isOffline:true});
      return;
    }
    let active=true;
    const initialEpoch=++authEpoch.current;
    const resolveOnboarding=async(user:User)=>{
      try {
        const {data,error}=await supabase.from('profiles').select('onboarding_completed').eq('id',user.id).maybeSingle();
        if(!error&&data)return Boolean(data.onboarding_completed);
      } catch { /* local onboarding is not authorization */ }
      return localStorage.getItem(`onboarding_completed:${user.id}`)==='true';
    };
    const apply=async(user:User|null,epoch:number)=>{
      if(!active||epoch!==authEpoch.current||(user&&signedOut.current))return;
      // Never leave a previous account principal mounted during profile lookup.
      setState({user,loading:false,hasCompletedOnboarding:user?localStorage.getItem(`onboarding_completed:${user.id}`)==='true':true,authError:null,isOffline:false});
      if(user){
        const completed=await resolveOnboarding(user);
        if(active&&epoch===authEpoch.current)setState(prev=>prev.user?.id===user.id?{...prev,hasCompletedOnboarding:completed}:prev);
      }
    };
    const timeout=window.setTimeout(()=>{
      if(active&&authEpoch.current===initialEpoch){
        authEpoch.current++;
        setState({user:null,loading:false,hasCompletedOnboarding:true,authError:'Authentication service unavailable',isOffline:true});
      }
    },AUTH_TIMEOUT_MS);
    void supabase.auth.getSession().then(({data,error})=>{
      if(error)throw error;
      if(active&&authEpoch.current===initialEpoch){window.clearTimeout(timeout);void apply(data.session?.user??null,initialEpoch)}
    }).catch(()=>{
      if(active&&authEpoch.current===initialEpoch){window.clearTimeout(timeout);setState({user:null,loading:false,hasCompletedOnboarding:true,authError:'Could not reach authentication service',isOffline:true})}
    });
    const {data:{subscription}}=supabase.auth.onAuthStateChange((_event,session)=>{
      if(session?.user&&signedOut.current)return;
      const epoch=++authEpoch.current;window.clearTimeout(timeout);
      // Do not await or call another Supabase auth operation inside its callback.
      window.setTimeout(()=>{void apply(session?.user??null,epoch)},0);
    });
    return()=>{active=false;window.clearTimeout(timeout);subscription.unsubscribe()};
  },[]);

  const signIn = useCallback(async (email: string, password: string) => {
    signedOut.current=false;
    const { data, error } = await supabase.auth.signInWithPassword({ email, password });
    if (error) throw error;
    return data;
  }, []);

  const signUp = useCallback(async (email: string, password: string) => {
    signedOut.current=false;
    const { data, error } = await supabase.auth.signUp({ email, password });
    if (error) throw error;
    return data;
  }, []);

  const resetPassword = useCallback(async (email: string, redirectTo?: string) => {
    const { error } = await supabase.auth.resetPasswordForEmail(email.trim(), {
      redirectTo: redirectTo || `${window.location.origin}/`,
    });
    if (error) throw error;
  }, []);

  const signOut = useCallback(async () => {
    signedOut.current=true;
    authEpoch.current++;
    setState({ user: null, loading: false, hasCompletedOnboarding: true, authError: null, isOffline: false });
    try {
      const { error } = await supabase.auth.signOut();
      if (error) throw error;
    } catch {
      // Network error or unreachable — clear local state anyway
      console.warn('[Auth] signOut request failed');
      // Never print authentication exception content or remove other projects' sessions.
      if (supabaseConfigured) {
        const key=`sb-${new URL(import.meta.env.VITE_SUPABASE_URL).hostname.split('.')[0]}-auth-token`;
        localStorage.removeItem(key);
      }
    } finally {
      authEpoch.current++;
      setState({ user: null, loading: false, hasCompletedOnboarding: true, authError: null, isOffline: true });
    }
  }, []);

  const retryAuth = useCallback(() => {
    setState((prev) => ({ ...prev, loading: true, authError: null }));
    // Re-trigger the effect by remounting — simplest reliable approach
    window.location.reload();
  }, []);

  const completeOnboarding = useCallback(async (profile?: OnboardingProfile) => {
    if (state.user && supabaseConfigured) {
      const payload = {
        id: state.user.id,
        full_name: profile?.name || state.user.user_metadata?.full_name || null,
        trading_goal: profile?.tradingGoal || null,
        experience: profile?.experience || 'beginner',
        risk_tolerance: profile?.riskTolerance || 'moderate',
        preferred_markets: profile?.preferredMarkets || [],
        onboarding_completed: true,
        updated_at: new Date().toISOString(),
      };
      const { error } = await supabase.from('profiles').upsert(payload);
      if (error) throw error;
    }
    if (state.user) localStorage.setItem(`onboarding_completed:${state.user.id}`, 'true');
    setState((prev) => prev.user?.id===state.user?.id?{ ...prev, hasCompletedOnboarding: true }:prev);
  }, [state.user]);

  const showLoginModal = new URLSearchParams(window.location.search).get('login') === '1';

  return {
    ...state,
    signIn,
    signUp,
    resetPassword,
    signOut,
    retryAuth,
    completeOnboarding,
    showLoginModal,
  };
}
