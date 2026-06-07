import React, { useEffect, useMemo, useState } from 'react';
import { createRoot } from 'react-dom/client';
import './styles.css';
import SimFlowPanel from './SimFlowPanel';

type Candidate = {
  candidate_id?: string;
  candidate_key?: string;
  application_key?: string;
  name: string;
  age?: number;
  education?: string;
  school?: string;
  phone?: string;
  email?: string;
  role_hint?: string;
  role_title: string;
  years: number;
  skills: string[];
  source?: string;
  source_label?: string;
  current_round?: string;
  state: 'screening' | 'rejected' | string;
  rejection_reason?: string | null;
  scorecard: { weighted_total: number; recommendation: string };
  history: Array<{ to: string; reason: string; ts: string }>;
  validation_demo?: { case_id: string; status: string; original_bad_reason?: string; fixes?: string[]; error_label?: string; correction_label?: string; case_pair_id?: string };
};

type PipelineState = {
  generated_at: string;
  summary: {
    total_candidates: number;
    states: Record<string, number>;
    roles: Record<string, number>;
    rounds?: Record<string, number>;
    sources?: Record<string, number>;
  };
  candidates: Candidate[];
};

const api = async <T,>(path: string, options?: RequestInit): Promise<T> => {
  const response = await fetch(path, options);
  if (!response.ok) throw new Error(await response.text());
  return response.json();
};

const stageNames: Record<string, string> = {
  parsed: '资料解析',
  deduped: '重复检查',
  matched: '岗位匹配',
  validated: '信息校验',
  screening: '进入筛选',
  rejected: '不再推进',
};
const flow = ['parsed', 'deduped', 'matched', 'validated', 'screening'];

function scoreClass(score: number) {
  if (score >= 78) return 'good';
  if (score >= 66) return 'warn';
  return 'bad';
}

function stageLabel(state: string) {
  if (state === 'rejected') return '已拒绝';
  if (state === 'offer') return 'Offer';
  if (state === 'pending') return '待复核';
  return '筛选中';
}

function recommendation(candidate: Candidate) {
  if (candidate.rejection_reason) {
    if (candidate.rejection_reason.includes('experience')) return '经验暂不匹配';
    if (candidate.rejection_reason.includes('duplicate')) return '疑似重复候选人';
    return '暂不推进';
  }
  return candidate.scorecard.recommendation === 'strong_hire' ? '优先约面' : '进入下一轮';
}

function countBy<T>(items: T[], getKey: (item: T) => string) {
  return items.reduce<Record<string, number>>((acc, item) => {
    const key = getKey(item) || '未填写';
    acc[key] = (acc[key] || 0) + 1;
    return acc;
  }, {});
}

function ageBucket(age?: number) {
  if (!age) return '未填写';
  if (age <= 24) return '24岁及以下';
  if (age <= 29) return '25-29岁';
  if (age <= 34) return '30-34岁';
  if (age <= 39) return '35-39岁';
  return '40岁及以上';
}

function countEntries(values: Record<string, number>, limit = 6) {
  return Object.entries(values)
    .filter(([, value]) => value > 0)
    .sort((a, b) => b[1] - a[1])
    .slice(0, limit);
}

function MiniBars({ data }: { data: Array<[string, number]> }) {
  const max = Math.max(1, ...data.map(([, value]) => value));
  return <div className="miniBars">
    {data.map(([label, value]) => <div className="miniBarRow" key={label}>
      <span>{label}</span>
      <div className="miniBarTrack"><div className="miniBarFill" style={{ width: `${Math.max(8, value / max * 100)}%` }} /></div>
      <b>{value}</b>
    </div>)}
  </div>;
}

function LineChart({ data }: { data: Array<[string, number]> }) {
  const max = Math.max(1, ...data.map(([, value]) => value));
  const ticks = [max, Math.ceil(max / 2), 0];
  const points = data.map(([label, value], index) => {
    const x = data.length === 1 ? 180 : 52 + (index / (data.length - 1)) * 272;
    const y = 24 + (1 - value / max) * 88;
    return { x, y, value, label };
  });
  const line = points.map((point) => `${point.x},${point.y}`).join(' ');
  return <div className="lineChart">
    <svg viewBox="0 0 360 150" preserveAspectRatio="xMidYMid meet" role="img" aria-label="年龄段分布折线图">
      <line className="chartAxis" x1="44" y1="16" x2="44" y2="116" />
      <line className="chartAxis" x1="44" y1="116" x2="336" y2="116" />
      {ticks.map((tick) => {
        const y = 24 + (1 - tick / max) * 88;
        return <g key={tick}>
          <line className="chartGridLine" x1="44" y1={y} x2="336" y2={y} />
          <text className="axisTick" x="34" y={y + 4} textAnchor="end">{tick}</text>
        </g>;
      })}
      <polyline className="lineChartLine" points={line} />
      {points.map((point) => <g key={point.label}>
        <circle cx={point.x} cy={point.y} r="6" />
        <text className="pointValue" x={point.x} y={point.y - 10} textAnchor="middle">{point.value}</text>
        <text className="axisLabel" x={point.x} y="136" textAnchor="middle">{point.label}</text>
      </g>)}
    </svg>
  </div>;
}

function VerticalBars({ data }: { data: Array<[string, number]> }) {
  const max = Math.max(1, ...data.map(([, value]) => value));
  const tickValues = [max, Math.ceil(max / 2), 0];
  const plot = { left: 42, top: 14, right: 14, bottom: 34, width: 304, height: 92 };
  const barWidth = 18;
  const gap = data.length > 1 ? plot.width / data.length : plot.width;
  return <div className="barChart" role="img" aria-label="岗位用工方向柱状图">
    <svg viewBox="0 0 360 150" preserveAspectRatio="xMidYMid meet">
      <line className="chartAxis" x1={plot.left} y1={plot.top} x2={plot.left} y2={plot.top + plot.height} />
      <line className="chartAxis" x1={plot.left} y1={plot.top + plot.height} x2={plot.left + plot.width} y2={plot.top + plot.height} />
      {tickValues.map((tick) => {
        const y = plot.top + (1 - tick / max) * plot.height;
        return <g key={tick}>
          <line className="chartGridLine" x1={plot.left} y1={y} x2={plot.left + plot.width} y2={y} />
          <text className="axisTick" x={plot.left - 8} y={y + 4} textAnchor="end">{tick}</text>
        </g>;
      })}
      {data.map(([label, value], index) => {
        const x = plot.left + gap * index + gap / 2 - barWidth / 2;
        const height = Math.max(4, value / max * plot.height);
        const y = plot.top + plot.height - height;
        const valueInside = height >= 22;
        const valueY = valueInside ? y + 14 : Math.max(plot.top + 12, y - 7);
        return <g key={label}>
          <rect className="barColumn" x={x} y={y} width={barWidth} height={height} rx="6" />
          <text className={valueInside ? 'barValue inside' : 'barValue'} x={x + barWidth / 2} y={valueY} textAnchor="middle">{value}</text>
          <text className="axisLabel" x={x + barWidth / 2} y="136" textAnchor="middle">{label}</text>
        </g>;
      })}
    </svg>
  </div>;
}

function DonutChart({ data }: { data: Array<[string, number]> }) {
  const total = data.reduce((sum, [, value]) => sum + value, 0) || 1;
  let cursor = 0;
  const colors = ['#1f8a4c', '#5b8def', '#f59e0b', '#d65f5f', '#7b61ff', '#6b7280'];
  const gradient = data.map(([label, value], index) => {
    const start = cursor;
    const end = cursor + (value / total) * 100;
    cursor = end;
    return `${colors[index % colors.length]} ${start}% ${end}%`;
  }).join(', ');
  return <div className="donutWrap">
    <div className="donut" style={{ background: `conic-gradient(${gradient || '#e7dcc9 0 100%'})` }}>
      <span>{total}</span>
    </div>
    <div className="donutLegend">
      {data.map(([label, value], index) => <span key={label}><i style={{ background: colors[index % colors.length] }} />{label} {value}</span>)}
    </div>
  </div>;
}

function App() {
  const [state, setState] = useState<PipelineState | null>(null);
  const [query, setQuery] = useState('');
  const [filterMenuOpen, setFilterMenuOpen] = useState(false);
  const [activeFilterGroup, setActiveFilterGroup] = useState('stage');
  const [filters, setFilters] = useState<Record<string, string[]>>({});
  const [active, setActive] = useState<Candidate | null>(null);
  const [message, setMessage] = useState('看板准备就绪');
  const [overallOpen, setOverallOpen] = useState(true);
  const [chartsOpen, setChartsOpen] = useState(true);
  const [controlsOpen, setControlsOpen] = useState(true);

  const load = async () => {
    const next = await api<PipelineState>('/api/openclaw/state');
    setState(next);
    setMessage('已同步最新候选人结果');
  };

  useEffect(() => {
    void load().catch((error) => setMessage(error instanceof Error ? error.message : '加载失败'));
  }, []);

  const candidates = state?.candidates ?? [];
  const summary = state?.summary;
  const unique = (values: Array<string | undefined>) => Array.from(new Set(values.filter((value): value is string => Boolean(value)))).sort((a, b) => a.localeCompare(b, 'zh-CN'));
  const filterValue = (item: Candidate, key: string) => {
    const values: Record<string, string> = {
      stage: stageLabel(item.state),
      round: item.current_round || '',
      role: item.role_title,
      education: item.education || '',
    };
    return values[key] || '';
  };
  const filterGroups = useMemo(() => {
    return [
      { key: 'stage', label: '招聘状态', values: unique(candidates.map((item) => stageLabel(item.state))) },
      { key: 'round', label: '当前轮次', values: unique([...Object.keys(summary?.rounds || {}), ...candidates.map((item) => item.current_round)]) },
      { key: 'role', label: '应聘岗位', values: unique([...Object.keys(summary?.roles || {}), ...candidates.map((item) => item.role_title)]) },
      { key: 'education', label: '学历', values: unique(candidates.map((item) => item.education)) },
      { key: 'skills', label: '关键技能', values: unique(candidates.flatMap((item) => item.skills || [])) },
    ];
  }, [candidates, summary?.roles, summary?.rounds]);
  const activeGroup = filterGroups.find((group) => group.key === activeFilterGroup) || filterGroups[0];
  const activeFilterCount = Object.values(filters).reduce((total, values) => total + values.length, 0);
  const toggleFilterValue = (groupKey: string, value: string) => {
    setFilters((current) => {
      const currentValues = current[groupKey] || [];
      const nextValues = currentValues.includes(value) ? currentValues.filter((item) => item !== value) : [...currentValues, value];
      return { ...current, [groupKey]: nextValues };
    });
  };
  const passStructuredFilters = (item: Candidate) => {
    return Object.entries(filters).every(([key, values]) => {
      if (!values.length) return true;
      if (key === 'skills') return (item.skills || []).some((skill) => values.includes(skill));
      return values.includes(filterValue(item, key));
    });
  };
  const filtered = useMemo(() => {
    const text = query.trim().toLowerCase();
    return candidates
      .filter(passStructuredFilters)
      .filter((item) => {
        if (!text) return true;
        return [item.name, item.phone, item.email, stageLabel(item.state), item.current_round, item.role_title, item.education, item.school, `${item.age ?? ''}`, `${item.years}`, `${item.scorecard.weighted_total}`, ...(item.skills ?? [])]
          .join(' ')
          .toLowerCase()
          .includes(text);
      })
      .sort((a, b) => b.scorecard.weighted_total - a.scorecard.weighted_total);
  }, [candidates, filters, query]);

  const chartData = useMemo(() => {
    const ageCounts = countBy(candidates, (item) => ageBucket(item.age));
    return {
      status: countEntries(countBy(candidates, (item) => stageLabel(item.state)), 5),
      ages: ['24岁及以下', '25-29岁', '30-34岁', '35-39岁', '40岁及以上', '未填写'].map((label) => [label, ageCounts[label] || 0] as [string, number]).filter(([, value]) => value > 0),
      education: countEntries(countBy(candidates, (item) => item.education || '未填写'), 6),
      source: countEntries(countBy(candidates, (item) => item.source_label || item.source || '未填写'), 6),
      roles: countEntries(countBy(candidates, (item) => item.role_title || '未填写'), 6),
    };
  }, [candidates]);

  return (
    <main className="page">
      <SimFlowPanel onStepComplete={() => void load()} />

      <header className={`hero sectionPanel ${overallOpen ? 'open' : 'closed'}`}>
        <div className="sectionHead">
          <div className="sectionLabel compact"><span>01</span><div><b>整体数据</b><small>候选人池核心指标</small></div></div>
          <button className="secondary" onClick={() => setOverallOpen((open) => !open)}>{overallOpen ? '收起' : '展开'}</button>
        </div>
        {overallOpen && <>
          <div>
            <p className="eyebrow">HR Recruitment Dashboard</p>
            <h1>候选人筛选看板</h1>
            <p className="intro">展示姓名、年龄、学历、岗位轮次、评委轮次和推进结论。</p>
          </div>
          <div className="hero-side">
            <div className="runtime">
              <span>同步状态</span>
              <strong>{message}</strong>
              <small>{state?.generated_at ? new Date(state.generated_at).toLocaleString('zh-CN') : '--'}</small>
            </div>
            <div className="hero-charts">
              <div className="hc-item"><span>候选人</span><strong className="hc-num">{summary?.total_candidates ?? 0}</strong></div>
              <div className="hc-item"><span>筛选中</span>
                <div className="hc-bar"><div className="hc-fill screening" style={{width: `${summary?.states.screening ?? 0}0%`}}/></div>
                <strong className="hc-num">{summary?.states.screening ?? 0}</strong>
              </div>
              <div className="hc-item"><span>Offer</span>
                <div className="hc-bar"><div className="hc-fill offer" style={{width: `${summary?.states.offer ?? 0}0%`}}/></div>
                <strong className="hc-num">{summary?.states.offer ?? 0}</strong>
              </div>
              <div className="hc-item"><span>待复核</span>
                <div className="hc-bar"><div className="hc-fill pending" style={{width: `${summary?.states.pending ?? 0}0%`}}/></div>
                <strong className="hc-num">{summary?.states.pending ?? 0}</strong>
              </div>
              <div className="hc-item"><span>已拒绝</span>
                <div className="hc-bar"><div className="hc-fill rejected" style={{width: `${summary?.states.rejected ?? 0}0%`}}/></div>
                <strong className="hc-num">{summary?.states.rejected ?? 0}</strong>
              </div>
              <div className="hc-item"><span>岗位数</span><strong className="hc-num">{Object.keys(summary?.roles ?? {}).length}</strong></div>
            </div>
          </div>
        </>}
      </header>

      <section className={`chartGrid sectionPanel ${chartsOpen ? 'open' : 'closed'}`}>
        <div className="sectionHead">
          <div className="sectionLabel">
            <span>02</span>
            <div><b>图表分析</b><small>年龄、学历、来源和岗位结构</small></div>
          </div>
          <button className="secondary" onClick={() => setChartsOpen((open) => !open)}>{chartsOpen ? '收起' : '展开'}</button>
        </div>
        {chartsOpen && <>
        <article className="chartCard">
          <div className="chartTitle"><b>招聘状态分布</b><small>看当前候选池推进健康度</small></div>
          <MiniBars data={chartData.status} />
        </article>
        <article className="chartCard">
          <div className="chartTitle"><b>年龄段分布</b><small>评估人才梯队年轻化结构</small></div>
          <LineChart data={chartData.ages} />
        </article>
        <article className="chartCard chartCombo">
          <div className="chartTitle"><b>学历 / 来源结构</b></div>
          <div className="splitDonuts">
            <div className="compactDonut">
              <b>学历结构</b>
              <DonutChart data={chartData.education} />
            </div>
            <div className="compactDonut">
              <b>候选人来源</b>
              <DonutChart data={chartData.source} />
            </div>
          </div>
        </article>
        <article className="chartCard">
          <div className="chartTitle"><b>岗位 / 用工方向分布</b></div>
          <VerticalBars data={chartData.roles} />
        </article>
        </>}
      </section>

      <section className={`detailsBlock ${controlsOpen ? 'open' : 'closed'}`}>
        <div className="detailsHead">
          <div className="sectionLabel">
            <span>03</span>
            <div><b>台账检索</b><small>支持按关键字筛选候选人信息</small></div>
          </div>
          <button className="secondary" onClick={() => setControlsOpen((open) => !open)}>{controlsOpen ? '收起' : '展开'}</button>
        </div>
        {controlsOpen && <>
          <section className="toolbar">
            <div className="filterRoot">
              <button className="filterTrigger" onClick={() => setFilterMenuOpen((open) => !open)}>筛选 · {activeFilterCount}</button>
              {filterMenuOpen && <div className="cascadeMenu">
                <div className="filterGroups">
                  {filterGroups.map((group) => <button className={activeFilterGroup === group.key ? 'active' : ''} onClick={() => setActiveFilterGroup(group.key)} key={group.key}>{group.label}</button>)}
                  <button className="clearFilters" onClick={() => setFilters({})}>清空筛选</button>
                </div>
                {activeGroup && <div className="filterValues">
                  <div className="filterTitle">{activeGroup.label}</div>
                  {activeGroup.values.map((value) => <label key={value}>
                    <input type="checkbox" checked={(filters[activeGroup.key] || []).includes(value)} onChange={() => toggleFilterValue(activeGroup.key, value)} />
                    <span className="fakeCheck">✓</span>
                    <span className="filterValueText">{value}</span>
                  </label>)}
                </div>}
              </div>}
            </div>
            <input value={query} onChange={(event) => setQuery(event.target.value)} placeholder="输入关键词，或从左侧筛选菜单选择条件" />
          </section>

          <section className="board">
            <div className="board-head"><h2>候选人列表</h2><span>{filtered.length} / {candidates.length} 人</span></div>
            <div className="table-wrap">
              <table>
                <thead><tr><th>姓名</th><th>招聘状态</th><th>当前轮次</th><th>应聘岗位</th><th>年龄</th><th>学历</th><th>工作年限</th><th>综合评分</th><th>关键技能</th></tr></thead>
                <tbody>{filtered.map((item) => {
                  return <tr className={item.validation_demo ? 'validation-repaired-row' : ''} key={item.application_key || item.candidate_key || item.phone || item.name} onClick={() => setActive(item)}>
                    <td><b>{item.name}</b>{item.validation_demo && <em className="repairTag">{item.validation_demo.correction_label || '更正'}</em>}<small>{item.phone || item.email || '-'}</small></td>
                    <td><span className={`badge ${item.state}`}>{stageLabel(item.state)}</span></td>
                    <td><b>{item.current_round || '-'}</b></td>
                    <td><b>{item.role_title}</b></td>
                    <td>{item.age ? `${item.age} 岁` : '-'}</td>
                    <td><b>{item.education || '-'}</b><small>{item.school || ''}</small></td>
                    <td>{item.years} 年</td>
                    <td><strong className={`score ${scoreClass(item.scorecard.weighted_total)}`}>{item.scorecard.weighted_total}</strong></td>
                    <td><div className="skills">{item.skills.slice(0, 4).map((skill) => <span key={skill}>{skill}</span>)}</div></td>
                  </tr>;
                })}</tbody>
              </table>
            </div>
          </section>
        </>}
      </section>

      {active && <div className="drawerOverlay" onClick={() => setActive(null)}>
        <aside className="drawer" onClick={(event) => event.stopPropagation()}>
          <button onClick={() => setActive(null)}>关闭</button>
          <h3>{active.name}</h3>
          <p>{active.phone || '-'} · {active.email || '-'}</p>
          <div className="detail-grid">
            <div><span>招聘状态</span><strong>{stageLabel(active.state)}</strong></div>
            <div><span>当前轮次</span><strong>{active.current_round || '-'}</strong></div>
            <div><span>综合评分</span><strong>{active.scorecard.weighted_total}</strong></div>
            <div><span>应聘岗位</span><strong>{active.role_title}</strong></div>
            <div><span>年龄 / 学历</span><strong>{active.age || '-'} 岁 · {active.education || '-'}</strong></div>
            <div><span>毕业院校</span><strong>{active.school || '-'}</strong></div>
            <div><span>来源</span><strong>{active.source_label || active.source}</strong></div>
          </div>
          <h4>关键技能</h4>
          <div className="skills large">{active.skills.map((skill) => <span key={skill}>{skill}</span>)}</div>
          {active.validation_demo && <>
            <h4>Validation 打回修复</h4>
            <div className="validationBox">
              <b>{active.validation_demo.error_label || active.validation_demo.case_id} → {active.validation_demo.correction_label || '更正'} · 已修复并重新入库</b>
              <span>打回原因：{active.validation_demo.original_bad_reason || '-'}</span>
              {(active.validation_demo.fixes || []).map((fix) => <i key={fix}>{fix}</i>)}
            </div>
          </>}
          <h4>处理路径</h4>
          <div className="timeline">{active.history.map((step, index) => <div key={index}><b>{stageNames[step.to] || step.to}</b><span>{step.reason === 'ready for next round' ? '符合规则，建议进入下一轮' : step.reason}</span></div>)}</div>
        </aside>
      </div>}
    </main>
  );
}

createRoot(document.getElementById('root')!).render(<App />);
