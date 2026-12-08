import test from "node:test";
import assert from "node:assert/strict";
import { loadScriptConverter } from "../src/i18n/scriptConverter.ts";
import { DEFAULT_SCRIPT, conversionActive, htmlLangFor, readStoredScript } from "../src/i18n/chineseScript.ts";

const convert = await loadScriptConverter();

test("admin defaults to Traditional Chinese (Taiwan)", () => {
  assert.equal(DEFAULT_SCRIPT, "zh-Hant");
  assert.equal(readStoredScript(null), "zh-Hant");
  assert.equal(htmlLangFor("zh", "zh-Hant"), "zh-TW");
  assert.ok(conversionActive("zh", "zh-Hant"));
});

test("simplified admin copy converts to Taiwan usage", () => {
  assert.equal(convert("系统设置"), "系統設定");
  assert.equal(convert("用户管理"), "使用者管理");
  assert.equal(convert("账户余额"), "帳戶餘額");
  assert.equal(convert("任务中心"), "任務中心");
  assert.equal(convert("当前参数无法报价"), "當前參數無法報價");
  assert.equal(convert("卸载模型"), "卸載模型");
});

test("copy already written in Traditional is left unchanged", () => {
  for (const text of ["模型管理", "路徑驗證中", "已卸載", "此資料夾沒有符合條件的檔案", "檔案／資料夾種類不符", "引擎架構總覽", "模型配置不完整", "Runtime 無法連線", "推論失敗", "選擇此資料夾", "啟動引擎並載入", "停止引擎並卸載", "測試連線"]) {
    assert.equal(convert(text), text);
  }
});
