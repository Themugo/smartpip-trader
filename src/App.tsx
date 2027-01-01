import { useCallback, useEffect, useState } from 'react';
import { AuthModal } from './components/AuthModal';
import { OnboardingWizard } from './components/OnboardingWizard';
import { EndUserShell, type EndUserView } from './components/EndUserShell';
import { EndUserDashboard } from './components/EndUserDashboard';
import { feedState } from "./lib/marketPresentation";
import { TabContent } from './components/TabContent';
import { useAuth } from './hooks/useAuth';
import { useDerivTicks } from './hooks/useDerivTicks';
import { api, type AccountContext } from './lib/api';
import { supabaseConfigured } from './lib/supabase';

export default function App() {
  const auth=useAuth();
  // Unmount all private workspace state when the authenticated principal changes.
  return <Terminal key={auth.user?.id??'public'} auth={auth}/>;
}

function Terminal({auth}:{auth:ReturnType<typeof useAuth>}) {
  const [view,setView]=useState<EndUserView>('trade');
  const [showAuth,setShowAuth]=useState(false);
  const [onboarded,setOnboarded]=useState(false);
  const [authWaitEnded,setAuthWaitEnded]=useState(false);
  const [account,setAccount]=useState<AccountContext|null>(null);
  const [accountError,setAccountError]=useState<string|null>(null);
  const [now,setNow]=useState(Date.now());
  const {tickData,switchSymbol,reconnect}=useDerivTicks('R_100');
  useEffect(()=>{const timer=window.setInterval(()=>setNow(Date.now()),1000);return()=>window.clearInterval(timer)},[]);
  useEffect(()=>{if(!auth.loading)return;const timer=window.setTimeout(()=>setAuthWaitEnded(true),8000);return()=>window.clearTimeout(timer)},[auth.loading]);
  const setAccountContext=useCallback((next:AccountContext|null)=>{setAccount(next);setAccountError(null)},[]);
  useEffect(()=>{
    if(!auth.user) return;
    let active=true;
    const refresh=async()=>{try{const response=await api.accountContext.get();if(active){setAccount(response.data);setAccountError(response.error)}}catch{if(active){setAccount(null);setAccountError('Account service unavailable.')}}};
    void refresh();const timer=window.setInterval(()=>void refresh(),15000);
    return()=>{active=false;window.clearInterval(timer)};
  },[auth.user]);
  const activeAccount=account?.expires_at&&Date.parse(account.expires_at)<=now?null:account;
  const openAuth=()=>{if(supabaseConfigured)setShowAuth(true);else setView('settings')};
  if(auth.user&&!auth.hasCompletedOnboarding&&!onboarded) return <OnboardingWizard onComplete={async p=>{await auth.completeOnboarding(p);setOnboarded(true)}} onSkip={async()=>{await auth.completeOnboarding();setOnboarded(true)}}/>;
  return <EndUserShell user={auth.user} view={view} onViewChange={setView} onSignIn={openAuth} authConfigured={supabaseConfigured}
    onSignOut={()=>{void (async()=>{await api.accountContext.disconnect();setAccount(null);await auth.signOut()})()}}
    feed={feedState(tickData,now)} account={activeAccount}>
    {auth.loading&&!authWaitEnded&&<div role="status" className="connection-notice">Checking SmartPip session · Public market preview remains available</div>}
    {showAuth&&!auth.user&&<AuthModal onSignIn={auth.signIn} onSignUp={auth.signUp} onResetPassword={auth.resetPassword} onClose={()=>setShowAuth(false)}/>}
    <EndUserDashboard view={view} user={auth.user} ticks={tickData} feed={feedState(tickData,now)} now={now} account={activeAccount}
      accountError={accountError} onAccountChange={setAccountContext} onSwitchSymbol={switchSymbol} onReconnect={reconnect}
      onAccounts={()=>setView('settings')} onTrade={()=>setView('trade')} onSignIn={openAuth}
      research={auth.user&&view==='research'?<TabContent tickData={tickData}/>:null}/>
  </EndUserShell>;
}
