def generation_stage(status: str, provider_status: str | None) -> str:
    if status in {"failed", "cancelled", "succeeded", "cancel_requested"}:
        return status
    if status == "pending":
        return "queued"
    if provider_status in {"queued", "transferring"}:
        return provider_status
    return "generating"
