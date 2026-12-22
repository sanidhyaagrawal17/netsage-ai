import React, { useEffect, Suspense, lazy } from 'react';
import Sidebar from './components/Sidebar';
import TerminalInput from './components/TerminalInput';
import DiagnosisView from './components/DiagnosisView';
import ChatPanel from './components/ChatPanel';
import FloatingStatus from './components/FloatingStatus';
import CommandPalette from './components/CommandPalette';
import ErrorBoundary from './components/ErrorBoundary';
import { useAppContext } from './context/AppContext';
import { Toaster } from './components/ui/sonner';
import { Loader2 } from 'lucide-react';

// Lazy-load non-initial views to conserve memory and reduce CPU overhead on laptops
const TelemetryView = lazy(() => import('./components/TelemetryView'));
const HistoryView = lazy(() => import('./components/HistoryView'));
const AuditView = lazy(() => import('./components/AuditView'));
const TopologyFlowView = lazy(() => import('./components/TopologyFlowView'));

function App() {
  const { state, dispatch } = useAppContext();

  useEffect(() => {
    document.documentElement.setAttribute('data-theme', state.theme);
  }, [state.theme]);

  // Global productivity keyboard shortcuts
  useEffect(() => {
    const handleKeyDown = (e) => {
      // Ctrl+B / Cmd+B: Toggle Sidebar
      if ((e.ctrlKey || e.metaKey) && (e.key === 'b' || e.key === 'B')) {
        e.preventDefault();
        dispatch({ type: 'TOGGLE_SIDEBAR' });
      }

      // Ctrl+J / Cmd+J: Toggle Copilot Assistant Drawer
      if ((e.ctrlKey || e.metaKey) && (e.key === 'j' || e.key === 'J')) {
        e.preventDefault();
        dispatch({ type: 'TOGGLE_COPILOT' });
      }
    };

    window.addEventListener('keydown', handleKeyDown);
    return () => window.removeEventListener('keydown', handleKeyDown);
  }, [dispatch]);

  const studioOpen = !!state.isTopologyModalOpen;
  const studioFull = studioOpen && !!state.isStudioFullscreen;

  return (
    <div className="flex h-screen bg-background text-foreground overflow-hidden font-sans">
      <div className={studioOpen ? 'hidden' : 'contents'}>
        <Sidebar />
      </div>
      <main className={`flex-1 flex flex-col relative overflow-hidden min-w-0 ${studioOpen ? 'hidden' : ''}`}>
        <TerminalInput />
        <DiagnosisView />
        <Suspense fallback={<div className="p-8 flex items-center justify-center text-muted-foreground text-xs gap-2"><Loader2 className="animate-spin" size={14} /> Loading View...</div>}>
          {state.activeView === 'tab-telemetry' && <TelemetryView />}
          {state.activeView === 'tab-history' && <HistoryView />}
          {state.activeView === 'tab-audit' && <AuditView />}
        </Suspense>
      </main>
      {/* ChatPanel stays in ONE stable tree position so live SSE streams never drop */}
      <div className={studioFull ? 'hidden' : 'contents'}>
        <ChatPanel studioDocked={studioOpen && !studioFull} />
      </div>
      {!studioOpen && (
        <ErrorBoundary title="Mini Copilot Widget">
          <FloatingStatus />
        </ErrorBoundary>
      )}
      <CommandPalette />
      <Toaster position="top-right" offset={52} visibleToasts={2} duration={2500} theme={state.theme} />
      
      {state.isTopologyModalOpen && (
        <div className="flex-1 min-w-0 h-screen relative">
          <Suspense fallback={null}>
            <ErrorBoundary title="Digital Twin Canvas">
              <TopologyFlowView onClose={() => dispatch({ type: 'CLOSE_TOPOLOGY_MODAL' })} />
            </ErrorBoundary>
          </Suspense>
        </div>
      )}
    </div>
  );
}

export default App;
