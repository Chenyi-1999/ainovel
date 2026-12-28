import { hasOutline, outlineGuard, readOutline } from "./outlineEditor";
import { copyToClipboard } from "./copyText";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  BookOpen,
  ChevronDown,
  CircleHelp,
  Clipboard,
  Clock3,
  Download,
  FileText,
  LayoutDashboard,
  LogOut,
  Menu,
  MoreHorizontal,
  Plus,
  RefreshCw,
  Save,
  Search,
  Settings2,
  ShieldCheck,
  Sparkles,
  SquarePen,
  Trash2,
  X,
  Check,
  LoaderCircle,
  CircleAlert,
  BookMarked,
  Coins,
  ListChecks,
  UsersRound,
  WandSparkles,
} from "lucide-react";

import { matchingPrompts } from "./components/Studio/studioPolicy";
import PromptLibrary from "./components/Studio/PromptLibrary";
import SkillLibrary from "./components/Studio/SkillLibrary";
import MemoryStudio from "./components/Studio/MemoryStudio";
import ForeshadowStudio from "./components/Studio/ForeshadowStudio";
import RelationStudio from "./components/Studio/RelationStudio";
import { canLeaveStudio, Memory as StudioMemory, Prompt } from "./components/Studio/shared";
import { allowedWordRange, countNonWhitespaceCodePoints, writingCallLimit } from "./wordCount";
import { chapterSummary, filterChapterDirectory, matchesChapterRequest, type Chapter, type ChapterSummary } from "./chapterDirectory";
import { isActiveJob, isResumableSerial } from "./serialPolicy";
import ModelProvider from "./components/Studio/ModelProvider";
import SerialStudio from "./components/Studio/SerialStudio";

type Novel = {
  id: string;
  title?: string;
  premise?: string;
  genre?: string;
  style?: string;
  planned_chapters?: number;
  outline?: any;
  updated_at?: string;
};

type Job = {
  id: string;
  kind: string;
  status: string;
  chapter_id?: string;
  payload?: any;
  current?: number;
  count?: number;
  progress?: { current?: number; count?: number } | any;
  error?: string;
  result?: any;
  created_at?: string;
  updated_at?: string;
  cancel_requested?: boolean;
};
type Memory = StudioMemory;
type Page =
  | "manuscript"
  | "outline"
  | "serial"
  | "memory"
  | "prompts"
  | "skills"
  | "foreshadows"
  | "relations"
  | "tasks"
  | "settings"
  | "usage";

const api = async <T,>(path: string, init: RequestInit = {}): Promise<T> => {
  const res = await fetch(`/api${path}`, {
    credentials: "include",
    ...init,
    headers: {
      ...(init.body ? { "Content-Type": "application/json" } : {}),
      ...init.headers,
    },
  });
  if (!res.ok) {
    let detail = `${res.status} ${res.statusText}`;
    try {
      const j = await res.json();
      const value = j.detail || j.error;
      detail = `${res.status} ${typeof value === "string" ? value : value ? JSON.stringify(value) : res.statusText}`;
    } catch {}
    throw new Error(detail);
  }
  if (res.status === 204) return undefined as T;
  const type = res.headers.get("content-type") || "";
  return (type.includes("json") ? await res.json() : await res.blob()) as T;
};
const labelKind = (kind: string) =>
  ({
    outline: "生成大纲",
    write: "续写章节",
    rewrite: "选段改写",
    audit: "审稿检查",
    confirm: "提取记忆候选",
    serial: "长篇连载",
  })[kind] || kind;
const statusLabel = (status: string) =>
  ({
    pending: "排队中",
    running: "生成中",
    succeeded: "已完成",
    failed: "失败",
    cancelled: "已取消",
    paused: "已暂停",
    stopped: "已结束",
  })[status] || status;

// Redeem a desktop sign-in once even under React StrictMode. Remove the
// fragment before rendering; no ticket goes to local/session storage or logs.
let signIn: Promise<unknown> | undefined;
function initialSession() {
  const fragment = window.location.hash;
  if (fragment.startsWith("#launch=")) {
    history.replaceState(null, "", window.location.pathname + window.location.search);
    signIn = api("/login/launch", { method: "POST", body: fragment.slice(8),
      headers: { "Content-Type": "text/plain" } });
  }
  return signIn ?? api("/me");
}

function App() {
  const [authenticated, setAuthenticated] = useState<boolean | null>(null);
  const [password, setPassword] = useState("");
  const [loginBusy, setLoginBusy] = useState(false);
  const [novels, setNovels] = useState<Novel[]>([]);
  const [novel, setNovel] = useState<Novel | null>(null);
  const [chapters, setChapters] = useState<ChapterSummary[]>([]);
  const [chapter, setChapter] = useState<Chapter | null>(null);
  const [chapterSearch, setChapterSearch] = useState("");
  const [chapterPage, setChapterPage] = useState(0);
  const [chapterLoading, setChapterLoading] = useState(false);
  const [modelListLoading, setModelListLoading] = useState(false);
  const [jobs, setJobs] = useState<Job[]>([]);
  const [memories, setMemories] = useState<Memory[]>([]);
  const [page, setPageState] = useState<Page>("manuscript");
  const setPage = (next: Page) => { if (next === page || canLeaveStudio()) setPageState(next); };
  const [prompts, setPrompts] = useState<Prompt[]>([]);
  const [promptChoice, setPromptChoice] = useState<Record<string, string>>({});
  const refreshPrompts = useCallback(async () => { setPrompts(await api<Prompt[]>("/prompts")); }, []);
  const promptSelector = (kind: string) => <label className="studio-prompt-picker">提示词模板<select aria-label={`${labelKind(kind)}提示词模板`} value={promptChoice[kind] || ""} onChange={e => setPromptChoice(x => ({ ...x, [kind]: e.target.value }))}><option value="">使用默认提示词</option>{matchingPrompts(prompts, kind, novel?.id).map(p => <option key={p.id} value={p.id}>{p.name}</option>)}</select></label>;
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [busy, setBusy] = useState(false);
  const [mobileOpen, setMobileOpen] = useState(false);
  const [showNew, setShowNew] = useState(false);
  const [showExport, setShowExport] = useState(false);
  const [exportFrom, setExportFrom] = useState("");
  const [exportTo, setExportTo] = useState("");
  const [newPremise, setNewPremise] = useState("");
  const [newGenre, setNewGenre] = useState("");
  const [newStyle, setNewStyle] = useState("");
  const [editorTitle, setEditorTitle] = useState("");
  const [editorText, setEditorText] = useState("");
  const [instructions, setInstructions] = useState("");
  const [targetWords, setTargetWords] = useState("1800");
  const [chapterCount, setChapterCount] = useState("1");
  const [copyTitle, setCopyTitle] = useState(true);
  const [copyFallback, setCopyFallback] = useState("");
  const [selection, setSelection] = useState("");
  const [rewritePrompt, setRewritePrompt] = useState("");
  const [rewriteResult, setRewriteResult] = useState<string | null>(null);
  const [rewriteTarget, setRewriteTarget] = useState<{
    chapterId: string;
    revision?: number | string;
  } | null>(null);
  const [outlinePrompt, setOutlinePrompt] = useState("");
  const [outlineDraft, setOutlineDraft] = useState("");
  const [settings, setSettings] = useState<any>({});
  const [usage, setUsage] = useState<any>(null);
  const [models, setModels] = useState<string[]>([]);
  const [modelSource, setModelSource] = useState("provider");
  const [versions, setVersions] = useState<any[]>([]);
  const [showVersions, setShowVersions] = useState(false);
  const textarea = useRef<HTMLTextAreaElement>(null);
  const saveTimer = useRef<number | undefined>(undefined);
  const jobSubmitting = useRef(false);
  const dirtyRef = useRef(false);
  const outlineDirtyRef = useRef(false);
  const novelIdRef = useRef<string>();
  const chapterIdRef = useRef<string>();
  const chapterRef = useRef<Chapter | null>(null);
  const chapterRequest = useRef(0);
  const chapterFetch = useRef<AbortController>();
  const chapterPending = useRef(false);
  const bookRevision = useRef(0);
  const bookRequest = useRef(0);
  const jobRevision = useRef(0);
  const lastSyncedProgress = useRef("");

  const refreshNovels = useCallback(async () => {
    const data: any = await api("/novels");
    setNovels(Array.isArray(data) ? data : data.novels || []);
  }, []);
  const displayChapter = useCallback((value: Chapter | null) => {
    chapterRef.current = value;
    chapterIdRef.current = value?.id;
    dirtyRef.current = false;
    setChapter(value);
    setEditorTitle(value ? value.title || `第${value.number}章` : "");
    setEditorText(value?.content || "");
  }, []);

  const loadChapter = useCallback(async (id: string, chapterId: string, refresh = false) => {
    if (novelIdRef.current !== id || (refresh && (chapterPending.current || dirtyRef.current))) return;
    chapterFetch.current?.abort();
    const controller = new AbortController();
    chapterFetch.current = controller;
    const request = ++chapterRequest.current;
    if (!refresh) {
      chapterPending.current = true;
      setChapterLoading(true);
      setCopyFallback("");
      setError("");
    }
    try {
      const body = await api<Chapter>(`/chapters/${chapterId}`, { signal: controller.signal });
      if (controller.signal.aborted || !matchesChapterRequest(
        body, id, chapterId, { novelId: novelIdRef.current, request: chapterRequest.current }, request,
      ) || (refresh && dirtyRef.current)) return;
      const selected = chapterRef.current;
      if (refresh && (selected?.id !== chapterId || (selected.revision ?? 0) > (body.revision ?? 0))) return;
      displayChapter(body);
    } catch (e) {
      if (!controller.signal.aborted && !refresh && chapterRequest.current === request && novelIdRef.current === id) {
        setError(e instanceof Error ? e.message : "读取正文失败，请重新选择章节。");
      }
    } finally {
      if (chapterRequest.current === request && !refresh) {
        chapterPending.current = false;
        setChapterLoading(false);
      }
    }
  }, [displayChapter]);

  const refreshBookInfo = useCallback(async (id: string, signal?: AbortSignal) => {
    const request = ++bookRequest.current;
    const revision = bookRevision.current;
    const [n, directory, memory] = await Promise.all([
      api<Novel>(`/novels/${id}`, { signal }),
      api<ChapterSummary[]>(`/novels/${id}/chapters?summary=true`, { signal }),
      api<Memory[]>(`/novels/${id}/memories`, { signal }),
    ]);
    if (signal?.aborted || novelIdRef.current !== id || bookRequest.current !== request || revision !== bookRevision.current || n.id !== id) return false;
    setNovel(n);
    setNovels(books => books.map(book => book.id === n.id ? n : book));
    if (!outlineDirtyRef.current) setOutlineDraft(n.outline ? JSON.stringify(n.outline, null, 2) : "");
    setChapters(directory);
    setMemories(memory);
    const selected = chapterRef.current;
    const current = directory.find(row => row.id === selected?.id);
    if (selected && current && (current.revision !== selected.revision || current.status !== selected.status ||
        current.memory_dirty !== selected.memory_dirty || current.title !== selected.title)) {
      void loadChapter(id, selected.id, true);
    }
    return true;
  }, [loadChapter]);

  const updateJob = (job: Job) => {
    ++jobRevision.current;
    setJobs(previous => [job, ...previous.filter(row => row.id !== job.id)]);
  };

  const refreshStoryData = async (id: string) => {
    const revision = jobRevision.current;
    const [next] = await Promise.all([
      api<Job[]>(`/novels/${id}/jobs`),
      refreshBookInfo(id),
    ]);
    if (novelIdRef.current === id && revision === jobRevision.current) setJobs(next);
  };

  useEffect(() => {
    initialSession()
      .then(async () => {
        setAuthenticated(true);
        await refreshNovels();
      })
      .catch(() => {
        if (signIn) setError("快捷登录已失效，请重新打开桌面上的纸间。");
        setAuthenticated(false);
      })
      .finally(() => { signIn = undefined; });
  }, [refreshNovels]);
  const refreshSettings = useCallback(async () => {
    setSettings(await api("/settings"));
  }, []);
  useEffect(() => {
    if (!authenticated) return;
    refreshPrompts().catch((e) => setError(e.message));
    refreshSettings().catch((e) => setError(e.message));
  }, [authenticated, refreshPrompts, refreshSettings]);
  useEffect(() => {
    if (page === "settings" && authenticated) refreshSettings().catch(e => setError(e.message));
  }, [page, authenticated, refreshSettings]);
  useEffect(() => {
    if (!novel) return;
    const id = novel.id;
    const controller = new AbortController();
    let timer: number;
    let initial = true;

    async function poll() {
      const revision = jobRevision.current;
      try {
        const next = await api<Job[]>(`/novels/${id}/jobs`, { signal: controller.signal });
        if (controller.signal.aborted || novelIdRef.current !== id || revision !== jobRevision.current) return;
        setJobs(next);
        const progress = next.filter(j => j.kind === "write" || j.kind === "outline" || j.kind === "serial" ||
          (j.kind === "confirm" && j.result?.applied)).map(j => [
            j.id, j.current ?? 0, j.status === "succeeded", !!j.result?.plan_ready,
          ].join(":")).sort().join("|");
        if (initial || progress !== lastSyncedProgress.current) {
          const updated = await refreshBookInfo(id, controller.signal);
          if (updated) {
            lastSyncedProgress.current = progress;
            initial = false;
          }
        }
      } catch (e) {
        if (initial && !controller.signal.aborted && novelIdRef.current === id) {
          setError(e instanceof Error ? e.message : "读取作品失败。");
        }
      } finally {
        if (!controller.signal.aborted) timer = window.setTimeout(poll, 2500);
      }
    }

    void poll();
    return () => {
      controller.abort();
      window.clearTimeout(timer);
    };
  }, [novel?.id, refreshBookInfo]);
  useEffect(() => {
    setVersions([]);
    setShowVersions(false);
    setRewriteResult(null);
    setRewriteTarget(null);
    setSelection("");
    setRewritePrompt("");
    setCopyFallback("");
  }, [chapter?.id]);
  useEffect(() => {
    if (novel && page === "usage")
      api<any>(`/novels/${novel.id}/usage`)
        .then(result => { if (novelIdRef.current === novel.id) setUsage(result); })
        .catch(e => { if (novelIdRef.current === novel.id) setError(e.message); });
  }, [novel?.id, page]);
  useEffect(
    () => () => {
      if (saveTimer.current) window.clearTimeout(saveTimer.current);
    },
    [],
  );
  const activeJobs = jobs.filter(j => isActiveJob(j.status));
  const editingLocked = activeJobs.length > 0;
  const resumableRun = jobs.find(job => job.kind === "serial" && isResumableSerial(job.status));
  const outlineBlock = outlineGuard(!!resumableRun?.result?.plan_ready, outlineDirtyRef.current);
  const hasExistingOutline = hasOutline(novel?.outline);
  const allowOutlineGeneration = () => {
    if (outlineBlock) {
      setError(outlineBlock);
      return false;
    }
    return !hasExistingOutline || confirm("生成成功后会替换现在的大纲。请先保留需要的内容，确认重新生成吗？");
  };
  const allowManualAppend = () => !resumableRun ||
    confirm("另行新增章节后，当前长篇将无法直接续跑。要接着自动写，请取消并在「长篇连载」中继续。仍要单独新增章节吗？");
  const editorLocked = editingLocked || chapterLoading || busy;
  const filteredChapters = useMemo(() => filterChapterDirectory(chapters, chapterSearch), [chapters, chapterSearch]);
  const pageSize = 60;
  const directoryPages = Math.ceil(filteredChapters.length / pageSize);
  const directoryPage = Math.min(chapterPage, Math.max(0, directoryPages - 1));
  const visibleChapters = filteredChapters.slice(directoryPage * pageSize, (directoryPage + 1) * pageSize);
  const dirty = !!chapter &&
    (editorText !== chapter.content || editorTitle !== (chapter.title || `第${chapter.number}章`));
  dirtyRef.current = dirty;
  useEffect(() => {
    const protectDraft = (event: BeforeUnloadEvent) => {
      if (!dirtyRef.current && !outlineDirtyRef.current) return;
      event.preventDefault();
      event.returnValue = "";
    };
    window.addEventListener("beforeunload", protectDraft);
    return () => window.removeEventListener("beforeunload", protectDraft);
  }, []);
  const outlineText = useMemo(
    () => JSON.stringify(novel?.outline || {}, null, 2),
    [novel?.outline],
  );
  const rawOutline = outlineDirtyRef.current ? outlineDraft : outlineText;
  const { outline: outlineObject, error: outlineError } = useMemo(
    () => readOutline(rawOutline),
    [rawOutline],
  );
  const editOutline = (value: string) => {
    outlineDirtyRef.current = true;
    setOutlineDraft(value);
  };
  const updateOutlineField = (key: string, value: string) =>
    editOutline(JSON.stringify({ ...outlineObject, [key]: value }, null, 2));

  const login = async (e: React.FormEvent) => {
    e.preventDefault();
    setLoginBusy(true);
    setError("");
    try {
      await api("/login", {
        method: "POST",
        body: JSON.stringify({ password }),
      });
      setAuthenticated(true);
      setPassword("");
      await refreshNovels();
    } catch (e: any) {
      setError(e.message);
    } finally {
      setLoginBusy(false);
    }
  };
  const selectBook = (value: Novel | null) => {
    chapterFetch.current?.abort();
    ++chapterRequest.current;
    ++bookRequest.current;
    ++bookRevision.current;
    ++jobRevision.current;
    chapterPending.current = false;
    outlineDirtyRef.current = false;
    lastSyncedProgress.current = "";
    novelIdRef.current = value?.id;
    displayChapter(null);
    setChapterLoading(false);
    setChapterSearch("");
    setChapterPage(0);
    setOutlineDraft("");
    setOutlinePrompt("");
    setError("");
    setNotice("");
    setCopyFallback("");
    setShowExport(false);
    setExportFrom("");
    setExportTo("");
    setInstructions("");
    setJobs([]);
    setChapters([]);
    setMemories([]);
    setUsage(null);
    setNovel(value);
  };
  const logout = async () => {
    if (busy || !canLeaveStudio()) return;
    if ((dirty || outlineDirtyRef.current) && !confirm("当前作品有未保存的修改。仍要退出吗？")) return;
    try {
      await api("/logout", { method: "POST" });
    } catch {}
    setAuthenticated(false);
    selectBook(null);
    setNovels([]);
    setSettings({});
    setModels([]);
    setPassword("");
  };
  const openNovel = async (n: Novel) => {
    if (!canLeaveStudio()) return;
    if (busy) return;
    if (n.id === novel?.id) {
      setPageState("manuscript");
      setMobileOpen(false);
      return;
    }
    if (
      (dirty || outlineDirtyRef.current) &&
      !confirm("当前作品有未保存的修改，切换作品会放弃这些修改。仍要切换吗？")
    )
      return;
    selectBook(n);
    setPageState("manuscript");
    setMobileOpen(false);
  };
  const createNovel = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!canLeaveStudio()) return;
    if (!newPremise.trim()) return;
    if ((dirty || outlineDirtyRef.current) && !confirm("当前作品有未保存的修改。仍要新建并切换作品吗？")) return;
    const submitter = (e.nativeEvent as SubmitEvent).submitter;
    const openOutline = (submitter as HTMLButtonElement | null)?.value === "outline";
    setBusy(true);
    setError("");
    try {
      const n = await api<Novel>("/novels", {
        method: "POST",
        body: JSON.stringify({
          premise: newPremise,
          genre: newGenre || undefined,
          style: newStyle || undefined,
        }),
      });
      await refreshNovels();
      selectBook(n);
      setShowNew(false);
      setNewPremise("");
      setNewGenre("");
      setNewStyle("");
      setPageState(openOutline ? "outline" : "serial");
    } catch (e: any) {
      setError(e.message);
    } finally {
      setBusy(false);
    }
  };
  const newBlankChapter = async () => {
    if (!novel || editorLocked || busy || !allowManualAppend()) return;
    setBusy(true);
    setError("");
    try {
      if (dirty && chapter) {
        const saved = await api<Chapter>(`/chapters/${chapter.id}`, {
          method: "PATCH",
          body: JSON.stringify({
            title: editorTitle,
            content: editorText,
            revision: chapter.revision,
          }),
        });
        ++bookRevision.current;
        setChapters(rows => rows.map(c => c.id === saved.id ? chapterSummary(saved) : c));
        if (chapterIdRef.current === saved.id) displayChapter(saved);
      }
      const created = await api<Chapter>(`/novels/${novel.id}/chapters`, {
        method: "POST",
        body: JSON.stringify({ content: "" }),
      });
      ++bookRevision.current;
      setChapters(rows => [...rows, chapterSummary(created)]);
      setChapterSearch("");
      setChapterPage(Math.floor(chapters.length / pageSize));
      displayChapter(created);
      setNotice("已新建空白章节，可以粘贴或输入正文。");
    } catch (e: any) {
      setError(e.message);
    } finally {
      setBusy(false);
    }
  };
  const createJob = async (kind: string, extra: any = {}) => {
    if (!novel || busy || chapterLoading || jobSubmitting.current) return;
    if (activeJobs.length) {
      setError("当前已有生成任务，请等待完成或先停止任务。");
      return;
    }
    if (kind === "outline" && !allowOutlineGeneration()) return;
    if (kind === "write" && !allowManualAppend()) return;
    jobSubmitting.current = true;
    setBusy(true);
    setError("");
    try {
      if (dirty && chapter) {
        const updated = await api<Chapter>(`/chapters/${chapter.id}`, {
          method: "PATCH",
          body: JSON.stringify({
            title: editorTitle,
            content: editorText,
            revision: chapter.revision,
          }),
        });
        ++bookRevision.current;
        if (chapterIdRef.current === updated.id) displayChapter(updated);
        setChapters(rows => rows.map(c => c.id === updated.id ? chapterSummary(updated) : c));
      }
      const job = await api<Job>(`/novels/${novel.id}/jobs`, {
        method: "POST",
        body: JSON.stringify({ kind, ...(matchingPrompts(prompts, kind, novel.id).some(p => p.id === promptChoice[kind]) ? { prompt_template_id: promptChoice[kind] } : {}), ...extra, idempotency_key: `${Date.now()}-${Math.random().toString(36).slice(2)}` }),
      });
      updateJob(job);
      setPage("tasks");
      setNotice(`${labelKind(kind)}任务已加入队列。${kind === "confirm" ? "完成后请到故事记忆审核候选，采纳后才会定稿。" : ""}`);
    } catch (e: any) {
      setError(e.message);
    } finally {
      jobSubmitting.current = false;
      setBusy(false);
    }
  };
  const saveChapter = async () => {
    if (!chapter || editorLocked || busy) return;
    const targetId = chapter.id;
    setBusy(true);
    setError("");
    try {
      const updated = await api<Chapter>(`/chapters/${targetId}`, {
        method: "PATCH",
        body: JSON.stringify({
          title: editorTitle,
          content: editorText,
          revision: chapter.revision,
        }),
      });
      ++bookRevision.current;
      if (chapterIdRef.current === updated.id) displayChapter(updated);
      setChapters(rows => rows.map(c => c.id === updated.id ? chapterSummary(updated) : c));
      setNotice("章节已保存。");
    } catch (e: any) {
      setError(e.message);
    } finally {
      setBusy(false);
    }
  };
  const scheduleSave = () => {
    if (saveTimer.current) window.clearTimeout(saveTimer.current);
  };
  const saveOutline = async () => {
    if (!novel || busy) return;
    const id = novel.id;
    setBusy(true);
    try {
      if (outlineError) throw new Error(outlineError);
      const outline = outlineObject;
      const n = await api<Novel>(`/novels/${id}`, {
        method: "PATCH",
        body: JSON.stringify({ outline, title: outline.title || novel.title }),
      });
      if (novelIdRef.current === id) {
        ++bookRevision.current;
        outlineDirtyRef.current = false;
        setNovel(n);
        setOutlineDraft(JSON.stringify(n.outline || {}, null, 2));
        setNotice("大纲已保存。");
      }
      await refreshNovels();
    } catch (e: any) {
      setError(
        e instanceof SyntaxError
          ? "完整大纲数据格式有误，请检查后保存。"
          : e.message,
      );
    } finally {
      setBusy(false);
    }
  };
  const selectChapter = (chapterId: string, fromSerial = false) => {
    if (busy || !novelIdRef.current || !canLeaveStudio()) return;
    if (dirty && chapterId !== chapterIdRef.current && !confirm("当前章节有未保存的修改，切换章节会放弃这些修改。仍要切换吗？")) return;
    if (fromSerial) {
      setChapterSearch("");
      const index = chapters.findIndex(row => row.id === chapterId);
      if (index !== -1) setChapterPage(Math.floor(index / pageSize));
    }
    setPageState("manuscript");
    if (chapterId === chapterIdRef.current && !chapterPending.current) return;
    void loadChapter(novelIdRef.current, chapterId);
  };
  const chapterCopyText = () => {
    const heading = chapter
      ? `第${chapter.number}章${editorTitle ? ` ${editorTitle}` : ""}`
      : editorTitle;
    return `${copyTitle && heading ? heading + "\n\n" : ""}${editorText}`;
  };
  const showManualCopy = (text = chapterCopyText()) => {
    setCopyFallback(text);
    setNotice("已打开手动复制框，请按 Ctrl+C（Mac 为 ⌘C）复制已选中的全文。");
    window.requestAnimationFrame(() => {
      const field = document.getElementById("copy-fallback-text");
      field?.scrollIntoView({ block: "center", behavior: "smooth" });
      field?.focus({ preventScroll: true });
    });
  };
  const copyText = async () => {
    const text = chapterCopyText();
    const request = chapterRequest.current;
    const copied = await copyToClipboard(text, () => chapterRequest.current === request);
    if (chapterRequest.current !== request) return;
    if (copied) {
      setCopyFallback("");
      setNotice("正文已复制，可以粘贴到发布平台。");
    } else {
      showManualCopy(text);
      setNotice("浏览器未允许自动复制，请从下方框中手动复制。");
    }
  };
  const loadVersions = async () => {
    if (!chapter) return;
    const targetId = chapter.id;
    try {
      const data: any = await api(`/chapters/${targetId}/versions`);
      if (chapterIdRef.current !== targetId) return;
      setVersions(Array.isArray(data) ? data : data.versions || []);
      setShowVersions((v) => !v);
    } catch (e: any) {
      if (chapterIdRef.current === targetId) setError(e.message);
    }
  };
  const exportNovel = async (format: "txt" | "md") => {
    if (!novel) return;
    try {
      const params = new URLSearchParams({ format });
      if (exportFrom) params.set("from_chapter", exportFrom);
      if (exportTo) params.set("to_chapter", exportTo);
      const blob = await api<Blob>(`/novels/${novel.id}/export?${params}`);
      const url = URL.createObjectURL(blob);
      const a = document.createElement("a");
      a.href = url;
      a.download = `${novel.title || "小说"}${exportFrom || exportTo ? `-${exportFrom || 1}-${exportTo || chapters.length}` : ""}.${format}`;
      a.click();
      URL.revokeObjectURL(url);
      setShowExport(false);
    } catch (e: any) {
      setError(e.message);
    }
  };
  const selectedText = () => {
    const el = textarea.current;
    if (!el) return;
    const value = el.value.slice(el.selectionStart, el.selectionEnd);
    setSelection(value);
    setRewriteResult(null);
  };
  const jobAction = async (id: string, action: string) => {
    const book = novelIdRef.current;
    if (action === "retry") {
      const kind = jobs.find(item => item.id === id)?.kind;
      if (kind === "outline" && !allowOutlineGeneration()) return;
      if (kind === "write" && !allowManualAppend()) return;
    }
    try {
      const j = await api<Job>(`/jobs/${id}/${action}`, { method: "POST" });
      if (novelIdRef.current === book) updateJob(j);
    } catch (e: any) {
      setError(e.message);
    }
  };
  const applyRewrite = async () => {
    if (!chapter || rewriteResult === null || !rewriteTarget) return;
    if (dirty) {
      setError("请先保存当前章节，再应用改写稿。");
      return;
    }
    if (
      rewriteTarget.chapterId !== chapter.id ||
      (rewriteTarget.revision !== undefined &&
        rewriteTarget.revision !== chapter.revision)
    ) {
      setError("这份改写基于较早版本或其他章节，请重新生成后再应用。");
      return;
    }
    dirtyRef.current = true;
    setEditorText(rewriteResult);
    setRewriteResult(null);
    setNotice("改写稿已放入编辑器，保存后生效。");
  };
  const applyJobResult = (job: Job) => {
    if (job.kind === "rewrite" && job.result?.content) {
      const target =
        job.chapter_id || job.payload?.chapter_id || job.result.chapter_id;
      if (!chapter || (target && target !== chapter.id)) {
        setError("请先打开生成改写时对应的章节，再查看这份改写稿。");
        return;
      }
      if (dirty) {
        setError("请先保存当前章节，再查看改写稿。");
        return;
      }
      if (
        job.result.expected_revision !== undefined &&
        job.result.expected_revision !== chapter.revision
      ) {
        setError("当前章节已有更新，这份改写已过期。请重新生成。");
        return;
      }
      setRewriteTarget({
        chapterId: chapter.id,
        revision: job.result.expected_revision,
      });
      setRewriteResult(job.result.content);
      setSelection("");
      setPage("manuscript");
    } else if (job.kind === "outline" && job.result) {
      if (outlineBlock) {
        setError(outlineBlock);
        return;
      }
      if (JSON.stringify(job.result) !== JSON.stringify(novel?.outline)) {
        editOutline(JSON.stringify(job.result, null, 2));
        setNotice("正在查看历史大纲。保存修改可替换当前大纲，撤销可返回当前版本。");
      }
      setPage("outline");
    }
  };
  const refreshModels = async () => {
    setModelListLoading(true);
    setError("");
    try {
      const result = await api<{ models: string[]; source: string }>("/models");
      setModels(result.models);
      setModelSource(result.source);
    } catch (e) {
      setError(e instanceof Error ? e.message : "读取可用模型失败，请到供应商控制台确认模型名称。");
    } finally {
      setModelListLoading(false);
    }
  };
  const updatedProvider = async () => {
    setModels([]);
    setModelSource("provider");
    await refreshSettings();
  };
  const saveSettings = async () => {
    const { base_url, has_api_key, transport, ...modelSettings } = settings;
    const cap = modelSettings.output_token_cap;
    if (cap && (!Number.isInteger(cap) || cap < 256 || cap > 18000)) {
      setError("单次输出上限可留空，或填写 256 至 18,000 之间的整数。");
      return;
    }
    setBusy(true);
    try {
      const next = await api("/settings", {
        method: "PATCH",
        body: JSON.stringify(modelSettings),
      });
      setSettings(next);
      setNotice("模型设置已保存。");
    } catch (e: any) {
      setError(e.message);
    } finally {
      setBusy(false);
    }
  };

  if (authenticated === null)
    return (
      <div className="loading-screen">
        <span className="brand-mark">
          <BookOpen />
        </span>
        <p>正在打开你的书桌…</p>
      </div>
    );
  if (!authenticated)
    return (
      <main className="login-page">
        <div className="login-card">
          <div className="brand-lockup">
            <span className="brand-mark">
              <BookOpen />
            </span>
            <div>
              <b>纸间</b>
              <small>小说工作台</small>
            </div>
          </div>
          <div className="login-art">
            <div className="art-line">
              留住灵感，
              <br />
              <em>写成故事。</em>
            </div>
            <div className="leaf-mark">✳</div>
          </div>
          <h1>欢迎回来</h1>
          <p className="muted">输入工作台密码，继续你的创作。</p>
          <form onSubmit={login}>
            <label htmlFor="password">访问密码</label>
            <input
              autoComplete="current-password"
              id="password"
              type="password"
              value={password}
              onChange={(e) => setPassword(e.target.value)}
              required
            />
            <button className="button primary wide" disabled={loginBusy}>
              {loginBusy ? (
                <LoaderCircle className="spin" />
              ) : (
                <ShieldCheck size={17} />
              )}
              进入工作台
            </button>
            {error && <div className="error-line">{error}</div>}
          </form>
          <p className="privacy-note">
            <ShieldCheck size={14} />
            作品保存在你的私人工作区
          </p>
        </div>
      </main>
    );

  const navItem = (key: Page, label: string, Icon: any, count?: number) => (
    <button
      className={`nav-item ${page === key ? "selected" : ""}`}
      key={key}
      onClick={() => {
        setPage(key);
        setMobileOpen(false);
      }}
    >
      <Icon size={17} />
      <span>{label}</span>
      {count ? <i className="nav-count">{count}</i> : null}
    </button>
  );
  const currentWritingLimit = writingCallLimit(Number(targetWords) || 1800, Number(chapterCount) || 1);
  return (
    <div className="app-shell">
      {mobileOpen && (
        <button
          className="scrim"
          aria-label="关闭导航"
          onClick={() => setMobileOpen(false)}
        />
      )}
      <aside className={`sidebar ${mobileOpen ? "open" : ""}`}>
        <div className="brand-lockup">
          <span className="brand-mark">
            <BookOpen size={19} />
          </span>
          <div>
            <b>纸间</b>
            <small>小说工作台</small>
          </div>
          <button
            className="icon-button sidebar-close"
            aria-label="关闭导航"
            onClick={() => setMobileOpen(false)}
          >
            <X size={18} />
          </button>
        </div>
        <button
          className="new-book"
          onClick={() => {
            setShowNew(true);
            setMobileOpen(false);
          }}
        >
          <Plus size={17} />
          新建小说
        </button>
        <div className="side-heading">
          <span>我的书架</span>
          <button
            className="icon-button tiny"
            aria-label="新建小说"
            onClick={() => setShowNew(true)}
          >
            <Plus size={16} />
          </button>
        </div>
        <div className="book-list">
          {novels.length ? (
            novels.map((n) => (
              <button
                key={n.id}
                className={`book-item ${novel?.id === n.id ? "active" : ""}`}
                onClick={() => openNovel(n)}
              >
                <BookMarked size={16} />
                <span>
                  {n.title || n.premise?.slice(0, 18) || "未命名小说"}
                </span>
                {novel?.id === n.id && <span className="book-dot" />}
              </button>
            ))
          ) : (
            <div className="empty-shelf">
              你的书架还是空的。
              <br />
              从几句话开始吧。
            </div>
          )}
        </div>
        <div className="side-heading workspace-heading">
          <span>工作区</span>
        </div>
        <nav className="nav-list">
          {navItem("manuscript", "正文编辑", SquarePen)}
          {navItem("serial", "长篇连载", BookOpen)}
          {navItem("outline", "故事大纲", LayoutDashboard)}
          {navItem("tasks", "生成任务", ListChecks, activeJobs.length)}
        </nav>
        <div className="side-heading"><span>创作资产</span></div>
        <nav className="nav-list">
          {navItem("prompts", "提示词库", FileText)}
          {navItem("skills", "Skill 工作流", WandSparkles)}
        </nav>
        <div className="side-heading"><span>故事资料</span></div>
        <nav className="nav-list">
          {navItem("memory", "故事记忆", BookMarked)}
          {navItem("foreshadows", "伏笔台账", ListChecks)}
          {navItem("relations", "关系图谱", UsersRound)}
        </nav>
        <div className="side-bottom">
          <div className="usage-mini">
            <div className="usage-mini-icon">
              <Coins size={16} />
            </div>
            <div>
              <b>创作统计</b>
              <small>
                {novels.length} 部作品 · {chapters.length} 个章节
              </small>
            </div>
          </div>
          <nav className="nav-list">
            {navItem("settings", "模型设置", Settings2)}
            {navItem("usage", "用量记录", Clock3)}
          </nav>
          <button className="profile-row" onClick={logout}>
            <span className="avatar">作</span>
            <span className="profile-copy">
              <b>我的工作区</b>
              <small>安全退出</small>
            </span>
            <LogOut size={16} />
          </button>
        </div>
      </aside>
      <main className="main-area">
        <header className="topbar">
          <div className="top-left">
            <button
              className="icon-button mobile-menu"
              aria-label="打开导航"
              onClick={() => setMobileOpen(true)}
            >
              <Menu size={20} />
            </button>
            <span className="breadcrumb">我的书架</span>
            <span className="crumb-slash" aria-hidden="true">
              /
            </span>
            <b>{novel?.title || "创作空间"}</b>
          </div>
          <div className="top-right">
            <span className="autosave">
              <span className="live-dot" />
              {dirty || outlineDirtyRef.current ? "有未保存更改" : "已同步"}
            </span>
            <button
              className="icon-button"
              title="帮助"
              aria-label="帮助"
              onClick={() =>
                setNotice(
                  "先创建小说，再生成大纲与章节。修改正文后点击保存；提取记忆候选后，须在故事记忆审核采纳才会定稿。复制和导出可用于发布。",
                )
              }
            >
              <CircleHelp size={18} />
            </button>
            <span className="avatar small-avatar">作</span>
          </div>
        </header>
        <div className="page-scroll">
          <div className="content-wrap">
            {copyFallback && (
              <div className="copy-fallback">
                <label htmlFor="copy-fallback-text">手动复制正文</label>
                <p>点选下方文本框后，按 Ctrl+C（Mac 为 ⌘C）复制全文。</p>
                <textarea
                  id="copy-fallback-text"
                  readOnly
                  value={copyFallback}
                  onFocus={(e) => e.currentTarget.select()}
                />
                <button
                  className="button outline small"
                  onClick={() => setCopyFallback("")}
                >
                  关闭
                </button>
              </div>
            )}
            {error && (
              <div className="alert error-alert">
                <CircleAlert size={17} />
                <span>{error}</span>
                <button onClick={() => setError("")} aria-label="关闭错误">
                  <X size={16} />
                </button>
              </div>
            )}
            {notice && (
              <div className="alert success-alert">
                <Check size={16} />
                <span>{notice}</span>
                <button onClick={() => setNotice("")} aria-label="关闭提示">
                  <X size={16} />
                </button>
              </div>
            )}
            {page === "settings" && (
              <section className="section-card settings-page">
                <div className="section-intro">
                  <div className="section-icon">
                    <Settings2 size={20} />
                  </div>
                  <div>
                    <h2>模型设置</h2>
                    <p>
                      配置模型服务和不同创作环节使用的模型。密钥仅由服务端保管。
                    </p>
                  </div>
                </div>
                <ModelProvider api={api} locked={editingLocked} onConfigured={updatedProvider} />
                <div className="model-settings-header">
                  <h3>按创作环节选择模型</h3>
                  <button className="button outline small" type="button"
                    onClick={() => void refreshModels()} disabled={modelListLoading || !settings.has_api_key}>
                    <RefreshCw size={14} /> {modelListLoading ? "正在读取…" : "读取模型目录"}
                  </button>
                </div>
                <div className="settings-grid">
                  {[
                    ["outline_model", "大纲模型"],
                    ["writing_model", "正文模型"],
                    ["review_model", "审稿模型"],
                    ["memory_model", "记忆模型"],
                  ].map(([key, label]) => (
                    <div key={key}>
                      <label htmlFor={key}>{label}</label>
                      <input
                        list="models"
                        id={key}
                        value={settings[key] || ""}
                        onChange={(e) =>
                          setSettings({ ...settings, [key]: e.target.value })
                        }
                        placeholder="输入模型名称"
                      />
                    </div>
                  ))}
                </div>
                <datalist id="models">
                  {models.map((m) => (
                    <option key={m} value={m} />
                  ))}
                </datalist>
                <div className="settings-grid">
                  {settings.transport !== "claude_cli" && <div>
                    <label htmlFor="output-cap">单次输出上限（可选，tokens）</label>
                    <input id="output-cap" type="number" min="256" max="18000" step="1"
                      value={settings.output_token_cap || ""} placeholder="默认由各环节分配"
                      onChange={e => setSettings({ ...settings, output_token_cap: Number(e.target.value) })} />
                    <p className="serial-subtle">接口限制输出时按供应商规格填写。过低可能截断规划，与正文字数目标分开设置。</p>
                  </div>}
                  <div>
                    <label htmlFor="temperature">
                      {settings.transport === "claude_cli"
                        ? "创作温度（客户端通道不适用）"
                        : "创作温度"}
                    </label>
                    <input
                      id="temperature"
                      disabled={settings.transport === "claude_cli"}
                      type="number"
                      min="0"
                      max="2"
                      step="0.1"
                      value={settings.temperature ?? 0.8}
                      onChange={(e) =>
                        setSettings({
                          ...settings,
                          temperature: Number(e.target.value),
                        })
                      }
                    />
                  </div>
                  <div>
                    <label htmlFor="price-in">输入价格 / 百万 tokens</label>
                    <input
                      id="price-in"
                      type="number"
                      min="0"
                      step="0.01"
                      value={settings.input_price_per_million ?? ""}
                      onChange={(e) =>
                        setSettings({
                          ...settings,
                          input_price_per_million: Number(e.target.value),
                        })
                      }
                    />
                  </div>
                  <div>
                    <label htmlFor="price-out">输出价格 / 百万 tokens</label>
                    <input
                      id="price-out"
                      type="number"
                      min="0"
                      step="0.01"
                      value={settings.output_price_per_million ?? ""}
                      onChange={(e) =>
                        setSettings({
                          ...settings,
                          output_price_per_million: Number(e.target.value),
                        })
                      }
                    />
                  </div>
                </div>
                <p className="serial-subtle">四个环节共用一组估算单价。若模型计价不同，请按更高单价预留额度。费用以供应商账单为准。</p>
                <div className="save-settings">
                  <span>
                    {settings.transport === "claude_cli"
                      ? "当前通过真实 Claude Code 客户端调用。候选名称来自配置，实际可用模型以平台列表为准。"
                      : modelSource === "catalog"
                        ? "当前使用直接 API 调用。目录中的模型不代表已开通，请填写账号已开通的 Model ID 或 Endpoint ID。"
                        : "当前使用直接 API 调用。模型名称可以根据服务商控制台填写。"}
                  </span>
                  <button
                    className="button primary"
                    onClick={saveSettings}
                    disabled={busy || !settings.writing_model || editingLocked}
                  >
                    <Save size={16} />
                    保存设置
                  </button>
                </div>
              </section>
            )}
            {page === "settings" ? null : page === "prompts" ? (
              <PromptLibrary api={api} novelId={novel?.id} onChanged={() => refreshPrompts().catch(e => setError(e.message))} />
            ) : page === "skills" ? (
              <SkillLibrary api={api} outlineBlock={outlineBlock} novelId={novel?.id} chapters={chapters} chapterId={chapter?.id} prompts={prompts} busy={busy || activeJobs.length > 0} targetWords={targetWords} onTargetWordsChange={setTargetWords} onRun={createJob} />
            ) : !novel ? (
              <section className="welcome-panel">
                <div className="welcome-copy">
                  <span className="eyebrow">写作，从一句话开始</span>
                  <h1>
                    把脑海里的故事，
                    <br />
                    <em>慢慢写出来。</em>
                  </h1>
                  <p>
                    先说说你想写什么。纸间帮你搭起故事骨架，再陪你写完每一章。
                  </p>
                  <button
                    className="button primary"
                    onClick={() => setShowNew(true)}
                  >
                    <Sparkles size={17} />
                    开始一部新小说
                  </button>
                  {settings.has_api_key === false && <button type="button" className="button outline welcome-api" onClick={() => setPage("settings")}><Settings2 size={16} /> 配置模型 API</button>}
                  <div className="welcome-proof">
                    <span>
                      <Check size={14} />
                      大纲可随时修改
                    </span>
                    <span>
                      <Check size={14} />
                      章节自动保存
                    </span>
                    <span>
                      <Check size={14} />
                      一键复制发布
                    </span>
                  </div>
                </div>
                <div className="welcome-illustration">
                  <div className="paper-sheet">
                    <div className="paper-stamp">
                      STORY
                      <br />
                      NO. 01
                    </div>
                    <span className="paper-label">灵感碎片</span>
                    <div className="paper-script">
                      那天雨下得
                      <br />
                      很大，整个城
                      <br />
                      市都在等一个
                      <br />
                      <i>不会回来的人。</i>
                    </div>
                    <div className="paper-rule" />
                    <div className="paper-rule short" />
                    <div className="paper-foot">从这里，开始一个故事</div>
                  </div>
                  <div className="sprig">✳</div>
                </div>
              </section>
            ) : (
              <>
                <div className="novel-heading">
                  <div>
                    <div className="eyebrow">
                      {novel.genre || "我的作品"}{" "}
                      <span className="eyebrow-dot" aria-hidden="true">
                        ·
                      </span>{" "}
                      {chapters.length} 个章节
                    </div>
                    <h1>
                      {novel.title ||
                        novel.premise?.slice(0, 42) ||
                        "未命名小说"}
                    </h1>
                    <p>{novel.premise}</p>
                  </div>
                  <div className="heading-actions">
                    {page === "manuscript" && (
                      <>
                        <label className="generate-option">
                          每次{" "}
                          <select
                            aria-label="每次生成章节数"
                            value={chapterCount}
                            onChange={(e) => setChapterCount(e.target.value)}
                          >
                            {[1, 2, 3, 5, 10, 20].map((n) => (
                              <option key={n} value={n}>
                                {n} 章
                              </option>
                            ))}
                          </select>
                        </label>
                        <div className="target-words-control">
                          <label className="generate-option">
                            每章约{" "}
                            <input
                              aria-label="每章目标字数"
                              type="number"
                              min="300"
                              max="6000"
                              step="100"
                              value={targetWords}
                              onChange={(e) => setTargetWords(e.target.value)}
                            />{" "}
                            字
                          </label>
                          <small className="target-words-note">允许 {allowedWordRange(Number(targetWords) || 1800).min}–{allowedWordRange(Number(targetWords) || 1800).max} 字（±10%）</small>
                        </div>
                        {chapter && (
                          <button
                            className="button outline"
                            onClick={() =>
                              createJob("audit", { chapter_id: chapter.id })
                            }
                            disabled={busy || editingLocked}
                          >
                            <ShieldCheck size={16} />
                            审稿检查
                          </button>
                        )}
                      </>
                    )}
                    <button
                      className="button soft"
                      onClick={() => setShowExport(true)}
                    >
                      <Download size={16} />
                      导出
                    </button>
                    {(page === "manuscript" || page === "outline") && promptSelector(page === "outline" ? "outline" : "write")}
                    {page === "manuscript" && <button
                      className="button primary"
                      onClick={() => createJob("write", {
                        count: Number(chapterCount) || 1,
                        instructions,
                        target_words: Number(targetWords) || 1800,
                      })}
                      disabled={busy || editingLocked}
                    >
                      <WandSparkles size={16} />
                      写下一章
                    </button>}
                  </div>
                </div>
                {(page === "manuscript" || page === "outline") && <p className="model-call-note">生成、大纲、改写、审稿与记忆提取会调用已配置模型并计入用量。记忆候选须审核采纳后才会定稿。{page === "manuscript" && `按当前设置续写每章最多 ${currentWritingLimit.perChapter} 次，本批最多 ${currentWritingLimit.batchTotal} 次（含一次审稿，重试另计）。目标字数越高，调用越多。字数不含空白和标题，含标点。`}</p>}
                <div className="tabs">
                  {(["manuscript", "serial", "outline", "memory", "foreshadows", "relations", "tasks"] as Page[]).map(
                    (p) => (
                      <button
                        key={p}
                        className={page === p ? "tab active" : "tab"}
                        onClick={() => setPage(p)}
                        aria-current={page === p ? "page" : undefined}
                      >
                        {p === "manuscript"
                          ? "正文编辑"
                          : p === "serial"
                            ? "长篇连载"
                            : p === "outline"
                            ? "故事大纲"
                            : p === "memory"
                              ? "故事记忆"
                              : p === "foreshadows" ? "伏笔台账" : p === "relations" ? "关系图谱" : `生成任务${activeJobs.length ? ` · ${activeJobs.length}` : ""}`}
                      </button>
                    ),
                  )}
                </div>
                {page === "serial" && <SerialStudio
                  key={novel.id}
                  api={api}
                  novelId={novel.id}
                  latestJob={jobs.find(job => job.kind === "serial")}
                  apiReady={settings.has_api_key}
                  locked={editingLocked || busy || chapterLoading}
                  dirty={dirty}
                  outlineDirty={outlineDirtyRef.current}
                  planningStyle={novel.style}
                  promptPicker={promptSelector("write")}
                  selectedTemplate={matchingPrompts(prompts, "write", novel.id).some(p => p.id === promptChoice.write) ? promptChoice.write : undefined}
                  onJob={job => { if (novelIdRef.current === novel.id) updateJob(job); }}
                  onSettings={() => setPage("settings")}
                  onChapter={id => selectChapter(id, true)}
                />}
                {page === "manuscript" && (
                  <div className="editor-layout">
                    <aside className="chapter-rail">
                      <div className="rail-title">
                        <b>章节目录</b>
                        <div>
                          <button
                            className="text-button new-chapter-button"
                            title="新建空白章"
                            disabled={editingLocked || busy}
                            onClick={newBlankChapter}
                          >
                            空白章
                          </button>
                          <button
                            className="icon-button tiny"
                            aria-label="生成下一章"
                            title="生成下一章"
                            disabled={editingLocked}
                            onClick={() =>
                              createJob("write", {
                                count: Number(chapterCount) || 1,
                                instructions,
                                target_words: Number(targetWords) || 1800,
                              })
                            }
                          >
                            <Plus size={16} />
                          </button>
                        </div>
                      </div>
                      {chapters.length > 0 && <div className="chapter-search">
                        <Search size={15} aria-hidden="true" />
                        <input type="search" aria-label="按章号或标题搜索"
                          placeholder="按章号或标题搜索" value={chapterSearch}
                          onChange={event => { setChapterSearch(event.target.value); setChapterPage(0); }} />
                      </div>}
                      <div className="chapter-list">
                        {visibleChapters.length ? (
                          visibleChapters.map((c) => (
                            <button
                              key={c.id}
                              onClick={() => selectChapter(c.id)}
                              aria-current={chapter?.id === c.id ? "true" : undefined}
                              className={`chapter-row ${chapter?.id === c.id ? "active" : ""}`}
                            >
                              <span className="chapter-index">
                                {String(c.number).padStart(2, "0")}
                              </span>
                              <span className="chapter-name">
                                <b>{c.title || `第${c.number}章`}</b>
                                <small>
                                  {c.status === "confirmed" ? "已定稿" : "草稿"}
                                  {c.memory_dirty ? " · 记忆待更新" : ""}
                                </small>
                              </span>
                            </button>
                          ))
                        ) : (
                          <div className="empty-chapters">
                            <FileText size={22} />
                            <span>{chapterSearch.trim() ? "没有找到匹配的章节。" : "生成正文后，这里会出现章节。"}</span>
                          </div>
                        )}
                      </div>
                      {directoryPages > 1 && <nav className="chapter-pagination" aria-label="章节目录分页">
                        <button className="text-button" type="button" disabled={directoryPage === 0} onClick={() => setChapterPage(directoryPage - 1)}>上一页</button>
                        <span>{directoryPage + 1} / {directoryPages}</span>
                        <button className="text-button" type="button" disabled={directoryPage + 1 >= directoryPages} onClick={() => setChapterPage(directoryPage + 1)}>下一页</button>
                      </nav>}
                    </aside>
                    <section className="editor-card" aria-busy={chapterLoading}>
                      <div className="editor-toolbar">
                        <div className="doc-label">
                          <span className="doc-icon">
                            <FileText size={17} />
                          </span>
                          <span>
                            <b>
                              {chapterLoading ? "读取章节" : chapter ? `第 ${chapter.number} 章` : "尚未选章"}
                            </b>
                            <small>
                              {chapterLoading ? "正在加载正文" : chapter
                                ? chapter.status === "confirmed"
                                  ? "已确认定稿"
                                  : `第 ${chapter.revision || 1} 版草稿`
                                : chapters.length ? "从目录选章" : "创建规划后开始写作"}
                            </small>
                          </span>
                        </div>
                        <div className="toolbar-actions">
                          <label className="copy-option">
                            <input
                              type="checkbox"
                              checked={copyTitle}
                              onChange={(e) => setCopyTitle(e.target.checked)}
                            />
                            复制标题
                          </label>
                          <button
                            className="button outline small"
                            disabled={chapterLoading || !chapter || !editorText}
                            onClick={copyText}
                          >
                            <Clipboard size={15} />
                            复制正文
                          </button>
                          <button
                            className="button outline small"
                            disabled={chapterLoading || !chapter || !editorText}
                            onClick={() => showManualCopy()}
                          >
                            手动复制
                          </button>
                          <button
                            className="button primary small"
                            disabled={!dirty || busy || editorLocked}
                            onClick={saveChapter}
                          >
                            <Save size={15} />
                            {busy ? "保存中" : "保存"}
                          </button>
                        </div>
                      </div>
                      {chapterLoading ? <div className="editor-empty" role="status">
                        <div className="empty-icon"><LoaderCircle size={21} className="spin" /></div>
                        <h3>正在打开章节</h3>
                      </div> : chapter ? (
                        <>
                          <div className="title-input-wrap">
                            <label htmlFor="chapter-title">章节标题</label>
                            <input
                              id="chapter-title"
                              disabled={editorLocked}
                              value={editorTitle}
                              onChange={(e) => {
                                dirtyRef.current = true;
                                setEditorTitle(e.target.value);
                                scheduleSave();
                              }}
                              placeholder="为这一章起个标题"
                            />
                          </div>
                          <textarea
                            ref={textarea}
                            disabled={editorLocked}
                            className="manuscript"
                            aria-label="章节正文"
                            value={editorText}
                            onChange={(e) => {
                              dirtyRef.current = true;
                              setEditorText(e.target.value);
                              scheduleSave();
                            }}
                            onMouseUp={selectedText}
                            onKeyUp={selectedText}
                            placeholder="从这里开始写下这一章……"
                          />
                          <div className="editor-foot">
                            <span>
                              {countNonWhitespaceCodePoints(editorText).toLocaleString()} 字 · 约{" "}
                              {Math.max(1, Math.ceil(countNonWhitespaceCodePoints(editorText) / 450))}{" "}
                              分钟阅读
                              {editingLocked
                                ? " · 任务进行中，暂时锁定编辑"
                                : ""}
                            </span>
                            <div>
                              <button
                                className="text-button"
                                onClick={loadVersions}
                              >
                                <Clock3 size={15} />
                                历史版本
                              </button>
                              <button
                                className="text-button"
                                onClick={() =>
                                  createJob("audit", { chapter_id: chapter.id })
                                }
                                disabled={busy || editingLocked}
                              >
                                <ShieldCheck size={15} />
                                审稿检查
                              </button>
                              <button
                                className="text-button"
                                onClick={() =>
                                  createJob("confirm", {
                                    chapter_id: chapter.id,
                                  })
                                }
                                disabled={
                                  !editorText.trim() ||
                                  busy ||
                                  editingLocked
                                }
                              >
                                <Check size={15} />
                                {chapter.memory_dirty || chapter.status === "confirmed"
                                  ? "重新提取记忆候选"
                                  : "提取记忆候选"}
                              </button>
                              <button
                                className="text-button"
                                onClick={() => {
                                  setRewritePrompt("");
                                  setPage("manuscript");
                                  document
                                    .getElementById("rewrite-panel")
                                    ?.scrollIntoView({ behavior: "smooth" });
                                }}
                                disabled={editingLocked}
                              >
                                <WandSparkles size={15} />
                                选段改写
                              </button>
                            </div>
                          </div>
                          {showVersions && (
                            <div className="version-list">
                              <div className="version-head">
                                <b>章节历史</b>
                                <button
                                  className="icon-button tiny"
                                  aria-label="关闭历史版本"
                                  onClick={() => setShowVersions(false)}
                                >
                                  <X size={16} />
                                </button>
                              </div>
                              {versions.length ? (
                                versions.map((v: any, i: number) => (
                                  <div className="version-row" key={v.id || i}>
                                    <div>
                                      <b>第 {v.revision || i + 1} 版</b>
                                      <small>
                                        {v.created_at
                                          ? new Date(
                                              v.created_at,
                                            ).toLocaleString("zh-CN")
                                          : ""}
                                      </small>
                                    </div>
                                    <button
                                      className="button outline small"
                                      onClick={() => {
                                        dirtyRef.current = true;
                                        setEditorTitle(v.title || editorTitle);
                                        setEditorText(v.content || "");
                                        setShowVersions(false);
                                        setNotice(
                                          "历史版本已载入编辑器，保存后生效。",
                                        );
                                      }}
                                    >
                                      载入
                                    </button>
                                  </div>
                                ))
                              ) : (
                                <div className="empty-state">
                                  还没有历史版本。
                                </div>
                              )}
                            </div>
                          )}
                          <div className="rewrite-panel" id="rewrite-panel">
                            <div>
                              <b>
                                <Sparkles size={16} />
                                局部改写
                              </b>
                              <span>选中正文片段后写下修改要求。</span>
                            </div>
                            <div className="rewrite-selected">
                              {selection || "还没有选中内容，将改写整章。"}
                            </div>
                            {promptSelector("rewrite")}
                            <div className="rewrite-controls">
                              <input
                                aria-label="改写要求"
                                value={rewritePrompt}
                                onChange={(e) =>
                                  setRewritePrompt(e.target.value)
                                }
                                placeholder="例如：节奏更紧凑，保留人物语气"
                              />
                              <button
                                className="button soft small"
                                disabled={busy}
                                onClick={() =>
                                  createJob("rewrite", {
                                    chapter_id: chapter.id,
                                    selection: selection || undefined,
                                    instructions: rewritePrompt,
                                  })
                                }
                              >
                                <WandSparkles size={15} />
                                生成改写
                              </button>
                            </div>
                            {rewriteResult !== null && (
                              <div className="rewrite-result">
                                <label>改写建议</label>
                                <textarea
                                  value={rewriteResult}
                                  onChange={(e) =>
                                    setRewriteResult(e.target.value)
                                  }
                                />
                                <div className="result-actions">
                                  <button
                                    className="button outline small"
                                    onClick={() => setRewriteResult(null)}
                                  >
                                    舍弃
                                  </button>
                                  <button
                                    className="button primary small"
                                    onClick={applyRewrite}
                                  >
                                    <Check size={15} />
                                    放入正文
                                  </button>
                                </div>
                              </div>
                            )}
                          </div>
                        </>
                      ) : (
                        <div className="editor-empty">
                          <div className="empty-icon">
                            <SquarePen size={22} />
                          </div>
                          <h3>{chapters.length ? "从目录选择要阅读的章节" : "故事还在等第一行"}</h3>
                          <p>{chapters.length ? "按章号或标题搜索，打开后即可编辑和复制正文。" : "先根据故事灵感生成规划，再开始写作。"}</p>
                          {!chapters.length && <div className="studio-actions">
                            <button className="button primary" onClick={() => setPage("serial")}><BookOpen size={16} /> 长篇连载</button>
                            <button className="button outline" onClick={() => setPage("outline")}><LayoutDashboard size={16} /> 故事大纲</button>
                          </div>}
                        </div>
                      )}
                    </section>
                  </div>
                )}
                {page === "outline" && (
                  <section className="section-card outline-page">
                    <div className="section-intro">
                      <div className="section-icon">
                        <LayoutDashboard size={20} />
                      </div>
                      <div>
                        <h2>故事大纲</h2>
                        <p>
                          先搭好故事的骨架，再按章节慢慢展开。你可以直接编辑大纲内容。
                        </p>
                      </div>
                    </div>
                    <label htmlFor="outline-instruction">生成要求</label>
                    <textarea
                      id="outline-instruction"
                      className="prompt-box"
                      value={outlinePrompt}
                      onChange={(e) => setOutlinePrompt(e.target.value)}
                      placeholder="例如：分为三卷，每卷设置一个反转；感情线克制，结尾留一个开放式悬念。"
                    />
                    <div className="section-toolbar">
                      <span>
                        {outlineBlock || (hasExistingOutline
                          ? "直接编辑书名、梗概和故事设定"
                          : "还没有大纲，输入要求后生成")}
                      </span>
                      <div>
                        {outlineDirtyRef.current && <button
                          className="button soft small"
                          disabled={busy}
                          onClick={() => {
                            if (!confirm("放弃尚未保存的大纲修改，恢复到上次保存的版本吗？")) return;
                            outlineDirtyRef.current = false;
                            setOutlineDraft(outlineText);
                            setNotice("已恢复上次保存的大纲。");
                            setError("");
                          }}
                        >撤销修改</button>}
                        <button
                          className="button outline small"
                          onClick={saveOutline}
                          disabled={!outlineDirtyRef.current || !!outlineError || busy || editingLocked}
                        >
                          保存修改
                        </button>
                        <button
                          className="button primary small"
                          onClick={() =>
                            createJob("outline", {
                              instructions: outlinePrompt,
                            })
                          }
                          disabled={busy || editingLocked || !!outlineBlock}
                        >
                          <Sparkles size={15} />
                          生成大纲
                        </button>
                      </div>
                    </div>
                    {novel.outline ? (
                      <>
                        {outlineError && <p role="alert" className="studio-error">{outlineError} 请在下方「编辑完整大纲数据」中修正，原稿尚未更改。</p>}
                        <div className="outline-fields">
                          <div>
                            <label htmlFor="outline-title">书名</label>
                            <input
                              id="outline-title"
                              disabled={!!outlineError}
                              value={outlineObject.title || ""}
                              onChange={(e) =>
                                updateOutlineField("title", e.target.value)
                              }
                            />
                          </div>
                          <div>
                            <label htmlFor="outline-synopsis">故事简介</label>
                            <textarea
                              id="outline-synopsis"
                              disabled={!!outlineError}
                              value={outlineObject.synopsis || ""}
                              onChange={(e) =>
                                updateOutlineField("synopsis", e.target.value)
                              }
                            />
                          </div>
                          <div>
                            <label htmlFor="outline-world">世界观</label>
                            <textarea
                              id="outline-world"
                              disabled={!!outlineError}
                              value={outlineObject.world || ""}
                              onChange={(e) =>
                                updateOutlineField("world", e.target.value)
                              }
                            />
                          </div>
                          <div>
                            <label htmlFor="outline-conflict">主线冲突</label>
                            <textarea
                              id="outline-conflict"
                              disabled={!!outlineError}
                              value={outlineObject.main_conflict || ""}
                              onChange={(e) =>
                                updateOutlineField(
                                  "main_conflict",
                                  e.target.value,
                                )
                              }
                            />
                          </div>
                        </div>
                        <div className="outline-summary-grid">
                          <div>
                            <h3>主要人物</h3>
                            {(outlineObject.characters || []).map(
                              (c: any, i: number) => (
                                <article key={i}>
                                  <b>
                                    {c.name} · {c.role}
                                  </b>
                                  <span>{c.motivation || c.arc}</span>
                                </article>
                              ),
                            )}
                          </div>
                          <div>
                            <h3>分卷规划</h3>
                            {(outlineObject.volumes || []).map(
                              (v: any, i: number) => (
                                <article key={i}>
                                  <b>{v.title || `第${i + 1}卷`}</b>
                                  <span>{v.summary || v.arc}</span>
                                </article>
                              ),
                            )}
                          </div>
                        </div>
                        <details className="outline-advanced">
                          <summary>编辑完整大纲数据</summary>
                          <textarea
                            aria-label="完整大纲 JSON"
                            className="outline-editor"
                            value={rawOutline}
                            onChange={(e) => editOutline(e.target.value)}
                          />
                          <small>
                            高级编辑使用 JSON 格式。长篇连载期间请保留分卷范围与伏笔编号，已写入正文的伏笔请在伏笔栏目补充。
                          </small>
                        </details>
                      </>
                    ) : (
                      <div className="empty-state">
                        <LayoutDashboard size={22} />
                        <span>
                          生成后，书名、简介、人物和分卷规划会显示在这里。
                        </span>
                      </div>
                    )}
                    <p className="help-note">
                      手动修改后请选择「保存修改」。重新生成成功后会直接替换现有大纲。
                    </p>
                  </section>
                )}
                {page === "memory" && <MemoryStudio key={novel.id} api={api} novelId={novel.id} memories={memories} jobs={jobs} chapters={chapters} locked={editingLocked} onRefresh={() => refreshStoryData(novel.id)} />}
                {page === "foreshadows" && <ForeshadowStudio key={novel.id} api={api} novelId={novel.id} memories={memories} locked={editingLocked} />}
                {page === "relations" && <RelationStudio key={novel.id} api={api} novelId={novel.id} memories={memories} locked={editingLocked} />}
                {page === "tasks" && (
                  <section className="section-card">
                    <div className="section-intro">
                      <div className="section-icon">
                        <ListChecks size={20} />
                      </div>
                      <div>
                        <h2>生成任务</h2>
                        <p>
                          每一章按顺序生成并保存。任务完成后可查看结果，失败任务可以重试。
                        </p>
                      </div>
                    </div>
                    {activeJobs.length > 0 && (
                      <div className="queue-banner">
                        <LoaderCircle className="spin" size={17} />
                        <span>
                          有 {activeJobs.length}{" "}
                          个任务正在进行，写作区会暂时锁定，保证内容安全。
                        </span>
                      </div>
                    )}
                    <div className="job-list">
                      {jobs.length ? (
                        jobs.map((j) => (
                          <article className="job-card" key={j.id}>
                            <div className={`job-status ${j.status}`}>
                              <span />
                              {statusLabel(j.status)}
                            </div>
                            <div className="job-main">
                              <b>{labelKind(j.kind)}</b>
                              <small>
                                {j.created_at
                                  ? new Date(j.created_at).toLocaleString(
                                      "zh-CN",
                                    )
                                  : "最近提交"}{" "}
                                {j.current || j.progress?.current
                                  ? ` · ${j.current || j.progress?.current}/${j.count || j.progress?.count || "—"}`
                                  : ""}
                              </small>
                              {j.error && (
                                <p className="job-error">{j.error}</p>
                              )}
                              {j.kind === "confirm" && j.status === "succeeded" && <p className="job-report">{j.result?.applied ? "记忆已由作者审核采纳。" : "候选已提取，尚未定稿。请到故事记忆审核并采纳。"}</p>}
                              {j.result?.report && (
                                <p className="job-report">{j.result.report}</p>
                              )}
                              {j.kind === "write" && j.status === "succeeded" && j.result?.last_length && (
                                <p className="job-report">最后一章字数：目标 {Number(j.result.last_length.target_words).toLocaleString()}，实际 {Number(j.result.last_length.final_words).toLocaleString()}（允许 {Number(j.result.last_length.min_words).toLocaleString()}–{Number(j.result.last_length.max_words).toLocaleString()}；不含空白和标题，含标点）</p>
                              )}
                            </div>
                            <div className="job-actions">
                              {j.kind === "confirm" && j.status === "succeeded" && <button className="button soft small" onClick={() => setPage("memory")}>{j.result?.applied ? "查看已采纳记忆" : "审核记忆候选"}</button>}
                              {j.status === "succeeded" &&
                                (j.kind === "rewrite" ||
                                  j.kind === "outline") && (
                                  <button
                                    className="button outline small"
                                    disabled={j.kind === "outline" && (!!outlineBlock || busy || editingLocked)}
                                    title={j.kind === "outline" && outlineBlock ? outlineBlock : undefined}
                                    onClick={() => applyJobResult(j)}
                                  >
                                    查看结果
                                  </button>
                                )}
                              {j.kind === "serial" && <button className="button soft small" onClick={() => setPage("serial")}>查看连载</button>}
                              {j.kind !== "serial" && isActiveJob(j.status) && (
                                <button
                                  className="button outline small"
                                  onClick={() => jobAction(j.id, "cancel")}
                                >
                                  停止
                                </button>
                              )}
                              {j.kind !== "serial" && j.status === "failed" && (
                                <button
                                  className="button outline small"
                                  disabled={busy || editingLocked || (j.kind === "outline" && !!outlineBlock)}
                                  title={j.kind === "outline" && outlineBlock ? outlineBlock : undefined}
                                  onClick={() => jobAction(j.id, "retry")}
                                >
                                  <RefreshCw size={14} />
                                  重试
                                </button>
                              )}
                            </div>
                          </article>
                        ))
                      ) : (
                        <div className="empty-state">
                          <ListChecks size={22} />
                          <span>
                            还没有生成任务。写下一章或生成大纲后，任务会显示在这里。
                          </span>
                        </div>
                      )}
                    </div>
                  </section>
                )}
                {page === "usage" && (
                  <section className="section-card">
                    <div className="section-intro">
                      <div className="section-icon">
                        <Coins size={20} />
                      </div>
                      <div>
                        <h2>用量记录</h2>
                        <p>
                          按这部小说查看模型调用量。费用是根据你填写的模型价格估算。
                        </p>
                      </div>
                    </div>
                    <div className="metrics-grid">
                      <div className="metric">
                        <span>输入 tokens</span>
                        <b>{(usage?.input_tokens || 0).toLocaleString()}</b>
                      </div>
                      <div className="metric">
                        <span>输出 tokens</span>
                        <b>{(usage?.output_tokens || 0).toLocaleString()}</b>
                      </div>
                      <div className="metric">
                        <span>调用次数</span>
                        <b>{(usage?.requests || 0).toLocaleString()}</b>
                      </div>
                      <div className="metric">
                        <span>估算费用</span>
                        <b>
                          {settings.input_price_per_million ||
                          settings.output_price_per_million
                            ? Number(usage?.estimated_cost || 0).toFixed(2)
                            : "未配置单价"}
                        </b>
                      </div>
                    </div>
                    <div className="section-toolbar">
                      <b>调用明细</b>
                      <span>{usage?.records?.length || 0} 条记录</span>
                    </div>
                    <div className="usage-records">
                      {usage?.records?.length ? (
                        usage.records.map((r: any, i: number) => (
                          <div key={r.id || i}>
                            <span>
                              {r.model || "模型"} · {r.kind || "生成"}
                            </span>
                            <b>
                              {(r.input_tokens || 0).toLocaleString()} /{" "}
                              {(r.output_tokens || 0).toLocaleString()}
                            </b>
                            <small>
                              {r.created_at
                                ? new Date(r.created_at).toLocaleString("zh-CN")
                                : ""}
                            </small>
                          </div>
                        ))
                      ) : (
                        <div className="empty-state">
                          <Coins size={22} />
                          <span>这部小说还没有调用记录。</span>
                        </div>
                      )}
                    </div>
                  </section>
                )}
              </>
            )}
          </div>
        </div>
      </main>
      {showNew && (
        <div
          className="modal-backdrop"
          onMouseDown={(e) => {
            if (e.target === e.currentTarget) setShowNew(false);
          }}
        >
          <section
            className="modal-card"
            role="dialog"
            aria-modal="true"
            aria-labelledby="new-title"
          >
            <button
              className="icon-button modal-close"
              aria-label="关闭"
              onClick={() => setShowNew(false)}
            >
              <X size={18} />
            </button>
            <span className="modal-kicker">
              <Sparkles size={15} />
              新建作品
            </span>
            <h2 id="new-title">你的故事是什么？</h2>
            <p>用几句话说出核心想法，之后还能随时修改大纲。</p>
            <form onSubmit={createNovel}>
              <label htmlFor="premise">故事灵感</label>
              <textarea
                autoFocus
                id="premise"
                value={newPremise}
                onChange={(e) => setNewPremise(e.target.value)}
                required
                placeholder="例如：一位被逐出宗门的药师，靠辨识古药寻找身世。偏悬疑，感情线克制，计划写五卷。"
              />
              <div className="settings-grid">
                <div>
                  <label htmlFor="genre">题材（可选）</label>
                  <input
                    id="genre"
                    value={newGenre}
                    onChange={(e) => setNewGenre(e.target.value)}
                    placeholder="仙侠、悬疑……"
                  />
                </div>
                <div>
                  <label htmlFor="style">风格（可选）</label>
                  <input
                    id="style"
                    value={newStyle}
                    onChange={(e) => setNewStyle(e.target.value)}
                    placeholder="克制、幽默……"
                  />
                </div>
              </div>
              <div className="modal-actions">
                <button
                  type="button"
                  className="button outline"
                  onClick={() => setShowNew(false)}
                >
                  先等等
                </button>
                <button className="button primary" type="submit" value="serial" disabled={busy || !newPremise.trim()}>
                  {busy ? <LoaderCircle size={16} className="spin" /> : <Sparkles size={16} />}
                  创建并规划长篇
                </button>
                <button className="button outline" type="submit" value="outline" disabled={busy || !newPremise.trim()}>
                  进入手动工作台
                </button>
              </div>
            </form>
          </section>
        </div>
      )}
      {showExport && (
        <div
          className="modal-backdrop"
          onMouseDown={(e) => {
            if (e.target === e.currentTarget) setShowExport(false);
          }}
        >
          <section
            className="modal-card"
            role="dialog"
            aria-modal="true"
            aria-labelledby="export-title"
          >
            <button
              className="icon-button modal-close"
              aria-label="关闭"
              onClick={() => setShowExport(false)}
            >
              <X size={18} />
            </button>
            <span className="modal-kicker">
              <Download size={15} />
              导出作品
            </span>
            <h2 id="export-title">下载可发布的正文</h2>
            <p>可以导出整本小说，也可以指定章节范围。</p>
            <div className="export-range">
              <div>
                <label htmlFor="export-from">起始章节</label>
                <input
                  id="export-from"
                  type="number"
                  min="1"
                  max={chapters.length || 1}
                  value={exportFrom}
                  onChange={(e) => setExportFrom(e.target.value)}
                  placeholder="1"
                />
              </div>
              <span>至</span>
              <div>
                <label htmlFor="export-to">结束章节</label>
                <input
                  id="export-to"
                  type="number"
                  min="1"
                  max={chapters.length || 1}
                  value={exportTo}
                  onChange={(e) => setExportTo(e.target.value)}
                  placeholder={String(chapters.length || "全部")}
                />
              </div>
            </div>
            <div className="modal-actions">
              <button
                className="button outline"
                onClick={() => exportNovel("txt")}
              >
                <Download size={15} />
                导出 TXT
              </button>
              <button
                className="button primary"
                onClick={() => exportNovel("md")}
              >
                <Download size={15} />
                导出 Markdown
              </button>
            </div>
          </section>
        </div>
      )}
    </div>
  );
}

export default App;
