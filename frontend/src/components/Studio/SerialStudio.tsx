import { copyToClipboard } from "../../copyText";
import { useCallback, useEffect, useRef, useState } from "react";
import { BookOpen, Clipboard, FileText, Pause, Play, Plus, RefreshCw, Settings2, Sparkles } from "lucide-react";
import { callLimit, isActiveJob, isResumableSerial, serialBudget, serialEstimate, serialStatus, serialStyles, type SerialStyle } from "../../serialPolicy";
import { Feedback, type Api } from "./shared";

type ThreadPlan = { id: string; title: string; clue: string; payoff: string; plant: number; due: number };
type Thread = ThreadPlan & { status: "planned" | "planted" | "advanced" | "resolved"; last_number?: number; quote?: string };
type Arc = {
  title: string; location: string; goal: string; obstacle: string; turn: string; outcome: string;
  start: number; end: number; volume: number;
  chapters: { number: number; title: string; beat: string; ending: string }[];
};
type Plan = {
  title: string; synopsis: string; world: string; main_conflict: string; ending: string;
  style: { voice: string; pacing: string; dialogue: string; avoid: string };
  characters: { name: string; role: string; motivation: string; arc: string }[];
  volumes: { number: number; title: string; summary: string; start: number; end: number }[];
  threads: ThreadPlan[];
};
type Note = {
  number: number; chapter_id: string; milestone?: string; summary: string; quote: string; stale: boolean; words: number;
  states: { name: string; state: string; quote: string }[];
  events: { id: string; status: string; quote: string }[];
};

export type SerialJob = {
  id: string;
  kind: string;
  status: string;
  current?: number;
  count?: number;
  error?: string;
  updated_at?: string;
  cancel_requested?: boolean;
  payload?: { cost_limit?: number; total_words?: number; max_calls?: number; target_words?: number };
  result?: {
    phase?: string;
    calls_used?: number;
    words?: number;
    start_number?: number;
    last_length?: { chapter_id?: string; final_words?: number; target_words?: number; min_words?: number; max_words?: number };
    reason?: string;
    plan_ready?: boolean;
    saved_sections?: number;
    review_ready?: boolean;
  };
};

type SerialDetails = { job: SerialJob | null; plan: Plan | null; arc: Arc | null; notes: Note[]; threads: Thread[]; arcs: Arc[]; changed: boolean; stale_notes?: number; unavailable_notes?: number[]; skips_confirmed?: boolean; spend?: { estimated: number; unpriced: number; needs_confirmation: boolean } };
type Props = {
  api: Api;
  novelId: string;
  latestJob?: SerialJob;
  planningStyle?: string;
  apiReady?: boolean;
  locked: boolean;
  dirty: boolean;
  outlineDirty?: boolean;
  selectedTemplate?: string;
  promptPicker?: React.ReactNode;
  onJob: (job: SerialJob) => void;
  onSettings: () => void;
  onChapter: (chapterId: string) => void;
};

const numberFormat = new Intl.NumberFormat("zh-CN");
const n = (value: number) => numberFormat.format(value);
const threadStatus: Record<string, string> = { planned: "待埋设", planted: "已埋设", advanced: "有进展", resolved: "推测已回收" };
const range = (start: number, end: number) => start === end ? `第 ${n(start)} 章` : `第 ${n(start)}–${n(end)} 章`;
const post = (body?: object) => ({ method: "POST", ...(body && { body: JSON.stringify(body) }) });
function describePlan(plan: Plan, arc: Arc | null) {
  return [
    plan.title, "故事简介", plan.synopsis, "世界观", plan.world, "主线冲突", plan.main_conflict, "全书结局", plan.ending,
    "写作风格", `叙事声音　${plan.style.voice}`, `节奏　${plan.style.pacing}`,
    `对白　${plan.style.dialogue}`, `避免　${plan.style.avoid}`,
    "主要人物", ...plan.characters.map(c => `${c.name} · ${c.role}\n动机　${c.motivation}\n人物弧线　${c.arc}`),
    "分卷规划", ...plan.volumes.map(v => `${v.title} · ${range(v.start, v.end)}\n${v.summary}`),
    "伏笔", ...plan.threads.map(t => `${t.title}\n第 ${t.plant} 章埋设　${t.clue}\n第 ${t.due} 章回收　${t.payoff}`),
    ...(arc ? ["所选副本 · " + range(arc.start, arc.end), arc.title, "地点　" + arc.location, "目标　" + arc.goal,
      "阻碍　" + arc.obstacle, "转折　" + arc.turn, "收束　" + arc.outcome,
      ...arc.chapters.map(c => `第 ${c.number} 章 ${c.title}\n小情节　${c.beat}\n章末　${c.ending}`)] : []),
  ].join("\n\n");
}

export default function SerialStudio({
  api, novelId, latestJob, apiReady, locked, dirty, outlineDirty, planningStyle,
  selectedTemplate, promptPicker, onJob, onSettings, onChapter,
}: Props) {
  const [details, setDetails] = useState<SerialDetails>();
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const [detailError, setDetailError] = useState("");
  const [reload, setReload] = useState(0);
  const [older, setOlder] = useState<Note[]>([]);
  const [hasOlder, setHasOlder] = useState(true);
  const [olderBusy, setOlderBusy] = useState(false);
  const [olderError, setOlderError] = useState("");
  const [archiveArc, setArchiveArc] = useState("");
  const [pastArcs, setPastArcs] = useState<Arc[]>([]);
  const [arcBusy, setArcBusy] = useState(false);
  const [arcMore, setArcMore] = useState(true);
  const [arcError, setArcError] = useState("");
  const arcRequest = useRef<AbortController>();
  const [costLine, setCostLine] = useState("");
  const [resumeLine, setResumeLine] = useState<string | null>(null);
  const [acceptedBilling, setAcceptedBilling] = useState("");
  const [acceptedSkips, setAcceptedSkips] = useState("");
  const [totalWords, setTotalWords] = useState("1000000");
  const [targetWords, setTargetWords] = useState("2000");
  const [style, setStyle] = useState<SerialStyle>("auto");
  const [instructions, setInstructions] = useState("");
  const [pauseAfter, setPauseAfter] = useState(1);
  const [maxCalls, setMaxCalls] = useState<string | null>(null);
  const [resumeCalls, setResumeCalls] = useState<string | null>(null);
  const [resumeMode, setResumeMode] = useState(1);
  const [refreshContext, setRefreshContext] = useState(false);
  const [manualCopy, setManualCopy] = useState("");
  const [copyMessage, setCopyMessage] = useState("");
  const [showContinuation, setShowContinuation] = useState(false);
  const writeLock = useRef(false);
  const olderLock = useRef(false);
  const previousSubmission = useRef<{ spec: string; key: string }>();
  const serialPath = `/novels/${novelId}/serial`;
  const job = latestJob ?? details?.job ?? undefined;
  const detailKey = [
    latestJob?.id, latestJob?.status, latestJob?.current, latestJob?.updated_at, latestJob?.result?.phase,
  ].join("|");

  useEffect(() => {
    const controller = new AbortController();
    void api<SerialDetails>(serialPath, { signal: controller.signal }).then(result => {
      if (controller.signal.aborted) return;
      setDetails(result);
      setDetailError("");
    }).catch(e => {
      if (!controller.signal.aborted) setDetailError(e.message);
    });
    return () => controller.abort();
  }, [api, detailKey, reload, serialPath]);

  const jobId = job?.id;
  useEffect(() => {
    setOlder([]);
    setArchiveArc("");
    setPastArcs([]);
    setArcMore(true);
    setArcError("");
    setCostLine("");
    setResumeLine(null);
    setAcceptedBilling("");
    setHasOlder(true);
    setOlderError("");
    setResumeCalls(null);
    setRefreshContext(false);
    setManualCopy("");
    setCopyMessage("");
    setShowContinuation(false);
  }, [jobId]);

  const actualWords = job?.result?.words ?? 0;
  const plannedWords = job?.payload?.total_words ?? 0;
  const completed = job?.current ?? 0;
  const count = job?.count ?? 0;
  const callsUsed = job?.result?.calls_used ?? 0;
  const budget = job?.payload?.max_calls ?? 0;
  const active = isActiveJob(job?.status);
  const paused = isResumableSerial(job?.status);
  const detailMatches = !!job && details?.job?.id === job.id;
  const canStart = !!details && !active && !paused && ((job?.status !== "succeeded" && job?.status !== "stopped") || showContinuation);
  const plan = detailMatches ? details?.plan : undefined;
  const currentArc = detailMatches ? details?.arc ?? null : null;
  const estimate = serialEstimate(Number(totalWords), Number(targetWords));
  const refreshCount = Math.max(0, (details?.stale_notes ?? 0) - (details?.unavailable_notes?.length ?? 0));
  const estimatedNow = estimate ? refreshCount + (pauseAfter < 0 ? 1 : pauseAfter === 1 ? estimate.trialCalls : estimate.fullCalls) : 0;
  const suggestedBudget = estimate
    ? Math.min(50_000, refreshCount + serialBudget(estimate.chapters, Number(targetWords), pauseAfter)) : null;
  const budgetInput = maxCalls ?? (suggestedBudget === null ? "" : String(suggestedBudget));
  const minimumResumeBudget = Math.max(budget, callsUsed + 1, 1);
  const resumeInput = resumeCalls ?? String(serialBudget(Math.max(1, count - completed),
    job?.payload?.target_words ?? 2000, resumeMode, callsUsed + refreshCount, budget));
  const hasUnsavedDraft = dirty || outlineDirty;
  const arcs = detailMatches ? [...new Map([...details.arcs, ...pastArcs].map(a => [a.start, a])).values()]
    .sort((a, b) => b.start - a.start) : [];
  const selectedArc = detailMatches && archiveArc ? arcs.find(a => String(a.start) === archiveArc) ?? currentArc : currentArc;
  const spend = detailMatches ? details.spend : undefined;
  const activeLimit = job?.payload?.cost_limit;
  const nextLimit = resumeLine ?? (activeLimit ? String(activeLimit) : "");
  const needsApproval = !!nextLimit && !!spend?.needs_confirmation;
  const billingSignature = [jobId, job?.updated_at, callsUsed, spend?.unpriced, spend?.estimated].join("/");
  const acceptUnpriced = !!needsApproval && acceptedBilling === billingSignature;
  const unavailable = details?.unavailable_notes ?? [];
  const skipSignature = [jobId, job?.updated_at, ...unavailable].join("/");
  const requiresSkip = !!unavailable.length && !(paused && details?.skips_confirmed);
  const skipBlocked = requiresSkip && acceptedSkips !== skipSignature;
  const limitMet = !!nextLimit && Number(nextLimit) <= (spend?.estimated ?? 0);
  const notes = detailMatches ? [...new Map([...older, ...details.notes].map(note => [note.number, note])).values()].sort((a, b) => b.number - a.number) : [];
  const abortOlder = useRef<AbortController>();

  useEffect(() => () => {
    abortOlder.current?.abort();
    arcRequest.current?.abort();
  }, [jobId, details?.changed]);

  const loadPastArcs = async () => {
    const last = arcs[arcs.length - 1];
    if (!last || arcBusy || !jobId) return;
    const controller = new AbortController();
    arcRequest.current = controller;
    setArcBusy(true);
    setArcError("");
    try {
      const batch = await api<{ arcs: Arc[]; job_id: string }>(
        serialPath + "/arcs?job_id=" + encodeURIComponent(jobId) + "&before=" + last.start,
        { signal: controller.signal });
      if (batch.job_id === jobId && !controller.signal.aborted) {
        setPastArcs(previous => [...previous, ...batch.arcs]);
        setArcMore(batch.arcs.length === 12);
        if (batch.arcs.length) setArchiveArc(String(batch.arcs[0].start));
      }
    } catch (e) {
      if (!controller.signal.aborted) setArcError(e instanceof Error ? e.message : "读取历史副本失败。");
    } finally {
      if (arcRequest.current === controller) setArcBusy(false);
    }
  };

  const perform = async (fn: () => Promise<SerialJob>) => {
    if (writeLock.current) return;
    writeLock.current = true;
    setBusy(true);
    setError("");
    try {
      // Never carry an acknowledgement into a later attempt, even if a
      // successful server response is lost before it reaches this tab.
      setAcceptedBilling("");
      setAcceptedSkips("");
      const updated = await fn();
      if (updated.status === "pending") {
        abortOlder.current?.abort();
        arcRequest.current?.abort();
        setPastArcs([]);
        setArchiveArc("");
        setArcMore(true);
        setOlder([]);
        setHasOlder(true);
      }
      onJob(updated);
      setReload(value => value + 1);
    } catch (e) {
      setError(e instanceof Error ? e.message : "操作失败，请重试。");
      setReload(value => value + 1);
    } finally {
      writeLock.current = false;
      setBusy(false);
    }
  };

  const start = (event: React.FormEvent) => {
    event.preventDefault();
    if (!canStart || skipBlocked || busy || locked || hasUnsavedDraft || !apiReady || !estimate) return;
    const budgetValue = callLimit(budgetInput);
    if (!budgetValue) return;
    const spec = {
      total_words: Number(totalWords), target_words: Number(targetWords), style_preset: style,
      instructions: instructions.trim(), pause_after: pauseAfter, max_calls: budgetValue,
      ...(selectedTemplate && { prompt_template_id: selectedTemplate }),
      ...(costLine && { cost_limit: Number(costLine) }),
      ...(requiresSkip && { skip_notes: unavailable }),
    };
    if (pauseAfter === 0 && !window.confirm(`连续写作将新增至少 ${n(spec.total_words)} 字，最多尝试调用模型 ${n(budgetValue)} 次。确认开始？`)) return;
    const signature = JSON.stringify(spec);
    if (previousSubmission.current?.spec !== signature) {
      previousSubmission.current = { spec: signature, key: globalThis.crypto?.randomUUID?.() ?? `serial-${Date.now()}-${Math.random().toString(36).slice(2)}` };
    }
    const key = previousSubmission.current.key;
    void perform(async () => {
      const created = await api<SerialJob>(serialPath, post({ ...spec, idempotency_key: key }));
      if (previousSubmission.current?.key === key) previousSubmission.current = undefined;
      return created;
    });
  };

  const resume = (event: React.FormEvent) => {
    event.preventDefault();
    if (!job?.updated_at || !paused || busy || locked || hasUnsavedDraft || !apiReady || !detailMatches || (details.changed && !refreshContext)) return;
    const limit = callLimit(resumeInput, minimumResumeBudget);
    if (!limit || skipBlocked || limitMet || (needsApproval && !acceptUnpriced)) return;
    if (resumeMode === 0 && !window.confirm(`将持续写到目标，剩余调用额度最多 ${n(limit - callsUsed)} 次。确认继续？`)) return;
    void perform(() => api<SerialJob>(`/jobs/${job.id}/resume`, post({
      max_calls: limit, pause_after: resumeMode, refresh_context: details.changed && refreshContext,
      expected_updated_at: job.updated_at,
      ...(requiresSkip && { skip_notes: unavailable }),
      ...(nextLimit && { cost_limit: Number(nextLimit), accept_unpriced: needsApproval && acceptUnpriced }),
    })));
  };

  const finish = () => {
    if (!job || !paused || busy || locked) return;
    if (window.confirm("结束后无法恢复此轮任务，已写的正文和记录会保留。可以另开一轮继续创作。确认结束本轮？")) {
      void perform(() => api<SerialJob>(`/jobs/${job.id}/finish`, post()));
    }
  };

  const loadOlder = async () => {
    const last = notes[notes.length - 1];
    if (!last || olderLock.current) return;
    const controller = new AbortController();
    abortOlder.current = controller;
    olderLock.current = true;
    setOlderBusy(true);
    setOlderError("");
    try {
      const batch = await api<SerialDetails>(`${serialPath}?before=${last.number}`, { signal: controller.signal });
      if (batch.job?.id === jobId && !controller.signal.aborted) {
        setOlder(previous => [...previous, ...batch.notes]);
        setHasOlder(batch.notes.length >= 20);
      }
    } catch (e) {
      if (!controller.signal.aborted) setOlderError(e instanceof Error ? e.message : "读取历史记忆失败。");
    } finally {
      if (abortOlder.current === controller) {
        olderLock.current = false;
        setOlderBusy(false);
      }
    }
  };

  const copyPlan = async () => {
    if (!plan) return;
    const text = describePlan(plan, selectedArc);
    if (await copyToClipboard(text)) {
      setCopyMessage("规划已复制。");
      setManualCopy("");
    } else {
      setManualCopy(text);
      setCopyMessage("请在下方文本框里选中并复制规划。");
    }
  };

  return <section className="section-card studio serial-page" aria-labelledby="serial-title">
    <div className="section-intro">
      <div className="section-icon"><BookOpen size={20} /></div>
      <div>
        <h2 id="serial-title">长篇连载</h2>
        <p>从现有灵感和设定起步，按卷规划、分副本推进，逐章保存正文与续写记忆。</p>
      </div>
    </div>
    {detailError && <div className="serial-reload">
      <Feedback error={detailError} />
      <button type="button" className="button outline small" onClick={() => setReload(value => value + 1)}><RefreshCw size={14} /> 重新读取</button>
    </div>}
    {!details && !detailError && <p className="studio-status" role="status">正在读取连载进度…</p>}
    {job && <div className="serial-progress">
      <div className="serial-progress-heading">
        <div>
          <span className="serial-progress-label">本轮自动创作</span>
          <h3>{job.result?.phase || (job.status === "succeeded" ? "创作完成" : "等待规划")}</h3>
        </div>
        <span className={`serial-state ${job.status === "failed" ? "serial-state-error" : ""}`}>{serialStatus(job.status, job.cancel_requested)}</span>
      </div>
      {plannedWords > 0 && <progress aria-label="本轮新增正文进度" value={Math.min(actualWords, plannedWords)} max={plannedWords} />}
      <dl className="serial-metrics">
        <div><dt>已新增正文</dt><dd>{n(actualWords)} <small>/ {n(plannedWords)} 字</small></dd></div>
        <div><dt>已写章节</dt><dd>{n(completed)} <small>/ {n(count)} 章</small></dd></div>
        <div><dt>调用尝试</dt><dd>{n(callsUsed)} <small>/ {n(budget)} 次</small></dd></div>
      </dl>
      {spend && (!!activeLimit || spend.estimated > 0) && <p className="serial-subtle">
        本轮已记录估算金额 {Number(spend.estimated.toFixed(6)).toLocaleString("zh-CN", { maximumFractionDigits: 6 })}
        {activeLimit ? " / 暂停线 " + activeLimit : ""}{spend.unpriced ? " · " + spend.unpriced + " 次尚无法完整估价" : ""}
      </p>}
      {(job.error || job.result?.reason) && <p className={job.error ? "studio-error" : "serial-subtle"}>{job.error || job.result?.reason}</p>}
      {(job.result?.review_ready || !!job.result?.saved_sections) && <p className="serial-subtle">
        {job.result.review_ready ? "本章已审读，等待核对记忆与伏笔。" : "本章已暂存 " + n(job.result.saved_sections ?? 0) + " 节，整章校验后才会加入正文。"}
      </p>}
      {job.result?.last_length && <p className="serial-subtle">最新章节 {n(job.result.last_length.final_words ?? 0)} 字，目标 {n(job.result.last_length.target_words ?? 0)} 字。</p>}
      <div className="studio-actions">
        {active && <button className="button outline" disabled={busy || job.cancel_requested} onClick={() =>
          void perform(() => api<SerialJob>(`/jobs/${job.id}/pause`, post()))
        }><Pause size={16} /> {job.cancel_requested ? "正在暂停" : "暂停连载"}</button>}
        {job.result?.last_length?.chapter_id && <button className="button soft" onClick={() => onChapter(job.result!.last_length!.chapter_id!)}><FileText size={16} /> 阅读最新章</button>}
        {(job.status === "succeeded" || job.status === "stopped") && !showContinuation && <button className="button primary" onClick={() => setShowContinuation(true)}><Plus size={16} /> 规划下一轮续篇</button>}
      </div>
    </div>}
    <Feedback error={error} busy={busy} />
    {!apiReady && !active && <div className="serial-notice">
      <p>{apiReady === false ? "配置模型 API 后即可开始创作。" : "正在检查模型配置…"}</p>
      {apiReady === false && <button type="button" className="button soft small" onClick={onSettings}><Settings2 size={15} /> 模型设置</button>}
    </div>}
    {hasUnsavedDraft && !active && <p className="studio-callout">继续前，请先保存{dirty && outlineDirty ? "正文和大纲" : dirty ? "正文" : "大纲"}中的修改。</p>}
    {!active && refreshCount > 0 && <p className="studio-callout" role="status">
      前文有 {n(refreshCount)} 章记忆待更新。启动后会先逐章刷新，再规划或续写。
      每章至少使用一次调用，计入本轮上限。原稿保持不变。
    </p>}
    {!active && !!unavailable.length && (paused || canStart) && <div className="studio-callout">
      第 {unavailable.slice(0, 12).join("、")}{unavailable.length > 12 ? " 等 " + n(unavailable.length) : ""} 章
      原文不足 4 字或超过 24,000 字，无法核对原句。可先整理正文，或保留原稿并跳过这些机器笔记。
      {requiresSkip ? <label className="studio-check serial-context-check">
        <input type="checkbox" checked={!skipBlocked} onChange={e => setAcceptedSkips(e.target.checked ? skipSignature : "")} />
        本轮跳过以上笔记，不采用旧引文和人物状态。
      </label> : <p>本轮已确认跳过，旧笔记继续停用。</p>}
    </div>}
    {paused && job && <form className="serial-form studio-fields" onSubmit={resume}>
      <h3>继续创作</h3>
      {detailMatches && details.changed && <label className="studio-check serial-context-check">
        <input type="checkbox" checked={refreshContext} onChange={e => setRefreshContext(e.target.checked)} />
        正文或设定已更新。按当前稿件刷新资料，舍弃未成章的分节，重排后续小情节。
      </label>}
      <div className="serial-field-grid">
        <label>启动方式<select value={resumeMode} onChange={e => setResumeMode(Number(e.target.value))}>
          <option value={1}>再写一章后暂停</option><option value={0}>连续写到目标</option>
        </select></label>
        <label>累计调用上限<input type="number" min={minimumResumeBudget} max={50_000} step={1} value={resumeInput}
          onChange={e => setResumeCalls(e.target.value)} required /></label>
      </div>
      <label>本轮估算金额暂停线{activeLimit ? "" : "（可选）"}
        <input type="number" min="0.000001" max="10000000" step="any" required={!!activeLimit} value={nextLimit}
          placeholder="按模型设置中的单价货币计算" onChange={e => setResumeLine(e.target.value)} />
      </label>
      {limitMet && <p className="studio-callout">估算已达到暂停线。核对账单后可调高金额再继续。</p>}
      {needsApproval && <label className="studio-check serial-context-check">
        <input type="checkbox" checked={acceptUnpriced} onChange={e => setAcceptedBilling(e.target.checked ? billingSignature : "")} />
        我已核对账单，接受 {spend?.unpriced} 次调用缺少完整计费信息，继续写作。
      </label>}
      <p className="serial-subtle">估算按上次返回的用量检查，可能超出一次请求的费用。请在供应商端设置硬预算。</p>
      <p className="serial-subtle">{callsUsed >= budget ? "已用完调用预算。提高累计上限后再继续。" : "继续时从已保存章节接着写。"}继续后会向当前模型发送本书必要资料和未完成分节，供应商收到的请求可能计费。</p>
      {resumeCalls !== null && <div><button className="text-button" type="button" onClick={() => setResumeCalls(null)}>采用建议上限</button></div>}
      <div className="studio-actions"><button type="submit" className="button primary"
        disabled={!job.updated_at || skipBlocked || limitMet || (needsApproval && !acceptUnpriced) || busy || locked || hasUnsavedDraft || !apiReady || !detailMatches || (details.changed && !refreshContext) || !callLimit(resumeInput, minimumResumeBudget)}>
        <Play size={16} /> 继续连载
      </button><button type="button" className="button outline" disabled={busy || locked} onClick={finish}>结束本轮</button></div>
    </form>}
    {canStart && <form className="serial-form studio-fields" onSubmit={start}>
      <div className="serial-form-heading">
        <h3>{showContinuation ? "续篇设置" : "创作设置"}</h3>
        {showContinuation && <button className="text-button" type="button" onClick={() => setShowContinuation(false)}>收起</button>}
      </div>
      <div className="serial-field-grid">
        <label>本轮新增正文字数<input type="number" min={1_000} max={3_000_000} step={1}
          value={totalWords} onChange={e => setTotalWords(e.target.value)} required /></label>
        <label>建议每章字数<input type="number" min={500} max={5_000} step={1}
          value={targetWords} onChange={e => setTargetWords(e.target.value)} required /></label>
        <label>风格方向<select value={style} onChange={e => setStyle(e.target.value as SerialStyle)}>
          {Object.entries(serialStyles).map(([value, label]) => <option key={value} value={value}>{label}</option>)}
        </select></label>
        <label>启动方式<select value={pauseAfter} onChange={e => setPauseAfter(Number(e.target.value))}>
          <option value={1}>试写第一章（推荐）</option>
          <option value={-1}>仅生成规划</option>
          <option value={0}>连续写到目标</option>
        </select></label>
      </div>
      <p className="serial-subtle">全书按新增正文计数，含标点，排除章名和空白。每章目标随剩余字数调整，通常允许上下浮动 10%，收官章须补足总字数。</p>
      {planningStyle && <p className="serial-subtle">作品风格要求　{planningStyle}</p>}
      <label>补充创作要求（可选）
        <textarea value={instructions} maxLength={1_500} rows={3} onChange={e => setInstructions(e.target.value)}
          placeholder="例如：以第一人称叙述，前三卷保留雨夜失踪案的谜底，对话避免现代热词。" />
      </label>
      {promptPicker}
      <div className="serial-budget">
        <label>本轮累计调用上限<input type="number" min={1} max={50_000} step={1} value={budgetInput}
          onChange={e => setMaxCalls(e.target.value)} required aria-describedby="serial-budget-help" /></label>
        <div id="serial-budget-help">
          {estimate ? <>
            <b>计划 {n(estimate.chapters)} 章 · {n(estimate.volumes)} 卷 · {n(estimate.arcs)} 个副本</b>
            <p>本次预计 {n(estimatedNow)} 次，含重试余量的建议上限为 {n(suggestedBudget ?? 0)} 次。
              全书基础流程约 {n(estimate.fullCalls)} 次，篇幅调整、刷新记忆和重试会影响实际用量。</p>
            {callLimit(budgetInput) && Number(budgetInput) < estimatedNow &&
              <p className="studio-callout">当前额度可能在本次写完前用尽。届时自动暂停，可提高累计上限续写。</p>}
            {maxCalls !== null && <button className="text-button" type="button" onClick={() => setMaxCalls(null)}>采用建议上限</button>}
          </> : <p>目标为 1,000–3,000,000 字，建议每章 500–5,000 字，单轮最多 2,000 章。</p>}
        </div>
      </div>
      <details>
        <summary>按估算金额暂停（可选）</summary>
        <label>本轮估算金额暂停线
          <input type="number" min="0.000001" max="10000000" step="any" value={costLine}
            placeholder="留空仅限制调用次数" onChange={e => setCostLine(e.target.value)} />
        </label>
        <p className="serial-subtle">按模型设置中的输入和输出单价计算，金额单位随单价。每次调用前检查已记录用量，达到金额或缺少完整用量即暂停。可能超出一次请求的费用，硬预算请在供应商端设置。</p>
      </details>
      <div className="studio-actions">
        <button type="submit" className="button primary" disabled={skipBlocked || busy || locked || hasUnsavedDraft || !apiReady || !estimate || !callLimit(budgetInput)}>
          <Sparkles size={17} /> {pauseAfter === -1 ? "生成全书规划" : pauseAfter === 1 ? "生成规划并试写" : "开始连续写作"}
        </button>
        <span className="serial-subtle">必要创作资料会发送给当前模型。按章保存，关闭网页后也会继续。</span>
      </div>
    </form>}
    {plan && <div className="serial-materials">
      <div className="serial-materials-heading">
        <h3>创作资料</h3>
        <button className="button outline small" type="button" onClick={() => void copyPlan()}><Clipboard size={15} /> 复制规划</button>
      </div>
      {copyMessage && <p className="serial-subtle" role="status">{copyMessage}</p>}
      {manualCopy && <textarea aria-label="手动复制连载规划" readOnly value={manualCopy} rows={5}
        onFocus={event => event.currentTarget.select()} />}
      {currentArc && <div className="serial-arc-overview">
        <span className="serial-progress-label">近期副本 · {range(currentArc.start, currentArc.end)}</span>
        <h4>{currentArc.title}</h4>
        <p>{currentArc.goal}</p>
      </div>}
      <details>
        <summary>全书大纲与世界观</summary>
        <h4>{plan.title}</h4>
        <dl className="serial-mapping">
          <div><dt>故事简介</dt><dd>{plan.synopsis}</dd></div>
          <div><dt>世界观</dt><dd>{plan.world}</dd></div>
          <div><dt>主线冲突</dt><dd>{plan.main_conflict}</dd></div>
          <div><dt>计划结局</dt><dd>{plan.ending}</dd></div>
        </dl>
      </details>
      <details>
        <summary>写作风格</summary>
        <dl className="serial-mapping">
          <div><dt>叙事声音</dt><dd>{plan.style.voice}</dd></div>
          <div><dt>节奏</dt><dd>{plan.style.pacing}</dd></div>
          <div><dt>对白</dt><dd>{plan.style.dialogue}</dd></div>
          <div><dt>避免</dt><dd>{plan.style.avoid}</dd></div>
        </dl>
      </details>
      <details>
        <summary>主要人物 · {n(plan.characters.length)}</summary>
        <ul className="serial-list">{plan.characters.map((character, i) => <li key={`${character.name}-${i}`}>
          <b>{character.name} · {character.role}</b>
          <p>动机　{character.motivation}</p>
          <p>人物弧线　{character.arc}</p>
        </li>)}</ul>
      </details>
      <details>
        <summary>分卷规划 · {n(plan.volumes.length)}</summary>
        <ul className="serial-list">{plan.volumes.map(volume => <li key={volume.number}>
          <b>{volume.title}</b><small>{range(volume.start, volume.end)}</small><p>{volume.summary}</p>
        </li>)}</ul>
      </details>
      <details>
        <summary>副本与小情节</summary>
        {details?.arcs.length ? <label className="serial-arc-select">副本<select value={archiveArc}
          onChange={e => setArchiveArc(e.target.value)}>
          <option value="">近期副本</option>
          {arcs.filter(a => a.start !== currentArc?.start).map(a => <option key={a.start} value={a.start}>
            {range(a.start, a.end)} · {a.title}
          </option>)}
        </select></label> : null}
        {arcMore && arcs.length >= 12 && arcs[arcs.length - 1].start > (job?.result?.start_number ?? 1) &&
          <button type="button" className="text-button" disabled={arcBusy} onClick={() => void loadPastArcs()}>
            {arcBusy ? "正在读取…" : "加载更早的副本"}
          </button>}
        <Feedback error={arcError} />
        {selectedArc ? <>
          <h4>{selectedArc.title} · {range(selectedArc.start, selectedArc.end)}</h4>
          <dl className="serial-mapping">
            <div><dt>地点</dt><dd>{selectedArc.location}</dd></div>
            <div><dt>目标</dt><dd>{selectedArc.goal}</dd></div>
            <div><dt>阻碍</dt><dd>{selectedArc.obstacle}</dd></div>
            <div><dt>转折</dt><dd>{selectedArc.turn}</dd></div>
            <div><dt>收束</dt><dd>{selectedArc.outcome}</dd></div>
          </dl>
          <ul className="serial-list">{selectedArc.chapters.map(c => <li key={c.number}>
            <b>第 {c.number} 章 · {c.title}</b><p>{c.beat}</p><small>章末安排　{c.ending}</small>
          </li>)}</ul>
        </> : <p className="serial-subtle">写作阶段会根据最新剧情规划近期副本。</p>}
      </details>
      <details>
        <summary>自动伏笔 · {n(details?.threads.length ?? 0)}</summary>
        <p className="serial-subtle">这里记录模型的伏笔计划和推测进度。作者审核的记录在「伏笔台账」。</p>
        {details?.threads.length ? <ul className="serial-list">{details.threads.map(thread => <li key={thread.id}>
          <b>{thread.title}</b><span className="studio-badge">{threadStatus[thread.status]}</span>
          <p>第 {thread.plant} 章计划埋设　{thread.clue}</p>
          <p>第 {thread.due} 章计划回收　{thread.payoff}</p>
          {thread.quote && <blockquote>{thread.quote}{thread.last_number && <small>　· 第 {thread.last_number} 章</small>}</blockquote>}
        </li>)}</ul> : <p className="serial-subtle">暂无自动伏笔。</p>}
      </details>
      <details>
        <summary>章节记忆</summary>
        <p className="serial-subtle">机器提取的摘要、人物状态和伏笔原句供自动续写参考。正式采纳在「故事记忆」。</p>
        {!notes.length && <p className="serial-subtle">每完成一章，这里会记录正文中的关键信息。</p>}
        {notes.length > 0 && <ul className="serial-list">{notes.map(note => <li key={note.chapter_id}>
          <button className="text-button" onClick={() => onChapter(note.chapter_id)}>第 {note.number} 章 · {n(note.words)} 字</button>
          {note.stale && <span className="studio-badge stale">记忆待更新</span>}
          <p>{note.summary}</p>{note.milestone && <p><b>副本小结</b>　{note.milestone}</p>}
          {note.quote && <blockquote>{note.quote}</blockquote>}
          {note.states.map((state, index) => <div className="serial-note-state" key={`${state.name}-${index}`}>
            <b>{state.name}</b><p>{state.state}</p>{state.quote && <small>原句　{state.quote}</small>}
          </div>)}
          {note.events.map((event, index) => <p key={`${event.id}-${index}`}>
            {details?.threads.find(thread => thread.id === event.id)?.title || "伏笔"} · {threadStatus[event.status] || "有进展"}　{event.quote}
          </p>)}
        </li>)}</ul>}
        <Feedback error={olderError} />
        {hasOlder && notes.length >= 20 && <button type="button" className="button outline small"
          disabled={olderBusy} onClick={() => void loadOlder()}>{olderBusy ? "正在读取…" : "加载更早的记忆"}</button>}
      </details>
    </div>}
  </section>;
}
