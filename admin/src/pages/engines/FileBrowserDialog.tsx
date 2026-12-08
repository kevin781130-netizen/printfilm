import { useCallback, useEffect, useState } from "react";
import { ArrowUp, File, Folder, HardDrive, Loader2 } from "lucide-react";
import { enginesApi, type FsListing } from "@/api/engines";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { formatBytes } from "@/lib/engineStatus";
import { cn } from "@/lib/utils";

type Props = {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  /** file：選檔案；dir：選資料夾 */
  kind: "file" | "dir";
  title: string;
  extensions?: string[];
  initialPath?: string;
  onSelect: (path: string) => void;
};

/** 取得路徑所在的資料夾（Windows 與 POSIX 皆可）。 */
function parentOf(path: string): string {
  const trimmed = path.replace(/[\\/]+$/, "");
  const index = Math.max(trimmed.lastIndexOf("\\"), trimmed.lastIndexOf("/"));
  return index > 0 ? trimmed.slice(0, index) : "";
}

/**
 * 本機檔案／資料夾選擇器：由 Engine Controller 在允許目錄內列出內容。
 * 瀏覽器的 file input 無法取得完整本機路徑，所以改用受控瀏覽；仍可直接輸入路徑。
 */
export function FileBrowserDialog({ open, onOpenChange, kind, title, extensions = [], initialPath = "", onSelect }: Props) {
  /* listing 目前資料夾內容；path 輸入框；loading／error 三態；selected 已點選的檔案 */
  const [listing, setListing] = useState<FsListing | null>(null);
  const [path, setPath] = useState("");
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [selected, setSelected] = useState<string>("");

  const load = useCallback(async (target: string) => {
    setLoading(true);
    setError(null);
    try {
      const data = await enginesApi.browse(target, kind === "file" ? extensions : []);
      setListing(data);
      setPath(data.path);
      setSelected("");
    } catch (err) {
      setError(err instanceof Error ? err.message : "無法讀取資料夾");
    } finally {
      setLoading(false);
    }
  }, [extensions, kind]);

  useEffect(() => {
    if (!open) return;
    const start = initialPath ? (kind === "dir" ? initialPath : parentOf(initialPath)) : "";
    void load(start).catch(() => undefined);
    // 只在開啟時載入一次
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [open]);

  const choose = (value: string) => {
    onSelect(value);
    onOpenChange(false);
  };

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="max-w-2xl">
        <DialogHeader>
          <DialogTitle>{title}</DialogTitle>
          <DialogDescription>
            只能瀏覽 Engine Controller 允許的模型目錄{kind === "file" && extensions.length ? `；只顯示 ${extensions.join("、")}` : ""}。
          </DialogDescription>
        </DialogHeader>
        <form className="flex gap-2" onSubmit={(event) => { event.preventDefault(); void load(path); }}>
          <Input value={path} onChange={(event) => setPath(event.target.value)} placeholder="輸入資料夾路徑後按 Enter；留空顯示允許的根目錄" data-no-convert />
          <Button type="submit" variant="secondary" disabled={loading}>前往</Button>
          <Button type="button" variant="ghost" size="icon" aria-label="上一層" disabled={loading || !listing?.path}
            onClick={() => void load(listing?.parent ?? "")}>
            <ArrowUp className="h-4 w-4" />
          </Button>
        </form>
        <div className="max-h-[50dvh] min-h-48 overflow-y-auto rounded-xl border border-[var(--admin-border)]">
          {loading ? (
            <div className="flex items-center justify-center gap-2 p-8 text-sm text-[var(--admin-muted)]"><Loader2 className="h-4 w-4 animate-spin" />讀取中…</div>
          ) : error ? (
            <div className="p-6 text-sm text-[#aa3d37]">{error}</div>
          ) : !listing || listing.entries.length === 0 ? (
            <div className="p-6 text-sm text-[var(--admin-muted)]">{listing?.path ? "此資料夾沒有符合條件的檔案" : "Controller 尚未設定允許瀏覽的目錄（請以 --browse-root 啟動）"}</div>
          ) : (
            <ul className="divide-y divide-[var(--admin-border)]">
              {listing.entries.map((entry) => {
                const isDir = entry.type === "dir";
                const Icon = !listing.path ? HardDrive : isDir ? Folder : File;
                return (
                  <li key={entry.path}>
                    <button type="button"
                      className={cn("flex w-full items-center gap-3 px-4 py-2 text-left text-sm hover:bg-[#f8faf6]",
                        selected === entry.path && "bg-[var(--admin-accent-soft)]")}
                      onClick={() => (isDir ? setSelected(entry.path) : kind === "file" ? setSelected(entry.path) : undefined)}
                      onDoubleClick={() => (isDir ? void load(entry.path) : kind === "file" ? choose(entry.path) : undefined)}>
                      <Icon className="h-4 w-4 shrink-0 text-[var(--admin-muted)]" />
                      <span className="min-w-0 flex-1 truncate" data-no-convert>{entry.name}</span>
                      {!isDir ? <span className="text-xs text-[var(--admin-muted)]">{formatBytes(entry.size_bytes)}</span> : null}
                    </button>
                  </li>
                );
              })}
            </ul>
          )}
        </div>
        {listing?.truncated ? <p className="text-xs text-[var(--admin-muted)]">內容過多，只顯示前 500 筆。</p> : null}
        <div className="flex flex-wrap items-center justify-between gap-2">
          <p className="min-w-0 flex-1 truncate text-xs text-[var(--admin-muted)]" data-no-convert>{selected || listing?.path || ""}</p>
          <div className="flex gap-2">
            {selected && listing?.entries.find((e) => e.path === selected)?.type === "dir" ? (
              <Button variant="secondary" onClick={() => void load(selected)}>開啟資料夾</Button>
            ) : null}
            {kind === "dir" ? (
              <Button disabled={!(selected || listing?.path)} onClick={() => choose(selected || listing?.path || "")}>選擇此資料夾</Button>
            ) : (
              <Button disabled={!selected || listing?.entries.find((e) => e.path === selected)?.type !== "file"} onClick={() => choose(selected)}>選擇此檔案</Button>
            )}
          </div>
        </div>
      </DialogContent>
    </Dialog>
  );
}
