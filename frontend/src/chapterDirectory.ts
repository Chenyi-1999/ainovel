export type ChapterSummary = {
  id: string;
  novel_id: string;
  number: number;
  title: string;
  status: "draft" | "confirmed";
  memory_dirty?: boolean;
  revision?: number;
  updated_at?: string;
};

export type Chapter = ChapterSummary & { content: string };

export function chapterSummary(chapter: Chapter): ChapterSummary {
  const { content, ...summary } = chapter;
  return summary;
}

export function filterChapterDirectory(chapters: ChapterSummary[], search: string) {
  const query = search.trim().toLocaleLowerCase("zh-CN");
  if (!query) return chapters;
  const match = /^(?:第\s*)?(\d+)\s*(?:章)?$/.exec(query);
  if (match) {
    const number = Number(match[1]);
    return chapters.filter(chapter => chapter.number === number);
  }
  return chapters.filter(chapter => chapter.title.toLocaleLowerCase("zh-CN").includes(query));
}

export function matchesChapterRequest(
  chapter: Chapter,
  novelId: string,
  chapterId: string,
  current: { novelId?: string; request: number },
  request: number,
) {
  return current.novelId === novelId && current.request === request &&
    chapter.novel_id === novelId && chapter.id === chapterId;
}
