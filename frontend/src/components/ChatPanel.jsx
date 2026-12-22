import React, { useState, useEffect, useLayoutEffect, useRef, useCallback } from 'react';
import { MessageSquare, X, Send, Sparkles, Terminal, ChevronRight, Bot, Trash2, Layers, Loader2, Maximize2, Minimize2, Square, Edit2, ChevronLeft, Brain, History, Plus, Search, Clock, ImagePlus, Check, AlertCircle, Network } from 'lucide-react';
import { Button } from './ui/button';
import { useAppContext } from '../context/AppContext';
import { toast } from 'sonner';
import ChatMessageContent from './ChatMessageContent';
import { cn } from '../lib/utils';

export default function ChatPanel({ studioDocked = false }) {
  const [inputMessage, setInputMessage] = useState('');
  const [attachedImage, setAttachedImage] = useState(null);
  const chatFileInputRef = useRef(null);
  const [isStreaming, setIsStreaming] = useState(false);
  const [isMaximized, setIsMaximized] = useState(false);
  const [isResizing, setIsResizing] = useState(false);
  const [editingIndex, setEditingIndex] = useState(null);
  const [editText, setEditText] = useState('');
  const [width, setWidth] = useState(() => {
    try {
      const saved = localStorage.getItem('netsage_copilot_width');
      return saved ? Math.max(300, Math.min(1000, parseInt(saved, 10))) : 360;
    } catch (e) {
      return 360;
    }
  });

  const { state, dispatch } = useAppContext();
  const messagesEndRef = useRef(null);

  const messages = state.chatMessages || [];
  const [isHistoryOpen, setIsHistoryOpen] = useState(false);
  const [searchQuery, setSearchQuery] = useState('');

  const sessions = state.chatSessions || [];
  const currentSession = sessions.find(s => s.id === state.activeSessionId) || sessions[0];

  const filteredSessions = sessions.filter(s => 
    (s.title || '').toLowerCase().includes(searchQuery.toLowerCase()) ||
    (s.messages || []).some(m => (m.content || '').toLowerCase().includes(searchQuery.toLowerCase()))
  );

  const handleNewChat = () => {
    dispatch({ type: 'CREATE_NEW_CHAT_SESSION' });
    setIsHistoryOpen(false);
    toast.success('Started new conversation');
  };

  const handleSwitchSession = (id) => {
    dispatch({ type: 'SWITCH_CHAT_SESSION', payload: id });
    setIsHistoryOpen(false);
  };

  const handleDeleteSession = (e, id) => {
    e.stopPropagation();
    dispatch({ type: 'DELETE_CHAT_SESSION', payload: id });
    toast.info('Conversation removed');
  };

  const messagesContainerRef = useRef(null);
  const isAutoScrollEnabled = useRef(true);
  const abortControllerRef = useRef(null);
  const textareaRef = useRef(null);

  const handleScroll = () => {
    if (!messagesContainerRef.current) return;
    const { scrollTop, scrollHeight, clientHeight } = messagesContainerRef.current;
    const isNearBottom = scrollHeight - scrollTop - clientHeight < 80;
    isAutoScrollEnabled.current = isNearBottom;
  };

  useLayoutEffect(() => {
    if (messagesContainerRef.current && isAutoScrollEnabled.current) {
      requestAnimationFrame(() => {
        if (messagesContainerRef.current) {
          messagesContainerRef.current.scrollTop = messagesContainerRef.current.scrollHeight;
        }
      });
    }
  }, [messages, isStreaming]);

    // Auto-resize textarea when inputMessage changes (e.g. typing, pasting, clearing)
  useEffect(() => {
    if (textareaRef.current) {
      if (!inputMessage) {
        textareaRef.current.style.height = '34px';
      } else {
        textareaRef.current.style.height = 'auto';
        const newHeight = Math.min(textareaRef.current.scrollHeight, 180);
        textareaRef.current.style.height = `${Math.max(34, newHeight)}px`;
      }
    }
  }, [inputMessage]);

  // Handle 'Ask Copilot' from Twin Inspector: focus input and prefill optional draft
  useEffect(() => {
    if (state.copilotFocusTick > 0) {
      if (state.copilotDraft) {
        setInputMessage(state.copilotDraft);
        dispatch({ type: 'CLEAR_COPILOT_DRAFT' });
      }
      setTimeout(() => textareaRef.current?.focus(), 60);
    }
  }, [state.copilotFocusTick]);

  // Handle pending prompt passed from other components (e.g. selection or diagnosis)
  useEffect(() => {
    if (state.pendingCopilotPrompt) {
      const prompt = state.pendingCopilotPrompt;
      dispatch({ type: 'SET_COPILOT_PROMPT', payload: '' });
      sendMessage(prompt);
    }
  }, [state.pendingCopilotPrompt]);

  // Drag-to-resize handler with requestAnimationFrame throttle (60fps lock, no event queue backlog)
  const startResize = useCallback((e) => {
    e.preventDefault();
    setIsResizing(true);
    const startX = e.clientX;
    const startWidth = width;

    let animFrame = null;
    const onMouseMove = (moveEvent) => {
      if (animFrame) return;
      animFrame = requestAnimationFrame(() => {
        const delta = startX - moveEvent.clientX; // Moving mouse left increases width
        const maxWidth = window.innerWidth - (state.isSidebarCollapsed ? 80 : 260);
        const newWidth = Math.max(280, Math.min(maxWidth, startWidth + delta));
        setWidth(newWidth);
        animFrame = null;
      });
    };

    const onMouseUp = (upEvent) => {
      setIsResizing(false);
      if (animFrame) cancelAnimationFrame(animFrame);
      window.removeEventListener('mousemove', onMouseMove);
      window.removeEventListener('mouseup', onMouseUp);
      const finalDelta = startX - upEvent.clientX;
      const maxWidth = window.innerWidth - (state.isSidebarCollapsed ? 80 : 260);
      const finalWidth = Math.max(280, Math.min(maxWidth, startWidth + finalDelta));
      try {
        localStorage.setItem('netsage_copilot_width', String(finalWidth));
      } catch (err) {}
    };

    window.addEventListener('mousemove', onMouseMove);
    window.addEventListener('mouseup', onMouseUp);
  }, [width, state.isSidebarCollapsed]);

  const quickPrompts = [
    "Fix native VLAN mismatch in Digital Twin",
    "Build a star topology with 1 switch and 4 hosts",
    "Deploy redundant backup router R2 (HSRP)",
    "Simulate core trunk failure in Digital Twin"
  ];

  const stopGeneration = () => {
    if (abortControllerRef.current) {
      abortControllerRef.current.abort();
      abortControllerRef.current = null;
    }
    setIsStreaming(false);
    dispatch({ type: 'SET_COPILOT_STREAMING', payload: false });
    dispatch({ type: 'SET_AI_STATUS', payload: 'idle' });
    toast.info('Generation stopped');
  };

  const attachChatImageFile = (file) => {
    if (!file || !file.type.startsWith('image/')) return;
    if (file.size > 10 * 1024 * 1024) {
      toast.error('Image exceeds 10 MB limit.');
      return;
    }
    const reader = new FileReader();
    reader.onload = () => {
      const dataUrl = String(reader.result || '');
      const base64 = dataUrl.includes(',') ? dataUrl.split(',')[1] : dataUrl;
      setAttachedImage({ name: file.name || 'screenshot.png', dataUrl, base64 });
      toast.success('Screenshot attached to Copilot message');
    };
    reader.readAsDataURL(file);
  };

  const handleChatPaste = (e) => {
    if (e.clipboardData?.files && e.clipboardData.files.length > 0) {
      const file = e.clipboardData.files[0];
      if (file.type.startsWith('image/')) {
        e.preventDefault();
        attachChatImageFile(file);
      }
    }
  };

  const sendMessage = async (textToSend, isBranch = false, branchUserIdx = null) => {
    const query = textToSend || inputMessage || (attachedImage ? 'Analyze this Packet Tracer screenshot and identify any network faults.' : '');
    if (!query || !query.trim() || isStreaming) return;
    const pendingImg = attachedImage;

    if (!isBranch) {
      setInputMessage('');
      setAttachedImage(null);
    }
    isAutoScrollEnabled.current = true;

    // Create Abort Controller
    if (abortControllerRef.current) {
      abortControllerRef.current.abort();
    }
    const abortCtrl = new AbortController();
    abortControllerRef.current = abortCtrl;

    let historyPayload = [];

    if (isBranch && branchUserIdx !== null) {
      const assistantMsgId = 'msg-' + (Date.now() + 1);
      dispatch({
        type: 'BRANCH_CHAT_MESSAGE',
        payload: {
          userMsgIndex: branchUserIdx,
          newPrompt: query.trim(),
          newAssistantMsgId: assistantMsgId
        }
      });
      historyPayload = messages.slice(0, branchUserIdx).map(m => ({ role: m.role, content: m.content }));
    } else {
      const userMsg = {
        id: 'msg-' + Date.now(),
        role: 'user',
        content: query.trim(),
        timestamp: new Date().toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' }),
        versions: [query.trim()],
        currentVersionIndex: 0
      };
      dispatch({ type: 'ADD_CHAT_MESSAGE', payload: userMsg });

      const assistantMsgId = 'msg-' + (Date.now() + 1);
      dispatch({
        type: 'ADD_CHAT_MESSAGE',
        payload: {
          id: assistantMsgId,
          role: 'assistant',
          content: '',
          timestamp: new Date().toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' }),
          versions: [''],
          currentVersionIndex: 0
        }
      });
      historyPayload = messages.map(m => ({ role: m.role, content: m.content }));
    }

    setIsStreaming(true);
    dispatch({ type: 'SET_COPILOT_STREAMING', payload: true });
    dispatch({ type: 'SET_AI_STATUS', payload: 'thinking' });

    let activeContext = '';
    if (state.diagnosis?.diagnosis) {
      const d = state.diagnosis.diagnosis;
      activeContext += `Active Root Cause: ${d.root_cause || ''}\nOSI Layer: ${d.osi_layer || ''}\nFix Commands: ${(d.fix_steps || []).join('; ')}\n`;
    }
    if (state.cliInput && !state.cliInput.startsWith('# Waiting')) {
      activeContext += `\nActive CLI Telemetry:\n${state.cliInput.slice(0, 1500)}`;
    }

    try {
      const res = await fetch('/api/chat/stream', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        signal: abortCtrl.signal,
        body: JSON.stringify({
          message: query.trim(),
          context: activeContext,
          history: historyPayload,
          model_name: state.currentModel,
          images: pendingImg ? [pendingImg.base64] : undefined,
          selected_node_id: state.selectedTwinNode?.id || null,
          selected_edge_id: state.selectedTwinEdge?.id || null,
          enable_twin_tools: true,
        })
      });

      if (!res.ok) {
        throw new Error('Failed to connect to chat stream');
      }

      const reader = res.body.getReader();
      dispatch({ type: 'SET_AI_STATUS', payload: 'streaming' });
      const decoder = new TextDecoder('utf-8');
      let streamedAnswer = '';
      let done = false;

      let lastDispatch = 0;
      let sseBuffer = '';
      let toolCalls = [];
      const setBusy = (busy, label) => window.dispatchEvent(new CustomEvent('netsage:twin-busy', { detail: { busy, label } }));
      while (!done) {
        const { value, done: readerDone } = await reader.read();
        if (readerDone) break;
        const chunk = decoder.decode(value, { stream: true });
        sseBuffer += chunk;
        const lines = sseBuffer.split('\n');
        sseBuffer = lines.pop() || '';
        for (const line of lines) {
          if (line.startsWith('data: ')) {
            const dataStr = line.slice(6);
            if (!dataStr) continue;
            try {
              const event = JSON.parse(dataStr);
              if (event.type === 'token') {
                streamedAnswer += event.token;
                const now = performance.now();
                // Throttle React state updates to ~25fps (every 40ms) to eliminate frontend UI freezing
                if (now - lastDispatch > 40) {
                  lastDispatch = now;
                  dispatch({ type: 'UPDATE_LAST_CHAT_MESSAGE', payload: streamedAnswer });
                }
              } else if (event.type === 'tool_call') {
                toolCalls = [...toolCalls, { call_id: event.call_id, tool: event.tool, args: event.args, label: event.label, status: 'running' }];
                dispatch({ type: 'UPDATE_LAST_CHAT_TOOLCALLS', payload: toolCalls });
                setBusy(true, event.label || event.tool);
              } else if (event.type === 'tool_result') {
                let idx = event.call_id ? toolCalls.findIndex(t => t.call_id === event.call_id) : -1;
                if (idx < 0) {
                  for (let i = toolCalls.length - 1; i >= 0; i--) { if (toolCalls[i].status === 'running') { idx = i; break; } }
                }
                if (idx >= 0) {
                  toolCalls = toolCalls.map((t, i) => i === idx ? { ...t, status: event.ok ? 'done' : 'error', summary: event.summary } : t);
                  dispatch({ type: 'UPDATE_LAST_CHAT_TOOLCALLS', payload: toolCalls });
                }
                setBusy(false);
              } else if (event.type === 'packet_walk_update') {
                dispatch({ type: 'OPEN_TOPOLOGY_MODAL' });
                window.dispatchEvent(new CustomEvent('netsage:packet-walk', { detail: event.walk || event }));
              } else if (event.type === 'fault_cone_update') {
                dispatch({ type: 'OPEN_TOPOLOGY_MODAL' });
                window.dispatchEvent(new CustomEvent('netsage:fault-cone', { detail: event.cone || event }));
              } else if (event.type === 'topology_update') {
                if (event.open_studio || event.open_modal || event.mutation_action === 'BUILD_TOPOLOGY') {
                  dispatch({ type: 'OPEN_TOPOLOGY_MODAL' });
                }
                window.dispatchEvent(new CustomEvent('netsage:topology-updated', { detail: event }));
                if (event.message) toast.success(event.message);
              } else if (event.type === 'done') {
                setBusy(false);
                done = true;
              }
            } catch (e) {
              console.error('Chat SSE parse error', e);
            }
          }
        }
      }
      // Ensure final complete text is always dispatched
      dispatch({ type: 'UPDATE_LAST_CHAT_MESSAGE', payload: streamedAnswer });
    } catch (e) {
      if (e.name === 'AbortError') {
        // Handled stop
      } else {
        toast.error('Chat error: ' + e.message);
        dispatch({ 
          type: 'UPDATE_LAST_CHAT_MESSAGE', 
          payload: '⚠️ Could not generate response. Please ensure the backend server is running.' 
        });
      }
    } finally {
      window.dispatchEvent(new CustomEvent('netsage:twin-busy', { detail: { busy: false } }));
      setIsStreaming(false);
      dispatch({ type: 'SET_COPILOT_STREAMING', payload: false });
      dispatch({ type: 'SET_AI_STATUS', payload: 'idle' });
      abortControllerRef.current = null;
    }
  };

  const handleStartEdit = (idx, currentContent) => {
    setEditingIndex(idx);
    setEditText(currentContent);
  };

  const handleSaveEdit = (idx) => {
    if (!editText.trim()) return;
    if (editText.trim() === messages[idx].content.trim()) {
      setEditingIndex(null);
      return;
    }
    setEditingIndex(null);
    sendMessage(editText.trim(), true, idx);
  };

  const handleCancelEdit = () => {
    setEditingIndex(null);
    setEditText('');
  };

  const switchVersion = (userMsgIndex, targetIdx) => {
    if (isStreaming) return;
    dispatch({
      type: 'SWITCH_CHAT_VERSION',
      payload: { userMsgIndex, targetVersionIndex: targetIdx }
    });
  };

  const handleClearChat = () => {
    dispatch({ type: 'CLEAR_CHAT' });
    toast.info('Chat history cleared');
  };

  const isOpen = state.isCopilotOpen || studioDocked;

  // Calculate actual width style
  const sidebarWidth = state.isSidebarCollapsed ? 64 : 240;
  const currentWidthStyle = studioDocked
    ? '100%'
    : isMaximized 
    ? `calc(100vw - ${sidebarWidth}px)` 
    : `${width}px`;

  const selNode = state.selectedTwinNode;
  const selEdge = state.selectedTwinEdge;

  return (
    <aside 
      style={studioDocked ? { contain: 'layout paint' } : { 
        width: isOpen ? currentWidthStyle : '0px',
        transition: isResizing ? 'none' : 'width 240ms cubic-bezier(0.16, 1, 0.3, 1), opacity 180ms ease',
        contain: 'layout paint',
      }}
      className={cn(
        "relative bg-card flex flex-col h-screen flex-shrink-0 overflow-hidden",
        studioDocked && "w-[320px] lg:w-[360px] xl:w-[400px] shrink-0 border-r border-white/10 opacity-100 z-10",
        isResizing ? "select-none cursor-col-resize" : "",
        studioDocked ? "" : isOpen 
          ? cn(
              "opacity-100 border-l border-border shadow-2xl",
              isMaximized ? "z-20" : "z-10"
            ) 
          : "opacity-0 border-l-0 pointer-events-none"
      )}
      aria-hidden={!isOpen}
    >
      {/* Locked-width inner content shell prevents child elements from reflowing or re-wrapping text during width animation */}
      <div 
        style={{
          width: currentWidthStyle,
          minWidth: (isMaximized && !studioDocked) ? '100%' : (studioDocked ? '0' : '300px'),
        }}
        className="h-full flex flex-col flex-shrink-0 overflow-hidden relative"
      >
        {/* Resize Handle (Left Edge) */}
        {!isMaximized && !studioDocked && (
          <div
            onMouseDown={startResize}
            className={cn(
              "absolute left-0 top-0 bottom-0 w-2 -ml-1 cursor-col-resize z-30 transition-colors group",
              "hover:bg-blue-500/40 active:bg-blue-500",
              isResizing && "bg-blue-500 shadow-[0_0_12px_rgba(59,130,246,0.8)]"
            )}
            title="Drag to resize Copilot drawer"
          >
            <div className="absolute left-1/2 top-1/2 -translate-y-1/2 -translate-x-1/2 w-0.5 h-8 rounded-full bg-zinc-600 group-hover:bg-blue-400 transition-colors" />
          </div>
        )}

        {/* Header */}
        <header className="h-16 flex items-center justify-between gap-1.5 px-3 border-b border-border flex-shrink-0 overflow-hidden">
          <div className="flex items-center gap-2 min-w-0 flex-1 overflow-hidden">
            <div className="w-7 h-7 shrink-0 rounded-xl bg-blue-500/10 border border-blue-500/20 flex items-center justify-center shadow-[0_0_12px_rgba(59,130,246,0.2)]">
              <Bot size={15} className="text-blue-400" />
            </div>
            <div className="min-w-0 flex-1 overflow-hidden">
              <div className="flex items-center gap-1.5 min-w-0">
                <span className="font-semibold text-xs text-foreground tracking-tight truncate block">
                  {currentSession?.title || 'NetSage Copilot'}
                </span>
                {studioDocked && (
                  <span className="hidden xl:inline-flex text-[10px] font-medium text-sky-400 bg-sky-500/10 px-1.5 py-0.2 rounded shrink-0">Studio Split</span>
                )}
                {isMaximized && (
                  <span className="text-[10px] font-medium text-blue-400 bg-blue-500/10 px-1.5 py-0.2 rounded shrink-0">Full Screen</span>
                )}
              </div>
              <span className="text-[10px] text-zinc-500 font-mono block -mt-0.5 truncate">
                {sessions.length > 1 ? `${sessions.length} chats saved` : 'Packet Tracer Assistant'}
              </span>
            </div>
          </div>
          <div className="flex items-center gap-0.5 shrink-0">
            {/* New Chat Button */}
            <Button
              variant="ghost"
              size="icon"
              className="h-7 w-7 p-1.5 shrink-0 rounded-lg text-zinc-500 hover:text-white hover:bg-white/[0.06]"
              onClick={handleNewChat}
              title="New Chat Conversation"
            >
              <Plus size={14} />
            </Button>
            {/* Chat History Drawer Toggle */}
            <Button
              variant="ghost"
              size="icon"
              className={cn(
                "h-7 w-7 p-1.5 shrink-0 rounded-lg transition-colors",
                isHistoryOpen ? "text-blue-400 bg-blue-500/15" : "text-zinc-500 hover:text-white hover:bg-white/[0.06]"
              )}
              onClick={() => setIsHistoryOpen(!isHistoryOpen)}
              title="Chat History & Sessions"
            >
              <History size={13} />
            </Button>
            {/* Fullscreen / Maximize Toggle (redundant when Studio is docked) */}
            {!studioDocked && (
              <Button
                variant="ghost"
                size="icon"
                className="h-7 w-7 p-1.5 shrink-0 rounded-lg text-zinc-500 hover:text-white hover:bg-white/[0.06]"
                onClick={() => setIsMaximized(!isMaximized)}
                title={isMaximized ? "Restore size" : "Expand to full screen"}
              >
                {isMaximized ? <Minimize2 size={13} /> : <Maximize2 size={13} />}
              </Button>
            )}
            {/* Clear Chat */}
            <Button
              variant="ghost"
              size="icon"
              className="h-7 w-7 p-1.5 shrink-0 rounded-lg text-zinc-500 hover:text-white hover:bg-white/[0.06]"
              onClick={handleClearChat}
              title="Clear Active Conversation"
            >
              <Trash2 size={13} />
            </Button>
            {/* Close Copilot */}
            {studioDocked ? (
              <Button
                variant="ghost"
                size="icon"
                className="h-7 w-7 p-1.5 shrink-0 rounded-lg text-zinc-500 hover:text-white hover:bg-white/[0.06]"
                onClick={() => dispatch({ type: 'SET_STUDIO_FULLSCREEN', payload: true })}
                title="Hide chat (Studio fullscreen)"
              >
                <Maximize2 size={14} />
              </Button>
            ) : (
            <Button 
              variant="ghost" 
              size="icon" 
              className="h-7 w-7 p-1.5 shrink-0 rounded-lg text-zinc-500 hover:text-white hover:bg-white/[0.06]" 
              onClick={() => dispatch({ type: 'SET_COPILOT_OPEN', payload: false })}
              title="Close Copilot"
            >
              <X size={14} />
            </Button>
            )}
          </div>
        </header>

        {/* In-Copilot Chat Sessions Drawer */}
        {isHistoryOpen && (
          <div className="border-b border-border bg-card/95 backdrop-blur p-3 space-y-2.5 animate-in slide-in-from-top-2 duration-200">
            <div className="flex items-center justify-between">
              <span className="text-[11px] font-semibold text-foreground flex items-center gap-1.5">
                <History size={12} className="text-blue-400" />
                Chat History ({sessions.length})
              </span>
              <Button
                variant="ghost"
                size="sm"
                onClick={handleNewChat}
                className="h-6 px-2 text-[10px] text-blue-400 hover:text-blue-300 hover:bg-blue-500/10 gap-1 rounded-md"
              >
                <Plus size={11} /> New Chat
              </Button>
            </div>
            <div className="relative">
              <Search size={12} className="absolute left-2.5 top-1/2 -translate-y-1/2 text-zinc-500" />
              <input
                type="text"
                placeholder="Search conversations..."
                value={searchQuery}
                onChange={(e) => setSearchQuery(e.target.value)}
                className="w-full bg-zinc-900/60 border border-border rounded-lg pl-7 pr-2.5 py-1 text-xs text-foreground placeholder:text-zinc-600 focus:outline-none focus:border-blue-500/40"
              />
            </div>
            <div className="max-h-48 overflow-y-auto space-y-1 scrollbar-mini pr-0.5">
              {filteredSessions.length === 0 ? (
                <div className="p-3 text-center text-zinc-500 text-[11px]">No conversations match your search</div>
              ) : (
                filteredSessions.map((s) => {
                  const isActive = s.id === state.activeSessionId;
                  const msgCount = s.messages ? s.messages.filter(m => m.role !== 'system').length : 0;
                  return (
                    <div
                      key={s.id}
                      onClick={() => handleSwitchSession(s.id)}
                      className={cn(
                        "group flex items-center justify-between px-2.5 py-1.5 rounded-lg cursor-pointer transition-colors text-xs",
                        isActive ? "bg-blue-500/15 border border-blue-500/30 text-blue-300" : "hover:bg-white/[0.04] text-zinc-400 hover:text-zinc-200"
                      )}
                    >
                      <div className="flex items-center gap-2 overflow-hidden flex-1 mr-2">
                        <MessageSquare size={12} className={isActive ? "text-blue-400 flex-shrink-0" : "text-zinc-600 flex-shrink-0"} />
                        <span className="truncate text-[11px] font-medium">{s.title}</span>
                      </div>
                      <div className="flex items-center gap-1 flex-shrink-0">
                        <span className="text-[9px] text-zinc-500 font-mono">{msgCount} msgs</span>
                        <button
                          onClick={(e) => handleDeleteSession(e, s.id)}
                          className="opacity-0 group-hover:opacity-100 p-0.5 hover:text-rose-400 text-zinc-500 transition-opacity ml-1"
                          title="Delete conversation"
                        >
                          <Trash2 size={11} />
                        </button>
                      </div>
                    </div>
                  );
                })
              )}
            </div>
          </div>
        )}

        {/* Message Thread */}
        <div className="flex-1 p-4 overflow-y-auto space-y-4 font-sans scrollbar-mini">
          <div className={cn("space-y-4", isMaximized && "max-w-4xl mx-auto")}>
            {/* Context Banner */}
            {state.diagnosis?.diagnosis && (
              <div className="p-2.5 rounded-xl bg-blue-500/10 border border-blue-500/20 text-xs flex items-center gap-2 text-blue-300 shadow-sm">
                <Sparkles size={13} className="flex-shrink-0 text-blue-400" />
                <span className="line-clamp-1 text-[11px]">
                  Attached Context: {state.diagnosis.diagnosis?.root_cause || 'Active Diagnosis'}
                </span>
              </div>
            )}

            {/* Messages */}
            {messages.map((msg, index) => {
              const isUser = msg.role === 'user';
              const isEditing = editingIndex === index;
              const hasMultipleVersions = msg.versions && msg.versions.length > 1;
              const currentVIdx = msg.currentVersionIndex || 0;
              const versions = msg.versions || [];

              return (
                <div 
                  key={msg.id} 
                  className={`flex flex-col ${isUser ? 'items-end' : 'items-start'} space-y-1 group/bubble relative`}
                >
                  {isEditing ? (
                    <div className="flex flex-col gap-2 w-full max-w-[85%] animate-fadeIn">
                      <textarea
                        value={editText}
                        onChange={(e) => setEditText(e.target.value)}
                        className="w-full bg-white/5 border border-white/10 rounded-lg p-2.5 text-xs text-white placeholder-zinc-500 focus:outline-none focus:border-blue-500/50 resize-none min-h-[60px] scrollbar-mini"
                        autoFocus
                      />
                      <div className="flex items-center justify-end gap-1.5">
                        <Button
                          size="sm"
                          variant="ghost"
                          onClick={handleCancelEdit}
                          className="h-6 px-2 text-[10px] text-muted-foreground hover:text-white"
                        >
                          Cancel
                        </Button>
                        <Button
                          size="sm"
                          onClick={() => handleSaveEdit(index)}
                          className="h-6 px-2.5 text-[10px] bg-blue-600 hover:bg-blue-500 text-white font-medium shadow-sm"
                        >
                          Save & Branch
                        </Button>
                      </div>
                    </div>
                  ) : (
                    <div 
                      className={cn(
                        "relative p-3.5 rounded-2xl text-xs leading-relaxed break-words transition-all",
                        isUser 
                          ? 'bg-blue-600 text-white rounded-br-none shadow-md shadow-blue-600/20 max-w-[85%]' 
                          : 'bg-muted/40 text-foreground border border-border/80 rounded-bl-none shadow-sm',
                        isMaximized && !isUser ? 'max-w-full w-full' : 'max-w-[92%]'
                      )}
                    >
                      {!isUser && msg.toolCalls?.length > 0 && (
                        <div className="mb-2 flex flex-col gap-1">
                          {msg.toolCalls.map((tc, ti) => (
                            <div
                              key={tc.call_id || ti}
                              className={cn(
                                "flex items-start gap-1.5 px-2 py-1 rounded-lg border text-[10px] font-mono",
                                tc.status === 'running' && "border-sky-500/30 bg-sky-500/10 text-sky-300",
                                tc.status === 'done' && "border-emerald-500/30 bg-emerald-500/10 text-emerald-300",
                                tc.status === 'error' && "border-rose-500/30 bg-rose-500/10 text-rose-300"
                              )}
                            >
                              {tc.status === 'running' ? <Loader2 size={11} className="animate-spin mt-0.5 flex-shrink-0" />
                                : tc.status === 'error' ? <AlertCircle size={11} className="mt-0.5 flex-shrink-0" />
                                : <Check size={11} className="mt-0.5 flex-shrink-0" />}
                              <span className="min-w-0 break-words">
                                <span className="font-semibold">{tc.label || tc.tool}</span>
                                {tc.summary && <span className="opacity-80"> · {tc.summary}</span>}
                              </span>
                            </div>
                          ))}
                        </div>
                      )}
                      <ChatMessageContent content={msg.content} isUser={isUser} />
                      
                      {/* Action Buttons on Hover for User Messages */}
                      {isUser && (
                        <div className="absolute -left-12 top-1/2 -translate-y-1/2 opacity-0 group-hover/bubble:opacity-100 transition-opacity flex items-center gap-1">
                          <button
                            onClick={() => { navigator.clipboard.writeText(msg.content); toast.success('Prompt copied'); }}
                            className="p-1 rounded hover:bg-white/10 text-muted-foreground hover:text-white"
                            title="Copy prompt"
                          >
                            <svg xmlns="http://www.w3.org/2000/svg" width="11" height="11" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round"><rect width="14" height="14" x="8" y="8" rx="2" ry="2"/><path d="M4 16c-1.1 0-2-.9-2-2V4c0-1.1.9-2 2-2h10c1.1 0 2 .9 2 2"/></svg>
                          </button>
                          <button
                            onClick={() => handleStartEdit(index, msg.content)}
                            className="p-1 rounded hover:bg-white/10 text-muted-foreground hover:text-white"
                            title="Edit prompt and branch response"
                          >
                            <Edit2 size={11} />
                          </button>
                        </div>
                      )}
                    </div>
                  )}
                  
                  <div className="flex items-center gap-2 px-1 text-[9px] text-zinc-500 font-mono">
                    {isUser && hasMultipleVersions && !isEditing && (
                      <div className="flex items-center gap-1 bg-white/[0.04] border border-white/[0.08] px-1.5 py-0.5 rounded-md">
                        <button
                          disabled={currentVIdx === 0 || isStreaming}
                          onClick={() => switchVersion(index, currentVIdx - 1)}
                          className="hover:text-white disabled:opacity-30 disabled:hover:text-zinc-500"
                        >
                          <ChevronLeft size={10} />
                        </button>
                        <span>{currentVIdx + 1}/{versions.length}</span>
                        <button
                          disabled={currentVIdx === versions.length - 1 || isStreaming}
                          onClick={() => switchVersion(index, currentVIdx + 1)}
                          className="hover:text-white disabled:opacity-30 disabled:hover:text-zinc-500"
                        >
                          <ChevronRight size={10} />
                        </button>
                      </div>
                    )}
                    <span>{msg.timestamp}</span>
                  </div>
                </div>
              );
            })}

            {isStreaming && (
              <div className="flex items-center justify-between gap-1.5 text-xs py-1 px-1 animate-fadeIn">
                <div className="flex items-center gap-2">
                  {state.aiStatus === 'thinking' ? (
                    <>
                      <Brain size={13} className="text-amber-400 animate-pulse" />
                      <span className="text-xs text-amber-400 font-medium">Reasoning...</span>
                    </>
                  ) : (
                    <>
                      <Loader2 size={13} className="animate-spin text-blue-400" />
                      <span className="text-xs text-blue-400 font-medium">Generating solution...</span>
                    </>
                  )}
                </div>


              </div>
            )}

            <div ref={messagesEndRef} />

            {/* Quick Suggestions */}
            {messages.length < 3 && (
              <div className="space-y-2 pt-2">
                <span className="text-[10px] font-semibold uppercase tracking-wider text-zinc-500 px-1">
                  Suggested Prompts
                </span>
                <div className={cn("space-y-1.5", isMaximized && "grid grid-cols-2 gap-2 space-y-0")}>
                  {quickPrompts.map((p, i) => (
                    <button
                      key={i}
                      onClick={() => sendMessage(p)}
                      className="w-full text-left p-2.5 rounded-xl bg-muted/30 hover:bg-muted/70 border border-border/60 text-xs text-foreground transition-all flex items-center justify-between group"
                    >
                      <span className="line-clamp-1 text-[11px]">{p}</span>
                      <ChevronRight size={12} className="text-zinc-600 group-hover:text-white transition-colors flex-shrink-0" />
                    </button>
                  ))}
                </div>
              </div>
            )}
          </div>
        </div>

        {/* Input Footer */}
        <div className="p-3.5 border-t border-border bg-muted/20 flex-shrink-0 space-y-2">
          {(selNode || selEdge) && (
            <div className="flex items-center gap-2 px-2 py-1 rounded-xl bg-sky-500/10 border border-sky-500/30 text-sky-200 text-[11px]">
              <Network size={12} className="text-sky-400 flex-shrink-0" />
              <span className="truncate flex-1">
                {selNode
                  ? `Talking about: ${selNode.label || selNode.id}${selNode.type || selNode.building ? ` (${[selNode.type, selNode.building].filter(Boolean).join(' · ')})` : ''}`
                  : `Link: ${selEdge.source} ↔ ${selEdge.target}`}
              </span>
              <button onClick={() => dispatch({ type: 'CLEAR_TWIN_SELECTION' })} className="p-0.5 hover:text-white" title="Clear selection">
                <X size={12} />
              </button>
            </div>
          )}
          {attachedImage && (
            <div className={cn("flex items-center gap-2 px-2 py-1 rounded-xl bg-violet-500/10 border border-violet-500/30 text-violet-200 text-[11px]", isMaximized && "max-w-4xl mx-auto")}>
              <img src={attachedImage.dataUrl} alt={attachedImage.name} className="w-7 h-7 rounded-lg object-cover border border-violet-400/30" />
              <span className="font-mono truncate flex-1">{attachedImage.name}</span>
              <button onClick={() => setAttachedImage(null)} className="p-0.5 hover:text-white" title="Remove image">
                <X size={12} />
              </button>
            </div>
          )}
          <div className={cn("flex items-end gap-2 p-1.5 rounded-xl bg-background border border-border focus-within:border-primary/50 transition-colors shadow-inner", isMaximized && "max-w-4xl mx-auto")}>
            <input
              ref={chatFileInputRef}
              type="file"
              accept="image/*"
              onChange={(e) => {
                if (e.target.files?.[0]) attachChatImageFile(e.target.files[0]);
                e.target.value = '';
              }}
              className="hidden"
            />
            <button
              type="button"
              onClick={() => chatFileInputRef.current?.click()}
              disabled={isStreaming}
              title="Attach screenshot for Vision / OCR"
              className="h-7 w-7 flex items-center justify-center rounded-lg text-muted-foreground hover:text-foreground hover:bg-muted/60 flex-shrink-0 mb-0.5 transition-colors"
            >
              <ImagePlus size={13} />
            </button>
            <textarea 
              ref={textareaRef}
              rows={1}
              placeholder="Ask Copilot or paste image..." 
              value={inputMessage}
              disabled={isStreaming}
              onPaste={handleChatPaste}
              onChange={(e) => setInputMessage(e.target.value)}
              onKeyDown={(e) => {
                if (e.key === 'Enter' && !e.shiftKey) {
                  e.preventDefault();
                  sendMessage();
                }
              }}
              className="w-full text-xs bg-transparent px-1.5 py-1.5 text-foreground placeholder:text-muted-foreground focus:outline-none resize-none overflow-y-auto h-[34px] min-h-[34px] scrollbar-none leading-relaxed" 
              style={{ maxHeight: '180px' }}
            />
            {isStreaming ? (
              <button 
                  onClick={stopGeneration}
                  title="Stop Generating"
                  className="h-7 w-7 flex items-center justify-center rounded-full bg-foreground hover:bg-foreground/80 text-background flex-shrink-0 mb-0.5 transition-all shadow-sm group"
                >
                  <Square size={10} className="fill-current group-hover:scale-90 transition-transform" />
                </button>
            ) : (
              <Button 
                size="icon" 
                disabled={!inputMessage.trim() && !attachedImage}
                className="h-7 w-7 rounded-lg bg-blue-600 hover:bg-blue-500 text-white flex-shrink-0 disabled:opacity-40 shadow-sm mb-0.5" 
                onClick={() => sendMessage()}
              >
                <Send size={12} />
              </Button>
            )}
          </div>
        </div>
      </div>
    </aside>
  );
}
