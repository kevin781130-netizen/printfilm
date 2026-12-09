# Neko Workbench 擷取說明

本資料夾中的 `workflowCompiler.ts`、`baseModelClassifier.ts`、`types.ts` 擷取自 Neko Workbench（v1.2.5，commit `76424ef11d99110d3fead2c27d10c7f18521f0fe`），依 MIT License 使用，授權全文見同資料夾 `LICENSE`。

- 修改範圍：僅更改 import 路徑（`./types.ts`、`./baseModelClassifier.ts`），並在 `types.ts` 只保留編譯器需要的型別；編譯邏輯未修改。
- `workflowImport.ts` 是 PRINTFILM 自有程式碼：包裝上述編譯器，加入 Set/Get 降解、編譯前檢查與 widget 往返檢查，任何不確定的情況一律 fail closed。
- 已知 Neko 編譯器與 ComfyUI 原生前端輸出不一致的情況（Subgraph promoted widgets、V3 動態輸入、虛擬節點懸空連線、dynamicPrompts、模型檔名模糊替換、widgets 錯位）都由 `workflowImport.ts` 回報問題碼並拒絕；遇到時請改匯入 ComfyUI「Export (API)」的 API JSON。
