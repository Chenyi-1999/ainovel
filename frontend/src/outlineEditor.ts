type Entry = Record<string, unknown>;
export type Outline = {
  title?: string;
  synopsis?: string;
  world?: string;
  main_conflict?: string;
  characters?: Record<string, string>[];
  volumes?: Record<string, string>[];
  [key: string]: unknown;
};

const object = (value: unknown): value is Entry =>
  value !== null && typeof value === "object" && !Array.isArray(value);

function fields(value: Entry, keys: string[], label: string) {
  if (keys.some(key => key in value && typeof value[key] !== "string"))
    throw new Error(label + "须为文本，请检查完整大纲数据。");
}

// Keep the raw draft separate. A half-typed JSON fragment must never replace
// the rest of the outline through a change in a quick-edit field.
export function readOutline(raw: string): { outline: Outline; error: string } {
  try {
    const value: unknown = JSON.parse(raw);
    if (!object(value)) throw new Error("完整大纲须为 JSON 对象。");
    fields(value, ["title", "synopsis", "world", "main_conflict"], "书名、简介、世界观和冲突");
    for (const [key, label, keys] of [
      ["characters", "人物", ["name", "role", "motivation", "arc"]],
      ["volumes", "分卷", ["title", "summary", "arc"]],
    ] as const) {
      if (!(key in value)) continue;
      const rows = value[key];
      if (!Array.isArray(rows) || !rows.every(object))
        throw new Error(label + "须为对象数组，请检查完整大纲数据。");
      for (const item of rows) fields(item, [...keys], label + "的展示字段");
    }
    return { outline: value as Outline, error: "" };
  } catch (error) {
    return { outline: {}, error: error instanceof SyntaxError ? "完整大纲 JSON 尚未写完或格式有误。" :
      (error as Error).message };
  }
}

export function outlineGuard(pausedPlan: boolean, dirty: boolean) {
  if (pausedPlan) return "连载中可直接编辑大纲。重新生成前请先结束本轮。";
  if (dirty) return "请先保存大纲中的修改，或撤销未保存的修改。";
  return "";
}

export function hasOutline(value: unknown) {
  return object(value) && Object.keys(value).length > 0;
}
