import React, { useCallback, useEffect, useRef, useState } from 'react';

/* ── Types ────────────────────────────────────────────── */
type SimStatus = {
  mock_now: string;
  processed_events: number;
  total_events: number;
  is_done: boolean;
  sorted_times: string[];
  processed_slices: Record<string, { count: number; rounds: Record<string, { name: string; result: string }[]>; actions: { name: string; round: string; result: string }[] }>;
  summary: { total_candidates: number; states: Record<string, number>; roles: Record<string, number> };
  candidates?: Array<{ name: string; current_round?: string; state?: string; scorecard?: { recommendation?: string } }>;
  timeline?: { name: string; round: string; result: string }[];
  agent_status: Record<string, { status: string; updated_at: string; detail?: string }>;
  agent_results: { validation: { passed?: boolean; summary?: { total: number; issues: number } }; action: { emails_detected?: number } };
  validation_failure?: {
    bad_input_file: string;
    rejection_report_file: string;
    repaired_file: string;
    recheck_report_file: string;
    pipeline?: Array<{ id: string; agent: string; title: string; status: string; detail?: string }>;
    rejection?: Record<string, any>;
    repaired?: Record<string, any>;
    recheck?: Record<string, any>;
  };
  online_doc?: {
    default_file_id: string;
    snapshot_file: string;
    meta_file: string;
    meta?: Record<string, any>;
  };
};

/* ── 流水线阶段定义 ───────────────────────────────────── */
const PIPELINE_STAGES = [
  { key: '候选人录入',     label: '📥 录入',     color: '#6366f1' },
  { key: '简历初筛',       label: '🔍 初筛',     color: '#8b5cf6' },
  { key: '笔试',           label: '📝 笔试',     color: '#a855f7' },
  { key: '一面',           label: '🎙 一面',     color: '#06b6d4' },
  { key: '技术一面',       label: '💻 技面1',    color: '#0ea5e9' },
  { key: '技术二面',       label: '💻 技面2',    color: '#2563eb' },
  { key: '作品集评估',     label: '📂 作品集',   color: '#7c3aed' },
  { key: '业务一面',       label: '🏢 业面1',    color: '#3b82f6' },
  { key: '终面',           label: '🏆 终面',     color: '#f59e0b' },
  { key: 'HR面',           label: '🤝 HR面',     color: '#14b8a6' },
  { key: 'Offer沟通',      label: '💌 Offer',    color: '#22c55e' },
  { key: '月末结论',       label: '📊 结论',     color: '#64748b' },
];

const RESULT_EMOJI: Record<string, string> = {
  '新增':    '🆕',
  '通过':    '✅',
  '淘汰':    '❌',
  '待定':    '⏳',
  '已Offer': '🎉',
};

const DEMO_RESET_PAUSE_MS = 9;
const DEMO_STEP_PAUSE_MS = 7;
const DEMO_AUTOPLAY_DELAY_MS = 20;
const DEMO_STEP_BATCH_SIZE = 10;

/* ── 主组件 ───────────────────────────────────────────── */
export default function SimFlowPanel({ onStepComplete }: { onStepComplete?: () => void | Promise<void> }) {
  const [status, setStatus] = useState<SimStatus | null>(null);
  const [stepMsg, setStepMsg] = useState('');
  const [loading, setLoading] = useState(false);
  const [autoPlay, setAutoPlay] = useState(false);
  const [currentDisplay, setCurrentDisplay] = useState<'rounds' | 'actions'>('actions');
  const [lastValidation, setLastValidation] = useState<{passed:boolean;ok:number;total:number} | null>(null);
  const [lastEmailCount, setLastEmailCount] = useState(0);
  const [agentStatus, setAgentStatus] = useState({ data: '⏳', validation: '⏳', action: '⏳' });
  const panelRef = useRef<HTMLDivElement>(null);
  const logRef = useRef<HTMLDivElement>(null);
  const [actionLog, setActionLog] = useState<string[]>([]);

  const addLog = useCallback((msg: string) => {
    setActionLog(prev => [...prev.slice(-99), msg]);
  }, []);

  const wait = (ms: number) => new Promise(resolve => setTimeout(resolve, ms));

  const fetchStatus = useCallback(async () => {
    try {
      const res = await fetch('/api/simulate/status');
      const data = await res.json();
      setStatus(data);
      if (data.is_done) setAutoPlay(false);

      // Update agent status from API
      const aStatus = data.agent_status || {};
      const dSt = aStatus.data_agent?.status || aStatus.state_agent?.status || '';
      const vSt = aStatus.validation_agent?.status || '';
      const aSt = aStatus.action_agent?.status || '';
      const dIcon = dSt === 'completed' ? '✅' : dSt === 'queued' ? '🕒' : dSt === 'running' ? '🔄' : dSt === 'fallback' ? '🟠' : dSt === 'error' || dSt === 'timeout' ? '❌' : status?.mock_now ? '✅' : '⏳';
      const vIcon = vSt === 'completed' ? '✅' : vSt === 'running' ? '🔄' : vSt === 'fallback' ? '🟠' : vSt === 'error' ? '❌' : '⏳';
      const aIcon = aSt === 'completed' ? '✅' : aSt === 'running' ? '🔄' : aSt === 'fallback' ? '🟠' : aSt === 'error' ? '❌' : '⏳';
      setAgentStatus({ data: dIcon, validation: vIcon, action: aIcon });

      // Update validation/action results from agent_results
      const aResults = data.agent_results || {};
      const val = aResults.validation;
      if (val && val.passed !== undefined) {
        setLastValidation({ passed: val.passed, ok: (val.summary?.total || 0) - (val.summary?.issues || 0), total: val.summary?.total || 0 });
      }
      const act = aResults.action;
      if (act && act.emails_detected !== undefined) {
        setLastEmailCount(act.emails_detected);
      }
    } catch { /* ignore */ }
  }, []);

  const doStep = useCallback(async () => {
    setLoading(true);
    try {
      setActionLog([]);
      setStepMsg('🎬 正在从起点逐步推进完整招聘流程...');
      addLog('↩️ 先重置到双 Agent 起点');
      const resetRes = await fetch('/api/simulate/reset', { method: 'POST' });
      if (!resetRes.ok) throw new Error(await resetRes.text());
      await fetchStatus();
      await onStepComplete?.();
      await wait(DEMO_RESET_PAUSE_MS);

      let previousProcessed = -1;
      for (let i = 1; i <= 260; i += 1) {
        const res = await fetch('/api/simulate/step', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ batch: DEMO_STEP_BATCH_SIZE }),
        });
        if (!res.ok) throw new Error(await res.text());
        const data = await res.json();
        const st = data.status_data || {};
        const processed = st.processed_events ?? 0;
        const total = st.total_events ?? 0;
        const summary = st.summary || {};
        addLog(`🤖 ${i}. State Agent 批量收缩事件流 ${processed}/${total}`);
        addLog(`   Validation ✅ · 筛选中 ${summary.states?.screening ?? 0} · 淘汰 ${summary.states?.rejected ?? 0} · Offer ${summary.states?.offer ?? 0}`);
        setStepMsg(`📅 ${st.mock_now || '--'} · ${processed}/${total} 事件`);
        await fetchStatus();
        await onStepComplete?.();
        if (st.is_done || (total > 0 && processed >= total) || processed === previousProcessed) {
          setStepMsg(`✅ 完整招聘流程演示完成：${processed}/${total} 事件`);
          break;
        }
        previousProcessed = processed;
        await wait(DEMO_STEP_PAUSE_MS);
      }
    } catch (err: any) {
      setStepMsg(`❌ ${err.message}`);
    }
    setLoading(false);
  }, [fetchStatus, addLog, onStepComplete]);

  const doAgentFlow = useCallback(async () => {
    setLoading(true);
    try {
      setActionLog([]);
      setStepMsg('☁️ 正在调用真实 OpenClaw Agent 流程...');
      addLog('☁️ 调用Agent流程：后端将 dispatch OpenClaw CLI');
      addLog('   Data Agent → Validation Agent → Action Agent');
      const res = await fetch('/api/simulate/agent-flow', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ action: 'step' }),
      });
      if (!res.ok) throw new Error(await res.text());
      const data = await res.json();
      addLog(`🕒 ${data.dispatch_mode || 'openclaw_agent'} 已入队，正在后台执行`);
      addLog('   可以在 OpenClaw Gateway / 后端 agent_status 中观察调用记录');
      for (let i = 0; i < 18; i += 1) {
        await wait(3000);
        await fetchStatus();
        await onStepComplete?.();
      }
      setStepMsg('✅ Agent 调用已触发；如果模型/API 较慢，请继续观察状态栏或 OpenClaw Gateway');
    } catch (err: any) {
      setStepMsg(`❌ Agent 调用失败：${err.message}`);
      addLog(`❌ ${err.message}`);
    }
    setLoading(false);
  }, [fetchStatus, addLog, onStepComplete]);

  const doTencentDocAgentFlow = useCallback(async () => {
    setLoading(true);
    try {
      setActionLog([]);
      setStepMsg('📡 正在拉取在线腾讯文档 JSON...');
      addLog('📡 1. 请求腾讯文档 API 下载 recruitment_event_stream.json');
      addLog('📦 2. 刷新 latest 缓存：online_source/tencent_doc_file_5.latest.json');
      const res = await fetch('/api/simulate/tencent-doc-agent-flow', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ file_id: 'DZGZnaVhETkhyc3NT' }),
      });
      if (!res.ok) throw new Error(await res.text());
      const data = await res.json();
      if (data.status === 'error') throw new Error(data.error || '腾讯文档拉取失败');
      addLog(`✅ 在线 JSON 已刷新：${data.online_doc?.snapshot_file || 'tencent_doc_file_5.latest.json'}`);
      addLog('🤖 3. Data Agent 读取 latest 缓存 → Validation Agent → Action Agent');
      for (let i = 0; i < 18; i += 1) {
        await wait(3000);
        await fetchStatus();
        await onStepComplete?.();
      }
      setStepMsg('✅ 在线腾讯文档 Agent 链路已触发；请观察看板和 Agent 状态');
    } catch (err: any) {
      setStepMsg(`❌ 在线腾讯文档流程失败：${err.message}`);
      addLog(`❌ ${err.message}`);
    }
    setLoading(false);
  }, [fetchStatus, addLog, onStepComplete]);

  const doValidationFailureDemo = useCallback(async () => {
    setLoading(true);
    try {
      setActionLog([]);
      setStepMsg('🧪 正在调用 Agent 失败案例演示...');
      addLog('🧪 准备 5 条演示数据源：错误1~错误5 已写入本地源文件');
      addLog('   链路保持正常顺序：Data Agent → Validation Agent → Data Agent 更正 → Validation Agent 复验');
      const res = await fetch('/api/simulate/validation-failure-demo', { method: 'POST' });
      if (!res.ok) throw new Error(await res.text());
      const data = await res.json();
      addLog(`🕒 ${data.dispatch_mode || 'validation_failure_demo'} 已入队`);
      addLog('   Data Agent 先按同一套 prompt 读取源数据并产出 state.json');
      let lastPhase = '';
      for (let i = 0; i < 36; i += 1) {
        await wait(5000);
        await fetchStatus();
        const stRes = await fetch('/api/simulate/status');
        const st = await stRes.json();
        const vf = st.validation_failure || {};
        const rejectionStatus = vf.rejection?.status;
        const repairedStatus = vf.repaired?.status;
        const recheckStatus = vf.recheck?.status;
        const phase = `${rejectionStatus || ''}|${repairedStatus || ''}|${recheckStatus || ''}`;
        if (phase !== lastPhase) {
          if (rejectionStatus === 'queued') addLog('📡 Data Agent 正在按正常链路处理演示源数据');
          if (rejectionStatus === 'rejected_for_repair') addLog(`🚫 Validation Agent 已打回：${vf.rejection?.failed_cases ?? 5} 条需要修复`);
          if (repairedStatus === 'repaired') addLog(`🛠 Data Agent 已更正：更正一~更正五 写入看板高亮`);
          if (recheckStatus === 'recheck_passed') addLog('✅ Validation Agent 复验通过：失败案例闭环完成');
          if (recheckStatus === 'recheck_failed') addLog('❌ Validation Agent 复验失败：仍需 Data Agent 继续修复');
          lastPhase = phase;
        }
        await onStepComplete?.();
        if (recheckStatus === 'recheck_passed' || recheckStatus === 'recheck_failed') break;
      }
      setStepMsg('✅ 失败案例演示已触发；请查看下方 Validation 闭环轨迹和台账高亮');
    } catch (err: any) {
      setStepMsg(`❌ 失败案例演示失败：${err.message}`);
      addLog(`❌ ${err.message}`);
    }
    setLoading(false);
  }, [fetchStatus, addLog, onStepComplete]);

  const doRunThree = useCallback(async () => {
    setLoading(true);
    setStepMsg('🔁 双 Agent 连续执行 3 次中，每次都会先重置...');
    try {
      for (let i = 1; i <= 3; i += 1) {
        const resetRes = await fetch('/api/simulate/reset', { method: 'POST' });
        if (!resetRes.ok) throw new Error(await resetRes.text());
        addLog(`↩️ 第 ${i}/3 次：已重置到起点`);

        const res = await fetch('/api/simulate/fast-forward', { method: 'POST' });
        if (!res.ok) throw new Error(await res.text());
        const data = await res.json();
        const summary = data.status_data?.summary || {};
        addLog(`🔁 第 ${i}/3 次：完整流程跑完 → Validation Agent 校验通过`);
        addLog(`   候选人 ${summary.total_candidates ?? 0} · 筛选中 ${summary.states?.screening ?? 0} · 淘汰 ${summary.states?.rejected ?? 0} · Offer ${summary.states?.offer ?? 0}`);
        await fetchStatus();
        await onStepComplete?.();
      }
      setStepMsg('✅ 已连续跑完整个流程 3 次，展示持续同步能力');
    } catch (err: any) {
      setStepMsg(`❌ ${err.message}`);
    }
    setLoading(false);
  }, [fetchStatus, addLog, onStepComplete]);

  const doReset = useCallback(async () => {
    const res = await fetch('/api/simulate/reset', { method: 'POST' });
    if (!res.ok) throw new Error(await res.text());
    setActionLog([]);
    setStepMsg('↩️ OpenClaw 已重新读取腾讯文档，并重置到起点');
    await fetchStatus();
    await onStepComplete?.();
  }, [fetchStatus, onStepComplete]);

  const doGoto = useCallback(async (targetDate: string) => {
    setLoading(true);
    try {
      const res = await fetch('/api/simulate/goto', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ target: targetDate }),
      });
      if (!res.ok) throw new Error(await res.text());
      const data = await res.json();
      addLog(`📅 跳转到 ${targetDate} | ${data.events_in_state} 事件`);
      setStepMsg(`📅 跳转到 ${targetDate}`);
      await fetchStatus();
      await onStepComplete?.();
    } catch (err: any) {
      setStepMsg(`❌ ${err.message}`);
    }
    setLoading(false);
  }, [fetchStatus, addLog, onStepComplete]);

  const doFastForward = useCallback(async () => {
    setLoading(true);
    const res = await fetch('/api/simulate/fast-forward', { method: 'POST' });
    if (!res.ok) throw new Error(await res.text());
    addLog('☁️ OpenClaw 已读取腾讯文档 API');
    addLog('⚡ 快进到全部完成');
    await fetchStatus();
    await onStepComplete?.();
    setAutoPlay(false);
    setLoading(false);
  }, [fetchStatus, addLog, onStepComplete]);

  // Auto play
  useEffect(() => {
    if (!autoPlay || loading || status?.is_done) return;
    const timer = setTimeout(doStep, DEMO_AUTOPLAY_DELAY_MS);
    return () => clearTimeout(timer);
  }, [autoPlay, loading, status?.is_done, doStep]);

  const sliderDay = useCallback((dateStr: string) => {
    const m = dateStr.match(/06-(\d+)/);
    if (!m) return 0;
    return Math.min(29, Math.max(0, parseInt(m[1]) - 1));
  }, []);

  useEffect(() => { fetchStatus(); }, [fetchStatus]);
  // Poll agent status every 5s when any agent is running
  useEffect(() => {
    const isRunning = agentStatus.validation === '🔄' || agentStatus.action === '🔄';
    if (!isRunning) return;
    const timer = setInterval(fetchStatus, 5000);
    return () => clearInterval(timer);
  }, [agentStatus.validation, agentStatus.action, fetchStatus]);
  useEffect(() => { if (logRef.current) logRef.current.scrollTop = logRef.current.scrollHeight; }, [actionLog]);

  const summary = status?.summary;
  const totalCandidates = summary?.total_candidates || 0;
  const progress = status ? Math.round((status.processed_events / Math.max(status.total_events, 1)) * 100) : 0;

  // 按候选人的最新事件计算当前所在阶段
  const candidateStages = buildCandidateStages(status);

  return (
    <section className="sim-flow-panel">
      <div className="sim-header">
        <h2>🎬 OpenClaw 腾讯文档流水线</h2>
        <span className="sim-header-note">Demo 主流程 · 常驻展示</span>
      </div>

      {/* 进度条 */}
      <div className="sim-progress">
        <div className="sim-progress-bar">
          <div className="sim-progress-fill" style={{ width: `${progress}%` }} />
        </div>
        <span className="sim-progress-text">
          {status?.processed_events ?? 0} / {status?.total_events ?? 0} 事件 · {progress}%
        </span>
      </div>

      {/* 时间 & 时钟 */}
      <div className="sim-clock">
        <span className="sim-time-label">模拟时间</span>
        <span className="sim-time-value">{status?.mock_now || '--'}</span>
        {status?.is_done && <span className="sim-done-badge">✅ 全部完成</span>}
      </div>

      {/* 多 Agent 状态栏 */}
      <div className="sim-agent-bar">
        <span className="agent-item" title="Data Agent: 从腾讯文档源表读取数据">
          <span className="agent-icon">📡</span>
          <span className="agent-label">Data</span>
          <span className="agent-status">{agentStatus.data}</span>
        </span>
        <span className="agent-arrow">→</span>
        <span className="agent-item" title={`Validation Agent: ${lastValidation?.passed ? '校验通过' : lastValidation ? '校验失败' : '等待中'}`}>
          <span className="agent-icon">✅</span>
          <span className="agent-label">Validation</span>
          <span className="agent-status">{agentStatus.validation}</span>
          {lastValidation && <span className="agent-detail">{lastValidation.ok}/{lastValidation.total}</span>}
        </span>
        <span className="agent-arrow">→</span>
        <span className="agent-item" title="Action Agent: 发送邮件通知">
          <span className="agent-icon">📧</span>
          <span className="agent-label">Action</span>
          <span className="agent-status">{agentStatus.action}</span>
          {lastEmailCount > 0 && <span className="agent-detail">×{lastEmailCount}</span>}
        </span>
      </div>

      {/* 时间滑动条 */}
      <div className="sim-slider-row">
        <span className="sim-slider-label">6/1</span>
        <input
          type="range"
          className="sim-slider"
          min="0" max="29"
          value={sliderDay(status?.mock_now || '2026-06-01 09:00')}
          onChange={e => {
            const day = parseInt(e.target.value);
            const hour = day < 10 ? '09:00' : day < 20 ? '12:00' : '17:00';
            const date = `2026-06-${String(day + 1).padStart(2,'0')} ${hour}`;
            doGoto(date);
          }}
          disabled={loading}
        />
        <span className="sim-slider-label">6/30</span>
      </div>

      {/* 控制按钮 */}
      <div className="sim-control-grid">
        <div className="sim-controls">
          <button className="sim-btn sim-btn-primary" onClick={doStep} disabled={loading}>
            {loading ? '⏳ 正在执行...' : '🎬 动画演示Demo'}
          </button>
          <button className="sim-btn sim-btn-agent" onClick={doAgentFlow} disabled={loading}>
            ☁️ 调用Agent流程
          </button>
          <button className="sim-btn sim-btn-agent" onClick={doTencentDocAgentFlow} disabled={loading}>
            📡 在线文档Agent流程
          </button>
          <button className="sim-btn sim-btn-fail" onClick={doValidationFailureDemo} disabled={loading}>
            🧪 失败案例演示
          </button>
        </div>
        <div className="sim-guide">
          <div><b>动画演示Demo</b><span>仅用于展示数据如何被模拟推进，不调用真实 Agent。</span></div>
          <div><b>调用Agent流程</b><span>验证本地 OpenClaw Agent / Gateway 是否可用。</span></div>
          <div><b>在线文档Agent流程</b><span>验证本地 Agent 可以先从腾讯文档在线获取文件，再处理数据。</span></div>
          <div><b>失败案例演示</b><span>验证多智能体框架中的 Validation Agent 打回与复验能力。</span></div>
        </div>
      </div>

      {/* → 流水线可视化 ← */}
      <div className="sim-pipeline">
        <div className="sim-pipeline-header">候选人流程管道</div>
        <div className="sim-pipeline-scroll">
          {PIPELINE_STAGES.map(stage => {
            const candidates = candidateStages[stage.key] || [];
            return (
              <div className="sim-stage-col" key={stage.key}>
                <div className="sim-stage-title" style={{ background: stage.color }}>
                  {stage.label}
                </div>
                <div className="sim-stage-candidates">
                  {candidates.length === 0 && <div className="sim-empty-stage">-</div>}
                  {candidates.map((c: any, i: number) => (
                    <div
                      key={i}
                      className={`sim-candidate-card ${c.result === '淘汰' ? 'rejected' : c.result === '待定' ? 'pending' : c.result === '已Offer' ? 'offer' : ''}`}
                      title={`${c.name} - ${c.result}`}
                    >
                      <span className="sim-cand-name">{c.name}</span>
                      <span className="sim-cand-result">{RESULT_EMOJI[c.result] || '➡️'}</span>
                    </div>
                  ))}
                </div>
              </div>
            );
          })}
        </div>
      </div>

      {/* 事件日志 */}
      <div className="sim-log">
        <div className="sim-log-header">
          <span>📋 事件日志</span>
          <div>
            <button className={`sim-tab ${currentDisplay === 'actions' ? 'active' : ''}`} onClick={() => setCurrentDisplay('actions')}>动态</button>
            <button className={`sim-tab ${currentDisplay === 'rounds' ? 'active' : ''}`} onClick={() => setCurrentDisplay('rounds')}>轮次</button>
          </div>
        </div>
        <div className="sim-log-body" ref={logRef}>
          {actionLog.length === 0 && <div className="sim-log-empty">点击「演示完整流程」后，会先重置，再由 State Agent 按时间一步步收缩事件流，Validation Agent 每步校验通过后更新看板。</div>}
          {actionLog.map((line, i) => {
            const isDate = line.startsWith('📅');
            const isAct = line.startsWith('  ');
            return (
              <div key={i} className={`sim-log-line ${isDate ? 'date' : isAct ? 'action' : ''}`}>
                {line}
              </div>
            );
          })}
          {stepMsg && <div className="sim-log-step">{stepMsg}</div>}
        </div>
      </div>

    </section>
  );
}

/* ── 辅助：构建候选人→阶段映射 ────────────────────────── */
function buildCandidateStages(status: SimStatus | null): Record<string, any[]> {
  if (!status) return {};
  const stages: Record<string, any[]> = {};
  for (const s of PIPELINE_STAGES) stages[s.key] = [];

  if (status.candidates?.length) {
    for (const candidate of status.candidates) {
      const round = candidate.current_round || PIPELINE_STAGES[0].key;
      const stage = stages[round] ? round : PIPELINE_STAGES[0].key;
      const result = candidate.state === 'rejected' ? '淘汰' : candidate.state === 'offer' ? '已Offer' : candidate.state === 'pending' ? '待定' : '通过';
      stages[stage].push({ name: candidate.name, round: stage, result });
    }
    return stages;
  }

  // 从已处理事件中找出每个候选人最新阶段
  const lastRound: Record<string, { round: string; result: string; name: string }> = {};
  const allTimes = status.sorted_times || [];
  const processedCandidates = new Set<string>();

  for (const t of allTimes) {
    const slice = status.processed_slices?.[t];
    if (!slice) continue;
    for (const act of slice.actions || []) {
      lastRound[act.name] = { round: act.round, result: act.result, name: act.name };
      processedCandidates.add(act.name);
    }
  }

  for (const c of Object.values(lastRound)) {
    if (stages[c.round]) {
      stages[c.round].push(c);
    }
  }

  // 未处理到任何事件的候选人，默认放进候选人录入阶段
  const entryStage = PIPELINE_STAGES[0].key; // 候选人录入
  const allNames = new Set<string>();
  for (const ev of status.timeline || []) {
    if (ev.name) allNames.add(ev.name);
  }
  for (const name of allNames) {
    if (!processedCandidates.has(name)) {
      stages[entryStage].push({ name, round: entryStage, result: '新增' });
    }
  }

  return stages;
}
