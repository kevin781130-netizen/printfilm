"""ComfyUI 本機 Runtime 接線：HTTP 用戶端、Workflow Template 登錄、參數與 LoRA 注入、ProviderAdapter。

不是第二套排程器或工作台：任務、GPU Lease、計費、儲存都沿用既有 TaskRun 與 GpuLeaseManager；
這裡只負責把 PRINTFILM 的生成參數轉成受信任 Workflow Template 的 API Prompt，並與 ComfyUI 交換資料。
"""
