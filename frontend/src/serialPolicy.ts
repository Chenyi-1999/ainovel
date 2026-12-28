export const serialStyles = {
  auto: "按故事灵感生成",
  mystery: "悬疑推理",
  adventure: "冒险成长",
  literary: "文学叙事",
  romance: "情感关系",
  epic: "史诗群像",
  comedy: "轻松喜剧",
} as const;

export type SerialStyle = keyof typeof serialStyles;

export function serialEstimate(totalWords: number, targetWords: number) {
  if (!Number.isInteger(totalWords) || totalWords < 1_000 || totalWords > 3_000_000 ||
      !Number.isInteger(targetWords) || targetWords < 500 || targetWords > 5_000) {
    return null;
  }
  const chapters = Math.ceil(totalWords / targetWords);
  if (chapters > 2_000) return null;
  // Mirror the server's evenly partitioned volumes and non-crossing arcs.
  const volumes = Math.min(16, Math.ceil(chapters / 40));
  let arcs = 0;
  for (let i = 0; i < volumes; i++) {
    const size = Math.floor(chapters * (i + 1) / volumes) - Math.floor(chapters * i / volumes);
    arcs += Math.ceil(size / 8);
  }
  // No retries, edits or length drift. Each chapter needs an audit and a note.
  const base = Math.floor(totalWords / chapters);
  const longer = totalWords % chapters;
  const writeCalls = (chapters - longer) * Math.ceil(base / 800) + longer * Math.ceil((base + 1) / 800);
  const fullCalls = 1 + arcs + writeCalls + chapters * 2;
  const trialCalls = 4 + Math.ceil(Math.ceil(totalWords / chapters) / 800);
  return { chapters, volumes, arcs, fullCalls, trialCalls };
}

export function serialBudget(chapters: number, targetWords: number, mode: number, used = 0, existingLimit = 0) {
  const perChapter = Math.ceil(targetWords / 800);
  const additional = mode === -1 ? 4 : mode === 1 ? perChapter + 12
    : Math.ceil(chapters * (perChapter + 3.5)) + 12;
  return Math.min(50_000, Math.max(existingLimit, used + additional));
}

export function callLimit(value: string, minimum = 1) {
  const calls = Number(value);
  return value.trim() && Number.isInteger(calls) && calls >= minimum && calls <= 50_000
    ? calls
    : null;
}

export function serialStatus(status: string | undefined, stopping?: boolean) {
  if (stopping && (status === "pending" || status === "running")) return "正在暂停";
  switch (status) {
    case "pending": return "排队中";
    case "running": return "创作中";
    case "paused": return "已暂停";
    case "failed": return "待处理";
    case "cancelled": return "已停止";
    case "succeeded": return "已完成";
    case "stopped": return "已结束";
    default: return "待启动";
  }
}

export function isActiveJob(status?: string) {
  return status === "pending" || status === "running";
}

export function isResumableSerial(status?: string) {
  return status === "paused" || status === "failed" || status === "cancelled";
}
