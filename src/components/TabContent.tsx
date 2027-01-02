// Existing research modules remain under the shared terminal shell.
import { Suspense, lazy, useState } from 'react';
import { TabErrorBoundary } from './TabErrorBoundary';
import { useRegimeDetection } from '../hooks/useRegimeDetection';
import { useTradeEvidence } from '../hooks/useTradeEvidence';
import { useMLAudit } from '../hooks/useMLAudit';
import { useShadowMode } from '../hooks/useShadowMode';
import { useTradeJournal } from '../hooks/useTradeJournal';
import type { TickData } from '../hooks/useDerivTicks';
import { RegimePanel } from './RegimePanel';
const RegimeDashboard = lazy(() => import('./RegimeDashboard').then(m => ({ default: m.RegimeDashboard })));
const PositionSizingPanel = lazy(() => import('./PositionSizingPanel').then(m => ({ default: m.PositionSizingPanel })));
const TradeEvidencePanel = lazy(() => import('./TradeEvidencePanel').then(m => ({ default: m.TradeEvidencePanel })));
const MLAuditPanel = lazy(() => import('./MLAuditPanel').then(m => ({ default: m.MLAuditPanel })));
const ShadowModePanel = lazy(() => import('./ShadowModePanel').then(m => ({ default: m.ShadowModePanel })));
const TradeJournalPanel = lazy(() => import('./TradeJournalPanel').then(m => ({ default: m.TradeJournalPanel })));
const ValidationDashboard = lazy(() => import('./ValidationDashboard').then(m => ({ default: m.ValidationDashboard })));
const ReviewPage = lazy(() => import('./ReviewPage').then(m => ({ default: m.ReviewPage })));
const tabs = [['regimes','Regimes'],['sizing','Sizing simulation'],['evidence','Evidence'],['mlaudit','ML audit'],['shadow','Shadow'],['journal','Research journal'],['validation','Validation'],['review','Review']] as const;

export function TabContent({tickData}:{tickData:TickData}) {
  const [tab,setTab]=useState<(typeof tabs)[number][0]>('regimes');
  const {regimeState}=useRegimeDetection(tickData.digitHistory,tickData.price);
  const {evidenceLog}=useTradeEvidence();
  const audit=useMLAudit();
  const shadow=useShadowMode();
  const journal=useTradeJournal();
  return <div className="research-workspace">
    <div className="research-notice">Experimental and legacy research records — not certified broker performance. Shared operator API access is restricted.</div>
    <nav className="research-tabs" aria-label="Research tools">{tabs.map(([id,label])=><button key={id} aria-pressed={tab===id} onClick={()=>setTab(id)}>{label}</button>)}</nav>
    <div className="research-legacy"><TabErrorBoundary key={tab} tabName={tab}><Suspense fallback={<div role="status" className="panel-body">Loading research tool…</div>}>
      {tab==='regimes'&&<><RegimePanel regimeState={regimeState}/><RegimeDashboard/></>}
      {tab==='sizing'&&<PositionSizingPanel/>}
      {tab==='evidence'&&<TradeEvidencePanel evidenceLog={evidenceLog}/>}
      {tab==='mlaudit'&&<MLAuditPanel auditState={audit.state} error={audit.error} onRunAudit={()=>audit.runAudit(journal.entries.filter(e=>e.profit!==null).map(e=>({profit:e.profit!,timestamp:e.timestamp})),[])}/>}
      {tab==='shadow'&&<ShadowModePanel signals={shadow.signals} metrics={shadow.metrics} dailyMetrics={shadow.dailyMetrics} loading={shadow.loading} error={shadow.error}/>}
      {tab==='journal'&&<TradeJournalPanel entries={journal.entries} insights={journal.insights} loading={journal.loading} error={journal.error} onGenerateInsights={journal.generateWeeklyInsights}/>}
      {tab==='validation'&&<ValidationDashboard/>}
      {tab==='review'&&<ReviewPage/>}
    </Suspense></TabErrorBoundary></div>
  </div>;
}
