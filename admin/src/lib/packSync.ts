export type SyncResult = {
  state: string;
  packs?: ({ id: string; state: string; installed: boolean } | { index: number; state: "FAILED"; code: string })[];
};

const messages: Record<string, string> = {
  DISABLED: "尚未設定 MODEL_SYNC_CATALOG",
  NO_ROOT: "尚未設定 MODEL_PACK_ROOTS",
  INVALID_ROOT: "模型目錄無效",
  INVALID_CATALOG: "無法讀取或解析模型清單",
  DUPLICATE_PACK: "清單中有重複的模型包",
  BUSY: "另一個同步作業正在執行",
};

export function syncSummary(result: SyncResult) {
  if (!result.packs) return messages[result.state] ?? result.state;
  const details = result.packs.map(p => "index" in p
    ? `第 ${p.index + 1} 項失敗（${p.code}）`
    : `${p.id}（${p.installed ? "已安裝" : "已存在"}，${p.state}）`);
  return details.length ? details.join("、") : "核准清單為空";
}
